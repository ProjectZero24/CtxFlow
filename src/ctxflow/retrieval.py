"""Hybrid retrieval primitives for the core context graph.

The core query path historically ranked nodes with tag-set Jaccard overlap.
This module upgrades retrieval to a pluggable hybrid pipeline:

* **lexical** — deterministic BM25 over node content plus tags;
* **sparse tag overlap** — the original tag Jaccard feature, still reported
  and included as one signal rather than the only one;
* **dense** — cosine similarity from the existing embedder stack
  (:class:`ctxflow.memory.embeddings.HashEmbedder` or
  :class:`ctxflow.memory.embeddings.LocalBGEEmbedder`), with deterministic
  hash embeddings by default and an optional local-embeddings backend.

Signals are fused with reciprocal-rank fusion (RRF) before the existing
recency and graph-proximity terms. When embeddings are disabled or fail to
load, the lexical path remains functional: ``retrieval_mode="lexical"`` uses
the original Jaccard scoring exactly, and a runtime dense failure degrades to
tag+BM25 fusion. All embedder access is wrapped in a synchronous facade so
sync callers (``CtxFlow.ingest``/``query``) can use the async memory embedders
even from inside a running event loop.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import math
import re
import threading
from collections import Counter
from dataclasses import dataclass, field
from typing import (
    TYPE_CHECKING,
    Any,
    Dict,
    Iterable,
    List,
    Optional,
    Protocol,
    Sequence,
    Set,
    Tuple,
)

from ctxflow.models import CtxFlowConfig, Node

if TYPE_CHECKING:  # pragma: no cover - import cycle guard for type checkers
    from ctxflow.graph import ContextGraph

_LOGGER = logging.getLogger(__name__)
_TOKEN_RE = re.compile(r"[a-z0-9]+")
EMBED_BATCH = 64

_EMBEDDER_CACHE: Dict[Tuple[str, str], "SyncEmbedder"] = {}
_EMBEDDER_LOCK = threading.Lock()


# ---------------------------------------------------------------------------
# Small numeric/text helpers
# ---------------------------------------------------------------------------

def tokenize(text: str) -> List[str]:
    """Lowercase alphanumeric tokenization used by BM25 and token sets."""
    return _TOKEN_RE.findall((text or "").lower())


def jaccard(left: Set[str], right: Set[str]) -> float:
    """Jaccard similarity between two sets."""
    if not left or not right:
        return 0.0
    intersection = len(left & right)
    union = len(left | right)
    return intersection / union if union else 0.0


def cosine(left: Sequence[float], right: Sequence[float]) -> float:
    """Cosine similarity; returns ``0.0`` for empty or mismatched vectors."""
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = 0.0
    left_norm = 0.0
    right_norm = 0.0
    for a, b in zip(left, right):
        af = float(a)
        bf = float(b)
        dot += af * bf
        left_norm += af * af
        right_norm += bf * bf
    if left_norm <= 0.0 or right_norm <= 0.0:
        return 0.0
    return dot / (math.sqrt(left_norm) * math.sqrt(right_norm))


# ---------------------------------------------------------------------------
# Synchronous facade over the memory embedder stack
# ---------------------------------------------------------------------------

def _run_coroutine(coro: Any) -> Any:
    """Run a coroutine to completion from sync code, even inside a loop."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


