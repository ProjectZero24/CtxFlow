"""Semantic near-duplicate detection for claims: pgvector retrieval + NLI verification.

Exact duplicates are resolved by fingerprint in :mod:`researchos.claim_identity`.
Rewordings are found in two stages:

1. **Retrieve** (recall): claims are embedded (local BGE Small) and the
   nearest stored claims are fetched by cosine similarity, from
   PostgreSQL/pgvector (HNSW index) when the project graph lives in
   PostgreSQL, or from an in-process index otherwise. Cosine is only a
   prefilter: on the evaluation set BGE scores "X holds" vs "X does not hold"
   at 0.99 while genuine paraphrases score 0.80-0.94, so similarity cannot
   decide equivalence.
2. **Verify** (precision): a natural-language-inference cross-encoder must
   find that each claim entails the other (mutual entailment), and both must
   state the same numbers. Without the NLI model, a conservative rules check
   (high cosine plus the same polarity, hedging, quantifiers and numbers) is
   used and reported as such.

A verified match is only ever *flagged* ``possible_duplicate`` for review,
never merged.

Configuration:

``RESEARCHOS_CLAIM_EMBEDDER``
    ``auto`` (default: BGE when ``sentence-transformers`` is installed, else
    the lexical hash embedder with a warning), ``bge`` (required) or ``hash``.
``RESEARCHOS_CLAIM_VERIFIER``
    ``auto`` (default: NLI when available, else rules), ``nli`` or ``rules``.
``RESEARCHOS_CLAIM_VECTOR_STORE``
    ``auto`` (default: pgvector when ``RESEARCHOS_GRAPH_BACKEND=postgres``),
    ``pgvector`` or ``memory``.
``RESEARCHOS_CLAIM_SIMILARITY_THRESHOLD``
    Minimum cosine for a candidate; defaults per embedder and verifier.
``RESEARCHOS_CLAIM_ENTAILMENT_THRESHOLD``
    Minimum mutual entailment probability for NLI verification (0.5).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import math
import os
import re
import threading
from typing import Any, Dict, List, Optional, Protocol, Sequence, Tuple

logger = logging.getLogger(__name__)

EMBED_BATCH = 64
NEAREST_K = 10
NLI_MODEL_NAME = "cross-encoder/nli-deberta-v3-xsmall"
DEFAULT_ENTAILMENT_THRESHOLD = 0.5
# Cosine thresholds calibrated on researchos.eval.claim_resolution. With NLI the
# cosine only selects candidates, so it is set for recall; without it, it is
# the main signal and set high.
CANDIDATE_THRESHOLDS = {
    ("BAAI/bge-small-en-v1.5", "nli"): 0.75,
    ("BAAI/bge-small-en-v1.5", "rules"): 0.9,
    ("hash-v1", "nli"): 0.5,
    ("hash-v1", "rules"): 0.9,
}
FALLBACK_THRESHOLD = 0.9

_TOKEN = re.compile(r"[a-z0-9]+(?:[.\-][a-z0-9]+)*")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*%?")
_NEGATIONS = frozenset(
    "not no never none nor neither without cannot fail fails failed unable lack lacks absent".split()
)
_HEDGES = frozenset(
    "may might could can should would likely unlikely possibly probably perhaps suggest suggests "
    "suggested conjecture conjectured hypothesize hypothesized appear appears seem seems".split()
)
_QUANTIFIER_CLASS = {
    "all": "universal", "every": "universal", "each": "universal", "always": "universal",
    "some": "some", "sometimes": "some", "several": "some",
    "most": "most", "many": "most", "often": "most",
    "few": "few", "rarely": "few", "only": "only",
}


def meaning_signature(normalized: str) -> Tuple[Any, ...]:
    """Features that must agree for two similar sentences to be the same claim (rules mode).

    ``normalized`` is the output of ``claim_identity.normalize_claim_text``.
    Polarity and hedging are compared as booleans (``fails to`` and ``does not``
    are both negative); quantifiers by class; numbers exactly. These word rules
    are conservative: they also reject some true paraphrases, which is why the
    NLI verifier is preferred.
    """
    words = set(_TOKEN.findall(normalized))
    return (
        bool(words & _NEGATIONS),
        bool(words & _HEDGES),
        frozenset(_QUANTIFIER_CLASS[w] for w in words if w in _QUANTIFIER_CLASS),
        numbers_in(normalized),
    )


def numbers_in(text: str) -> frozenset:
    return frozenset(_NUMBER.findall(text))


def cosine(left: Sequence[float], right: Sequence[float]) -> float:
    dot = sum(a * b for a, b in zip(left, right))
    norm = math.sqrt(sum(a * a for a in left)) * math.sqrt(sum(b * b for b in right))
    return dot / norm if norm else 0.0


# ---------------------------------------------------------------------------
# Embedders (synchronous facade over ctxflow.memory.embeddings)
# ---------------------------------------------------------------------------


def _run_coroutine(coro: Any) -> Any:
    """Run a coroutine to completion from sync code, even inside a running loop."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


class SyncEmbedder:
    """Synchronous batch embedding for request handlers and worker threads."""

    def __init__(self, embedder: Any) -> None:
        self.embedder = embedder
        self.model = str(embedder.model)
        self.dimension = int(embedder.dimension)

    def embed(self, texts: Sequence[str]) -> List[List[float]]:
        from ctxflow.memory.embeddings import embed_texts

        texts = [t if t.strip() else "." for t in texts]
        vectors: List[List[float]] = []
        for start in range(0, len(texts), EMBED_BATCH):
            batch = texts[start : start + EMBED_BATCH]
            encode = getattr(self.embedder, "_encode", None)
            vectors.extend(encode(batch) if callable(encode) else _run_coroutine(embed_texts(self.embedder, batch)))
        return vectors


def create_claim_embedder(choice: Optional[str] = None) -> SyncEmbedder:
    from ctxflow.memory.embeddings import HashEmbedder, LocalBGEEmbedder

    choice = (choice or os.getenv("RESEARCHOS_CLAIM_EMBEDDER") or "auto").strip().lower()
    if choice not in {"auto", "bge", "hash"}:
        raise ValueError("RESEARCHOS_CLAIM_EMBEDDER must be auto, bge or hash")
    if choice == "hash":
        return SyncEmbedder(HashEmbedder(dimension=384))
    try:
        return SyncEmbedder(LocalBGEEmbedder())
    except RuntimeError as exc:
        if choice == "bge":
            raise
        logger.warning(
            "Claim similarity is using the lexical hash embedder (install the "
            "'local-embeddings' extra for semantic BGE embeddings): %s", exc)
        return SyncEmbedder(HashEmbedder(dimension=384))


# ---------------------------------------------------------------------------
# Vector stores
# ---------------------------------------------------------------------------


class ClaimVectorStore(Protocol):
    name: str

    def fingerprints(self, scope: str, model: str) -> Dict[str, str]: ...

    def upsert(self, scope: str, model: str, rows: Sequence[Tuple[str, str, List[float]]]) -> None: ...

    def nearest(self, scope: str, model: str, vector: List[float], k: int) -> List[Tuple[str, float]]: ...

    def delete(self, scope: str, claim_ids: Sequence[str]) -> None: ...