class SyncEmbedder:
    """Synchronous batch/query embedding over an async embedder.

    Accepts any object following the ``ctxflow.memory.embeddings.Embedder``
    protocol (``model``, ``dimension``, async ``embed``/``embed_many``) and
    also uses an optional synchronous ``_encode`` fast path (as exposed by
    ``LocalBGEEmbedder``) to avoid bouncing through an event loop.
    """

    def __init__(self, embedder: Any) -> None:
        if embedder is None:
            raise ValueError("embedder must not be None")
        self._embedder = embedder
        self.model = str(getattr(embedder, "model", type(embedder).__name__))
        try:
            self.dimension = int(getattr(embedder, "dimension"))
        except (TypeError, ValueError) as exc:
            raise ValueError("embedder must define an integer dimension") from exc
        if self.dimension < 1:
            raise ValueError("embedder dimension must be at least 1")

    def _validate(self, row: Sequence[float]) -> List[float]:
        values = [float(value) for value in row]
        if len(values) != self.dimension:
            raise ValueError(
                f"Embedder {self.model!r} returned {len(values)} dimensions; "
                f"expected {self.dimension}"
            )
        if not all(math.isfinite(value) for value in values):
            raise ValueError(
                f"Embedder {self.model!r} returned non-finite values"
            )
        return values

    def embed_texts(self, texts: Sequence[str]) -> List[List[float]]:
        """Embed a batch of texts synchronously, preserving vector ordering."""
        if not texts:
            return []
        from ctxflow.memory.embeddings import embed_texts as _async_embed_texts

        cleaned = [
            text if isinstance(text, str) and text.strip() else "."
            for text in texts
        ]
        vectors: List[List[float]] = []
        encode = getattr(self._embedder, "_encode", None)
        for start in range(0, len(cleaned), EMBED_BATCH):
            batch = cleaned[start : start + EMBED_BATCH]
            if callable(encode):
                rows = encode(batch)
            else:
                rows = _run_coroutine(_async_embed_texts(self._embedder, batch))
            if len(rows) != len(batch):
                raise ValueError(
                    f"Embedder {self.model!r} returned an invalid batch size"
                )
            vectors.extend(self._validate(row) for row in rows)
        return vectors

    def embed_query(self, text: str) -> List[float]:
        """Embed one retrieval query, preferring an embedder query mode."""
        query_fn = getattr(self._embedder, "embed_query", None)
        if callable(query_fn):
            if callable(getattr(self._embedder, "_encode", None)):
                # LocalBGEEmbedder.embed_query delegates to embed; use the fast
                # synchronous encoder directly instead of an event loop hop.
                return self._validate(self._embed_sync_fallback(text))
            from ctxflow.memory.embeddings import embed_query as _async_embed_query

            result = _run_coroutine(_async_embed_query(self._embedder, text))
            return self._validate(result)
        return self.embed_texts([text])[0]

    def _embed_sync_fallback(self, text: str) -> Sequence[float]:
        encode = getattr(self._embedder, "_encode", None)
        if callable(encode):
            rows = encode([text if text.strip() else "."])
            return rows[0]
        return self.embed_texts([text])[0]


def coerce_embedder(embedder: Any) -> SyncEmbedder:
    """Wrap an embedder in :class:`SyncEmbedder` (idempotent)."""
    if isinstance(embedder, SyncEmbedder):
        return embedder
    return SyncEmbedder(embedder)


def create_sync_embedder(
    backend: str = "hash",
    model: str = "",
) -> SyncEmbedder:
    """Build (and cache) a sync embedder for ``hash`` / ``bge`` / ``auto``.

    ``hash`` is the deterministic offline default. ``bge`` loads
    ``LocalBGEEmbedder`` and raises if unavailable. ``auto`` tries BGE and
    falls back to the hash embedder with a warning.
    """
    choice = str(backend or "hash").strip().lower()
    if choice not in {"hash", "bge", "auto"}:
        raise ValueError("embedding_backend must be 'hash', 'bge' or 'auto'")
    requested_model = str(model or "").strip()
    cache_key = (choice, requested_model)
    with _EMBEDDER_LOCK:
        cached = _EMBEDDER_CACHE.get(cache_key)
    if cached is not None:
        return cached

    from ctxflow.memory.embeddings import (
        BGE_MODEL_NAME,
        HashEmbedder,
        LocalBGEEmbedder,
    )

    active_model = requested_model or BGE_MODEL_NAME
    if choice == "hash":
        wrapped = SyncEmbedder(HashEmbedder(dimension=384))
    elif choice == "bge":
        wrapped = SyncEmbedder(LocalBGEEmbedder(model_name=active_model))
    else:
        try:
            wrapped = SyncEmbedder(LocalBGEEmbedder(model_name=active_model))
        except RuntimeError as error:
            _LOGGER.warning(
                "Hybrid retrieval is using the deterministic HashEmbedder "
                "fallback (install the 'local-embeddings' extra for semantic "
                "BGE embeddings): %s",
                error,
            )
            wrapped = SyncEmbedder(HashEmbedder(dimension=384))
    with _EMBEDDER_LOCK:
        _EMBEDDER_CACHE[cache_key] = wrapped
    return wrapped