class MemoryClaimVectorStore:
    """Process-local vectors (cosine by exhaustive scan); used without PostgreSQL."""

    name = "memory"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: Dict[Tuple[str, str], Dict[str, Tuple[str, List[float]]]] = {}

    def fingerprints(self, scope: str, model: str) -> Dict[str, str]:
        with self._lock:
            return {cid: fp for cid, (fp, _) in self._rows.get((scope, model), {}).items()}

    def upsert(self, scope: str, model: str, rows: Sequence[Tuple[str, str, List[float]]]) -> None:
        with self._lock:
            bucket = self._rows.setdefault((scope, model), {})
            for claim_id, fingerprint, vector in rows:
                bucket[claim_id] = (fingerprint, list(vector))

    def nearest(self, scope: str, model: str, vector: List[float], k: int) -> List[Tuple[str, float]]:
        with self._lock:
            items = list(self._rows.get((scope, model), {}).items())
        scored = [(cid, cosine(vector, vec)) for cid, (_, vec) in items]
        return sorted(scored, key=lambda item: -item[1])[:k]

    def delete(self, scope: str, claim_ids: Sequence[str]) -> None:
        with self._lock:
            for (bucket_scope, _), bucket in self._rows.items():
                if bucket_scope == scope:
                    for claim_id in claim_ids:
                        bucket.pop(claim_id, None)


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS project_claim_embeddings (
    project_id TEXT NOT NULL,
    claim_id TEXT NOT NULL,
    embedding_model TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    embedding VECTOR({dimension}) NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (project_id, claim_id, embedding_model)
);
CREATE INDEX IF NOT EXISTS project_claim_embeddings_hnsw_idx
    ON project_claim_embeddings USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS project_claim_embeddings_scope_idx
    ON project_claim_embeddings (project_id, embedding_model);
"""


def _vector_literal(values: Sequence[float]) -> str:
    return "[" + ",".join(repr(float(v)) for v in values) + "]"


class PgVectorClaimStore:
    """Claim vectors in PostgreSQL with an HNSW cosine index (pgvector).

    ``run`` executes a coroutine to completion (the graph backend's private
    event loop), so this store can be used from synchronous code.
    """

    name = "pgvector"

    def __init__(self, pool: Any, run: Any, *, dimension: int = 384) -> None:
        self._pool = pool
        self._run = run
        self.dimension = dimension
        self._ready = False
        self._lock = threading.Lock()

    def ensure_schema(self) -> None:
        with self._lock:
            if self._ready:
                return

            async def create() -> None:
                async with self._pool.acquire() as connection:
                    try:
                        await connection.execute("CREATE EXTENSION IF NOT EXISTS vector")
                    except Exception as exc:  # noqa: BLE001 - may need a superuser; 001 migration creates it
                        logger.info("Could not create the vector extension (%s); assuming it exists", exc)
                    await connection.execute(_SCHEMA_SQL.format(dimension=int(self.dimension)))

            self._run(create())
            self._ready = True

    def _fetch(self, sql: str, *args: Any) -> List[Any]:
        self.ensure_schema()

        async def query() -> List[Any]:
            async with self._pool.acquire() as connection:
                return list(await connection.fetch(sql, *args))

        return self._run(query())

    def fingerprints(self, scope: str, model: str) -> Dict[str, str]:
        rows = self._fetch(
            "SELECT claim_id, fingerprint FROM project_claim_embeddings "
            "WHERE project_id = $1 AND embedding_model = $2", scope, model)
        return {row["claim_id"]: row["fingerprint"] for row in rows}

    def upsert(self, scope: str, model: str, rows: Sequence[Tuple[str, str, List[float]]]) -> None:
        if not rows:
            return
        self.ensure_schema()
        payload = [(scope, cid, model, fp, _vector_literal(vec)) for cid, fp, vec in rows]

        async def write() -> None:
            async with self._pool.acquire() as connection:
                await connection.executemany(
                    "INSERT INTO project_claim_embeddings "
                    "(project_id, claim_id, embedding_model, fingerprint, embedding) "
                    "VALUES ($1, $2, $3, $4, $5::vector) "
                    "ON CONFLICT (project_id, claim_id, embedding_model) DO UPDATE SET "
                    "fingerprint = EXCLUDED.fingerprint, embedding = EXCLUDED.embedding, updated_at = NOW()",
                    payload,
                )

        self._run(write())

    def nearest(self, scope: str, model: str, vector: List[float], k: int) -> List[Tuple[str, float]]:
        rows = self._fetch(
            "SELECT claim_id, 1 - (embedding <=> $3::vector) AS score FROM project_claim_embeddings "
            "WHERE project_id = $1 AND embedding_model = $2 "
            "ORDER BY embedding <=> $3::vector LIMIT $4",
            scope, model, _vector_literal(vector), int(k))
        return [(row["claim_id"], float(row["score"])) for row in rows]

    def delete(self, scope: str, claim_ids: Sequence[str]) -> None:
        if claim_ids:
            self._fetch(
                "DELETE FROM project_claim_embeddings WHERE project_id = $1 AND claim_id = ANY($2::text[]) "
                "RETURNING claim_id", scope, list(claim_ids))


# ---------------------------------------------------------------------------
# Verifiers: decide whether a retrieved candidate states the same claim
# ---------------------------------------------------------------------------


def _normalized(text: str) -> str:
    from researchos.claim_identity import normalize_claim_text  # local: avoids an import cycle

    return normalize_claim_text(text)


class RulesVerifier:
    """Same polarity, hedging, quantifier class and numbers (conservative word rules)."""

    kind = "rules"
    name = "rules"

    def verify(self, text: str, candidates: Sequence[Tuple[str, float]]) -> List[Tuple[bool, float]]:
        signature = meaning_signature(_normalized(text))
        return [(meaning_signature(_normalized(other)) == signature, cosine_score)
                for other, cosine_score in candidates]


class NliVerifier:
    """Mutual entailment with an NLI cross-encoder, plus identical numbers.

    Two claims are the same proposition when each entails the other. NLI
    handles negation, hedging, scope and changed subjects that embeddings and
    word rules miss; numbers are still compared exactly because NLI models are
    unreliable on them. The model loads on first use.
    """

    kind = "nli"

    def __init__(self, model_name: str = NLI_MODEL_NAME, *, threshold: Optional[float] = None,
                 model: Any = None) -> None:
        if threshold is None:
            raw = os.getenv("RESEARCHOS_CLAIM_ENTAILMENT_THRESHOLD", "").strip()
            threshold = float(raw) if raw else DEFAULT_ENTAILMENT_THRESHOLD
        if not 0.0 < threshold <= 1.0:
            raise ValueError("entailment threshold must be in (0, 1]")
        self.model_name = model_name
        self.name = f"nli:{model_name}"
        self.threshold = threshold
        self._model = model
        self._entail_index: Optional[int] = None
        self._lock = threading.Lock()

    def load(self) -> None:
        with self._lock:
            if self._model is None:
                try:
                    from sentence_transformers import CrossEncoder
                except ImportError as exc:
                    raise RuntimeError("NLI verification requires the 'sentence-transformers' package") from exc
                try:
                    self._model = CrossEncoder(self.model_name)
                except Exception as exc:  # noqa: BLE001 - download or load failure
                    raise RuntimeError(f"Failed to load NLI model {self.model_name!r}: {exc}") from exc
            if self._entail_index is None:
                labels = getattr(getattr(getattr(self._model, "model", None), "config", None), "id2label", None) or {}
                matches = [int(i) for i, label in labels.items() if str(label).lower().startswith("entail")]
                self._entail_index = matches[0] if matches else 1

    def entailment(self, pairs: Sequence[Tuple[str, str]]) -> List[float]:
        """Entailment probability for each (premise, hypothesis) pair."""
        self.load()
        if not pairs:
            return []
        with self._lock:
            probs = self._model.predict(list(pairs), apply_softmax=True, show_progress_bar=False)
        return [float(row[self._entail_index]) for row in probs]

    def verify(self, text: str, candidates: Sequence[Tuple[str, float]]) -> List[Tuple[bool, float]]:
        if not candidates:
            return []
        others = [other for other, _ in candidates]
        scores = self.entailment([(text, o) for o in others] + [(o, text) for o in others])
        n = len(others)
        numbers = numbers_in(_normalized(text))
        results = []
        for i, other in enumerate(others):
            mutual = min(scores[i], scores[i + n])
            results.append((mutual >= self.threshold and numbers_in(_normalized(other)) == numbers, mutual))
        return results


class _FallbackVerifier:
    """NLI when it loads, otherwise rules (``RESEARCHOS_CLAIM_VERIFIER=auto``)."""

    def __init__(self, nli: NliVerifier) -> None:
        self._nli: Optional[NliVerifier] = nli
        self._rules = RulesVerifier()

    @property
    def active(self) -> Any:
        return self._nli or self._rules

    @property
    def kind(self) -> str:
        return self.active.kind

    @property
    def name(self) -> str:
        return self.active.name

    def verify(self, text: str, candidates: Sequence[Tuple[str, float]]) -> List[Tuple[bool, float]]:
        if self._nli is not None:
            try:
                return self._nli.verify(text, candidates)
            except RuntimeError as exc:
                logger.warning("NLI claim verification unavailable; using word rules instead: %s", exc)
                self._nli = None
        return self._rules.verify(text, candidates)


def create_claim_verifier(choice: Optional[str] = None) -> Any:
    choice = (choice or os.getenv("RESEARCHOS_CLAIM_VERIFIER") or "auto").strip().lower()
    if choice not in {"auto", "nli", "rules"}:
        raise ValueError("RESEARCHOS_CLAIM_VERIFIER must be auto, nli or rules")
    if choice == "rules":
        return RulesVerifier()
    if choice == "nli":
        verifier = NliVerifier()
        verifier.load()  # fail fast when NLI was explicitly requested
        return verifier
    try:
        import sentence_transformers  # noqa: F401
    except ImportError:
        logger.warning("Claim verification is using word rules (install the 'local-embeddings' "
                       "extra for NLI verification).")
        return RulesVerifier()
    return _FallbackVerifier(NliVerifier())


# ---------------------------------------------------------------------------
# Similarity service
# ---------------------------------------------------------------------------


class ClaimSimilarity:
    """Embed claims, keep their vectors in a store, retrieve and verify near neighbours."""

    def __init__(self, embedder: SyncEmbedder, store: ClaimVectorStore, *,
                 threshold: Optional[float] = None, verifier: Any = None) -> None:
        self.embedder = embedder
        self.store = store
        self.verifier = verifier if verifier is not None else RulesVerifier()
        self._threshold = threshold
        if threshold is not None and not 0.0 < threshold <= 1.0:
            raise ValueError("claim similarity threshold must be in (0, 1]")

    @property
    def threshold(self) -> float:
        """Minimum cosine for a candidate (depends on the active verifier)."""
        if self._threshold is not None:
            return self._threshold
        raw = os.getenv("RESEARCHOS_CLAIM_SIMILARITY_THRESHOLD", "").strip()
        if raw:
            return float(raw)
        return CANDIDATE_THRESHOLDS.get((self.embedder.model, self.verifier.kind), FALLBACK_THRESHOLD)

    @property
    def model(self) -> str:
        return self.embedder.model

    @property
    def method(self) -> str:
        return f"embedding:{self.embedder.model}@{self.store.name}+{self.verifier.name}"

    def describe(self) -> Dict[str, Any]:
        return {
            "method": "embedding+verification",
            "model": self.model,
            "store": self.store.name,
            "candidate_threshold": self.threshold,
            "verifier": self.verifier.name,
            "entailment_threshold": getattr(getattr(self.verifier, "active", self.verifier), "threshold", None),
            "semantic": self.model != "hash-v1",
        }

    def embed(self, texts: Sequence[str]) -> List[List[float]]:
        return self.embedder.embed(list(texts))

    def sync(self, scope: str, claims: Sequence[Tuple[str, str, str]]) -> int:
        """Embed claims (``id, fingerprint, text``) missing or stale in the store."""
        known = self.store.fingerprints(scope, self.model)
        missing = [(cid, fp, text) for cid, fp, text in claims if known.get(cid) != fp]
        if missing:
            vectors = self.embed([text for _, _, text in missing])
            self.store.upsert(scope, self.model, [(cid, fp, vec) for (cid, fp, _), vec in zip(missing, vectors)])
        return len(missing)

    def add(self, scope: str, claim_id: str, fingerprint: str, vector: List[float]) -> None:
        self.store.upsert(scope, self.model, [(claim_id, fingerprint, vector)])

    def nearest(self, scope: str, vector: List[float], k: int = NEAREST_K) -> List[Tuple[str, float]]:
        return self.store.nearest(scope, self.model, vector, k)

    def verify(self, text: str, candidates: Sequence[Tuple[str, float]]) -> List[Tuple[bool, float]]:
        """For each (candidate text, cosine): (same claim?, verification score)."""
        return self.verifier.verify(text, candidates)

    def remove(self, scope: str, claim_ids: Sequence[str]) -> None:
        self.store.delete(scope, claim_ids)

    def compare(self, left: str, right: str) -> Tuple[bool, float, float]:
        """(possible duplicate?, cosine, verification score) for two texts."""
        a, b = self.embed([left, right])
        score = cosine(a, b)
        if score < self.threshold:
            return False, score, 0.0
        same, verified = self.verify(left, [(right, score)])[0]
        return same, score, verified

    def score(self, left: str, right: str) -> float:
        a, b = self.embed([left, right])
        return cosine(a, b)


_default: Optional[ClaimSimilarity] = None
_default_lock = threading.Lock()


def vector_store_choice(value: Optional[str] = None) -> str:
    choice = (value or os.getenv("RESEARCHOS_CLAIM_VECTOR_STORE") or "auto").strip().lower()
    if choice not in {"auto", "pgvector", "memory"}:
        raise ValueError("RESEARCHOS_CLAIM_VECTOR_STORE must be auto, pgvector or memory")
    return choice


def configure_claim_similarity(graph_backend: Any = None, *, embedder: Optional[SyncEmbedder] = None,
                               threshold: Optional[float] = None, verifier: Any = None) -> ClaimSimilarity:
    """Build and install the process default, using pgvector when available.

    ``graph_backend`` is a :class:`researchos.graph_backend.PostgresGraphBackend`
    (or ``None``); its pool and event loop are reused for the vector table.
    """
    global _default
    choice = vector_store_choice()
    embedder = embedder or create_claim_embedder()
    verifier = verifier if verifier is not None else create_claim_verifier()
    pool = getattr(graph_backend, "pool", None)
    if choice == "pgvector" and pool is None:
        raise ValueError("RESEARCHOS_CLAIM_VECTOR_STORE=pgvector needs RESEARCHOS_GRAPH_BACKEND=postgres")
    store: ClaimVectorStore
    if pool is not None and choice != "memory":
        pg = PgVectorClaimStore(pool, graph_backend.run, dimension=embedder.dimension)
        pg.ensure_schema()
        store = pg
    else:
        store = MemoryClaimVectorStore()
    similarity = ClaimSimilarity(embedder, store, threshold=threshold, verifier=verifier)
    with _default_lock:
        _default = similarity
    logger.info("Claim similarity: %s (candidate cosine >= %.2f)", similarity.method, similarity.threshold)
    return similarity


def get_claim_similarity() -> ClaimSimilarity:
    """The process default; an in-memory store with the configured embedder and verifier."""
    global _default
    with _default_lock:
        if _default is None:
            _default = ClaimSimilarity(create_claim_embedder(), MemoryClaimVectorStore(),
                                       verifier=create_claim_verifier())
        return _default


def set_claim_similarity(similarity: Optional[ClaimSimilarity]) -> None:
    global _default
    with _default_lock:
        _default = similarity