# ---------------------------------------------------------------------------
# Result / edge-proposal types
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class QuerySignals:
    """Per-node fused relevance signals for one query."""

    relevance: Dict[str, float] = field(default_factory=dict)
    tag_overlap: Dict[str, float] = field(default_factory=dict)
    lexical: Dict[str, float] = field(default_factory=dict)
    dense: Dict[str, float] = field(default_factory=dict)
    dense_used: bool = False


@dataclass(frozen=True)
class SimilarityMatch:
    """A candidate node with its hybrid similarity breakdown."""

    node: Node
    score: float
    tag_overlap: float = 0.0
    lexical: float = 0.0
    dense: float = 0.0
    model: Optional[str] = None

    def as_breakdown(self) -> Dict[str, float]:
        return {
            "similarity": self.score,
            "tag_overlap": self.tag_overlap,
            "lexical": self.lexical,
            "dense": self.dense,
        }


@dataclass(frozen=True)
class EdgeProposal:
    """An edge suggested for a newly ingested node.

    Relation types are open vocabulary strings (unknown relations route to
    the entity layer by default). ``weight`` defaults to the matching hybrid
    similarity score when omitted.
    """

    target_id: str
    relation_type: str = "related_to"
    confidence: float = 1.0
    weight: Optional[float] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    created_by: str = "hybrid"


class EdgeProposer(Protocol):
    """Pluggable boundary for turning similarity matches into typed edges."""

    def propose(
        self, node: Node, matches: Sequence[SimilarityMatch]
    ) -> Sequence[EdgeProposal]: ...


class SimilarityEdgeProposer:
    """Default proposer: one ``related_to`` edge per similarity match."""

    def propose(
        self, node: Node, matches: Sequence[SimilarityMatch]
    ) -> List[EdgeProposal]:
        return [
            EdgeProposal(
                target_id=match.node.id,
                relation_type="related_to",
                confidence=1.0,
                weight=match.score,
                created_by="hybrid",
            )
            for match in matches
        ]


# ---------------------------------------------------------------------------
# Retrieval service
# ---------------------------------------------------------------------------

class RetrievalService:
    """Lexical + dense retrieval plus hybrid similarity over a graph.

    The service owns lazy node embeddings, the BM25 computation, RRF fusion
    and the hybrid neighbour search used during ingest. It is intentionally
    independent of any concrete graph backend so the Rust topology core stays
    vector-free while Python keeps payloads and vectors.
    """

    def __init__(self, config: CtxFlowConfig, embedder: Any = None) -> None:
        self.config = config
        self.retrieval_mode = str(
            getattr(config, "retrieval_mode", "hybrid") or "hybrid"
        ).strip().lower()
        self._embedder: Optional[SyncEmbedder] = None
        self._dense_failed = False
        self._node_cache: Dict[str, Tuple[str, List[float]]] = {}
        self._lock = threading.RLock()
        if self.hybrid_enabled:
            if embedder is not None:
                try:
                    self._embedder = coerce_embedder(embedder)
                except Exception as error:  # noqa: BLE001 - fall back to lexical
                    _LOGGER.warning(
                        "Configured embedder unavailable; using lexical "
                        "retrieval: %s",
                        error,
                    )
                    self._embedder = None
            else:
                try:
                    self._embedder = create_sync_embedder(
                        getattr(config, "embedding_backend", "hash"),
                        getattr(config, "embedding_model", ""),
                    )
                except Exception as error:  # noqa: BLE001 - explicit bge failed
                    _LOGGER.warning(
                        "Embedding backend unavailable; using lexical "
                        "retrieval: %s",
                        error,
                    )
                    self._embedder = None

    # -- Introspection ------------------------------------------------------

    @property
    def hybrid_enabled(self) -> bool:
        """Whether the configured query path is hybrid (vs exact lexical)."""
        return self.retrieval_mode == "hybrid" and bool(
            getattr(self.config, "embedding_enabled", True)
        )

    @property
    def dense_available(self) -> bool:
        """Whether dense vectors can currently be produced."""
        return (
            self.hybrid_enabled
            and self._embedder is not None
            and not self._dense_failed
        )

    @property
    def embedder(self) -> Optional[SyncEmbedder]:
        return self._embedder

    @property
    def embedder_model(self) -> Optional[str]:
        return self._embedder.model if self._embedder is not None else None

    @property
    def embedding_dimension(self) -> Optional[int]:
        return self._embedder.dimension if self._embedder is not None else None

    # -- Embedding helpers --------------------------------------------------

    @staticmethod
    def node_text(node: Node) -> str:
        """Canonical text indexed for lexical and dense node retrieval."""
        parts: List[str] = []
        if node.content and node.content.strip():
            parts.append(node.content)
        if node.tags:
            parts.append(" ".join(sorted(node.tags)))
        text = " ".join(parts).strip()
        return text if text else node.id

    def _embed_many(self, texts: Sequence[str]) -> Optional[List[List[float]]]:
        if not self.dense_available or self._embedder is None:
            return None
        try:
            return self._embedder.embed_texts(texts)
        except Exception as error:  # noqa: BLE001 - degrade to lexical path
            _LOGGER.warning(
                "Dense embedding failed; falling back to lexical retrieval: %s",
                error,
            )
            self._dense_failed = True
            return None

    def _embed_query_text(self, text: str) -> Optional[List[float]]:
        if not self.dense_available or self._embedder is None:
            return None
        try:
            return self._embedder.embed_query(text)
        except Exception as error:  # noqa: BLE001 - degrade to lexical path
            _LOGGER.warning(
                "Dense query embedding failed; falling back to lexical "
                "retrieval: %s",
                error,
            )
            self._dense_failed = True
            return None

    def embed_node(
        self, node: Node, *, store: bool = True
    ) -> Optional[List[float]]:
        """Return a node vector, computing/caching it lazily when needed.

        A caller-supplied ``Node.embedding`` with the active dimension is
        trusted as authoritative. Otherwise the vector is computed from the
        node content and tags, cached by text fingerprint, and (when
        ``store`` is true) written back to the node payload so serialization
        preserves it.
        """
        if not self.dense_available or self._embedder is None:
            return None
        dimension = self._embedder.dimension
        if node.embedding is not None:
            try:
                provided = [float(value) for value in node.embedding]
            except (TypeError, ValueError):
                provided = []
            if len(provided) == dimension and all(
                math.isfinite(value) for value in provided
            ):
                return provided
            _LOGGER.warning(
                "Node %s embedding has incompatible dimension; recomputing",
                node.id,
            )
        text = self.node_text(node)
        with self._lock:
            cached = self._node_cache.get(node.id)
            if cached is not None and cached[0] == text:
                return list(cached[1])
        rows = self._embed_many([text])
        if not rows:
            return None
        vector = list(rows[0])
        with self._lock:
            self._node_cache[node.id] = (text, vector)
        if store and node.embedding is None:
            node.embedding = list(vector)
        return list(vector)

    def _node_vectors(
        self, graph: "ContextGraph", nodes: Optional[Sequence[Node]] = None
    ) -> Dict[str, List[float]]:
        if not self.dense_available or self._embedder is None:
            return {}
        active_nodes = list(nodes) if nodes is not None else graph.all_nodes()
        dimension = self._embedder.dimension
        vectors: Dict[str, List[float]] = {}
        missing: List[Tuple[Node, str]] = []
        with self._lock:
            for node in active_nodes:
                if node.embedding is not None:
                    try:
                        provided = [float(value) for value in node.embedding]
                    except (TypeError, ValueError):
                        provided = []
                    if len(provided) == dimension and all(
                        math.isfinite(value) for value in provided
                    ):
                        vectors[node.id] = provided
                        continue
                text = self.node_text(node)
                cached = self._node_cache.get(node.id)
                if cached is not None and cached[0] == text:
                    vectors[node.id] = list(cached[1])
                    continue
                missing.append((node, text))
        if not missing:
            return vectors
        rows = self._embed_many([text for _, text in missing])
        if not rows:
            return vectors
        for (node, text), row in zip(missing, rows):
            vector = list(row)
            vectors[node.id] = vector
            with self._lock:
                self._node_cache[node.id] = (text, vector)
            if node.embedding is None:
                node.embedding = list(vector)
        return vectors

    # -- Lexical / dense query signals -------------------------------------

    def lexical_scores(
        self, nodes: Sequence[Node], query: str
    ) -> Dict[str, float]:
        """BM25 scores for *query* over node content plus tags."""
        query_terms = list(dict.fromkeys(tokenize(query)))
        if not query_terms or not nodes:
            return {}
        documents = {
            node.id: tokenize(self.node_text(node)) for node in nodes
        }
        document_count = len(documents)
        if document_count == 0:
            return {}
        total_length = sum(len(doc) for doc in documents.values())
        average_length = total_length / document_count if total_length else 1.0
        k1 = float(getattr(self.config, "bm25_k1", 1.2))
        b = float(getattr(self.config, "bm25_b", 0.75))
        query_set = set(query_terms)
        doc_freq: Counter[str] = Counter()
        for doc in documents.values():
            for term in set(doc):
                if term in query_set:
                    doc_freq[term] += 1
        scores: Dict[str, float] = {}
        for node_id, doc in documents.items():
            if not doc:
                continue
            if not any(term in query_set for term in doc):
                continue
            term_freq = Counter(doc)
            doc_length = len(doc)
            score = 0.0
            for term in query_terms:
                frequency = term_freq.get(term, 0)
                if not frequency:
                    continue
                frequency_in_docs = doc_freq.get(term, 0)
                idf = math.log(
                    1.0
                    + (document_count - frequency_in_docs + 0.5)
                    / (frequency_in_docs + 0.5)
                )
                denominator = frequency + k1 * (
                    1.0 - b + b * doc_length / average_length
                )
                score += idf * (frequency * (k1 + 1.0) / denominator)
            if score > 0.0:
                scores[node_id] = score
        return scores

    @staticmethod
    def _rank_map(
        scores: Dict[str, float], rrf_k: int
    ) -> Dict[str, float]:
        positive = [
            (node_id, value)
            for node_id, value in scores.items()
            if value > 0.0
        ]
        positive.sort(key=lambda item: (-item[1], item[0]))
        return {
            node_id: 1.0 / (rrf_k + rank)
            for rank, (node_id, _) in enumerate(positive, start=1)
        }

    def query_signals(
        self,
        graph: "ContextGraph",
        context: str,
        query_tags: Set[str],
        nodes: Optional[Sequence[Node]] = None,
    ) -> QuerySignals:
        """Compute all query signals and their RRF-fused relevance."""
        active_nodes = list(nodes) if nodes is not None else graph.all_nodes()
        if not active_nodes:
            return QuerySignals()
        tag_scores = {
            node.id: jaccard(set(query_tags), set(node.tags))
            for node in active_nodes
        }
        lexical_raw = self.lexical_scores(active_nodes, context)
        max_lexical = max(lexical_raw.values(), default=0.0)
        lexical_normalized = {
            node_id: (
                value / max_lexical if max_lexical > 0.0 else 0.0
            )
            for node_id, value in lexical_raw.items()
        }
        dense_scores: Dict[str, float] = {}
        dense_used = False
        if self.dense_available:
            vectors = self._node_vectors(graph, active_nodes)
            query_vector = self._embed_query_text(context)
            if query_vector is not None and vectors:
                dense_used = True
                for node in active_nodes:
                    vector = vectors.get(node.id)
                    if vector is None or len(vector) != len(query_vector):
                        continue
                    dense_scores[node.id] = max(
                        0.0, min(1.0, cosine(query_vector, vector))
                    )
        rrf_k = max(1, int(getattr(self.config, "rrf_k", 60)))
        rank_maps = [
            self._rank_map(tag_scores, rrf_k),
            self._rank_map(lexical_raw, rrf_k),
        ]
        if dense_used:
            rank_maps.append(self._rank_map(dense_scores, rrf_k))
        raw_fused: Dict[str, float] = {node.id: 0.0 for node in active_nodes}
        for rank_map in rank_maps:
            for node_id, contribution in rank_map.items():
                raw_fused[node_id] = raw_fused.get(node_id, 0.0) + contribution
        max_fused = max(raw_fused.values(), default=0.0)
        relevance = {
            node_id: (value / max_fused if max_fused > 0.0 else 0.0)
            for node_id, value in raw_fused.items()
        }
        return QuerySignals(
            relevance=relevance,
            tag_overlap=tag_scores,
            lexical=lexical_normalized,
            dense=dense_scores,
            dense_used=dense_used,
        )

    # -- Hybrid similarity for ingest linking / candidate prefilter --------

    def find_similar(
        self,
        graph: "ContextGraph",
        node: Node,
        *,
        k: int = 5,
        min_similarity: float = 0.0,
        exclude: Optional[Iterable[str]] = None,
    ) -> List[SimilarityMatch]:
        """Find the top-*k* nodes most similar to *node*.

        Candidate recall is the union of the tag index buckets for the node's
        tags and the top dense neighbours (all nodes on small graphs). Each
        candidate is re-scored with a weighted fusion of dense cosine, token
        Jaccard and tag Jaccard. If dense vectors are unavailable, lexical
        token+tag fusion is used across the graph.
        """
        if k <= 0:
            return []
        excluded = set(exclude or ())
        excluded.add(node.id)
        candidates = [
            candidate
            for candidate in graph.all_nodes()
            if candidate.id not in excluded
        ]
        if not candidates:
            return []
        node_tokens = set(tokenize(self.node_text(node)))
        node_dense = self.embed_node(node) if self.dense_available else None
        dense_scores: Dict[str, float] = {}
        dense_active = self.dense_available and node_dense is not None
        if dense_active and node_dense is not None:
            vectors = self._node_vectors(graph, candidates)
            for candidate in candidates:
                vector = vectors.get(candidate.id)
                if vector is None or len(vector) != len(node_dense):
                    continue
                dense_scores[candidate.id] = max(
                    0.0, min(1.0, cosine(node_dense, vector))
                )
        if dense_active and dense_scores:
            tag_candidates = graph.candidates_for_tags(
                node.tags, exclude=excluded
            )
            dense_ranked = sorted(
                dense_scores.items(), key=lambda item: (-item[1], item[0])
            )
            top_dense = max(int(k) * 8, 50)
            candidate_ids = set(tag_candidates) | {
                node_id for node_id, _ in dense_ranked[:top_dense]
            }
        else:
            candidate_ids = {
                candidate.id for candidate in candidates
            }
        matches: List[SimilarityMatch] = []
        for candidate_id in candidate_ids:
            candidate = graph.get_node(candidate_id)
            if candidate is None or candidate.id in excluded:
                continue
            candidate_tokens = set(tokenize(self.node_text(candidate)))
            tag_similarity = jaccard(set(node.tags), set(candidate.tags))
            token_similarity = jaccard(node_tokens, candidate_tokens)
            dense_similarity = dense_scores.get(candidate.id, 0.0)
            if dense_active and candidate.id in dense_scores:
                score = (
                    0.5 * dense_similarity
                    + 0.3 * token_similarity
                    + 0.2 * tag_similarity
                )
                model = self.embedder_model
            else:
                score = 0.6 * token_similarity + 0.4 * tag_similarity
                model = None
            if score <= 0.0 or score < min_similarity:
                continue
            matches.append(
                SimilarityMatch(
                    node=candidate,
                    score=score,
                    tag_overlap=tag_similarity,
                    lexical=token_similarity,
                    dense=dense_similarity,
                    model=model,
                )
            )
        matches.sort(
            key=lambda match: (-match.score, -match.dense, match.node.id)
        )
        return matches[:k]
