"""Claim identity: fingerprints, repeat-safe ingestion and duplicate candidates.

Every ingestion path (paper ingest, document upload, the research reader)
creates claims through :func:`ingest_claim`, so the same proposition is not
stored twice:

* An exact fingerprint match (same normalized text) resolves to the existing
  claim. The new extraction is appended to the claim's ``extractions``
  provenance list, and a new source gets its own ``extracted_from`` edge, so
  one claim can be backed by several sources without being duplicated.
* A semantic near match (embedding cosine at or above the threshold, see
  :mod:`researchos.claim_similarity`, with the *same* polarity, hedging,
  quantifiers and numbers) creates a new claim flagged ``possible_duplicate``
  with a ``possible_duplicate_of`` edge for review. It is never merged
  automatically: similar meaning is not proof of equivalence.
* Anything else creates a new claim (``created_new``).
"""

from __future__ import annotations

import hashlib
import re
import time
import unicodedata
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Tuple

from ctxflow.models import Edge
from researchos.claim_similarity import ClaimSimilarity, get_claim_similarity
from researchos.claim_similarity import meaning_signature as _signature
from researchos.claims import _in_project, is_claim
from researchos.sources import claim_sources

FINGERPRINT_VERSION = "1"
MAX_EXTRACTIONS = 25
MAX_CLAIM_CHARS = 500
MIN_NEAR_DUPLICATE_TOKENS = 4
DEFAULT_SCOPE = "default"
RESOLUTIONS = ("created_new", "matched_existing", "possible_duplicate")

_QUOTES = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
                         "\u2013": "-", "\u2014": "-", "\u2212": "-", "\u00a0": " "})
_LIST_MARKER = re.compile(r"^\s*(?:\(?(?:\d{1,3}|[ivx]{1,5}|[a-h])[.)]|[-*\u2022])\s+", re.I)
_TRAILING = re.compile(r"[\s.;:!?]+$")
_SPACE_BEFORE_PUNCT = re.compile(r"\s+([,.;:!?)\]])")
_SPACE_AFTER_OPEN = re.compile(r"([(\[])\s+")
_TOKEN = re.compile(r"[a-z0-9]+(?:[.\-][a-z0-9]+)*")

_STOPWORDS = frozenset(
    "a an the of to in on for with by from as at is are was were be been being this that these "
    "those it its and or which who whom whose than then there their they we our us".split()
)


def normalize_claim_text(text: str) -> str:
    """Conservative normalization for exact matching.

    Only presentation differences are removed (unicode forms, case, quotes and
    dashes, list markers, spacing, trailing punctuation). Internal punctuation
    is kept because it carries meaning in formulas and qualifiers.
    """
    value = unicodedata.normalize("NFKC", str(text or "")).translate(_QUOTES).casefold()
    value = value.replace("n't", " not")
    value = _LIST_MARKER.sub("", value)
    value = " ".join(value.split())
    value = _SPACE_BEFORE_PUNCT.sub(r"\1", value)
    value = _SPACE_AFTER_OPEN.sub(r"\1", value)
    return _TRAILING.sub("", value)


def claim_fingerprint(text: str) -> str:
    """Stable identity of a claim's normalized text."""
    normalized = normalize_claim_text(text)
    digest = hashlib.sha256(f"v{FINGERPRINT_VERSION}:{normalized}".encode("utf-8")).hexdigest()
    return digest[:32]


def content_tokens(text: str) -> FrozenSet[str]:
    return frozenset(t for t in _TOKEN.findall(normalize_claim_text(text)) if t not in _STOPWORDS)


def meaning_signature(text: str) -> Tuple[Any, ...]:
    """Polarity, hedging, quantifiers and numbers (used by the rules verifier)."""
    return _signature(normalize_claim_text(text))


def _comparable(text: str) -> bool:
    return len(content_tokens(text)) >= MIN_NEAR_DUPLICATE_TOKENS


def is_possible_duplicate(
    left: str, right: str, similarity: Optional[ClaimSimilarity] = None
) -> Tuple[bool, float]:
    """Whether two different texts state the same claim, and the cosine of the pair."""
    if not (_comparable(left) and _comparable(right)):
        return False, 0.0
    similarity = similarity or get_claim_similarity()
    same, score, _ = similarity.compare(left, right)
    return same, score


def node_fingerprint(node: Any) -> str:
    metadata = node.metadata or {}
    stored = metadata.get("claim_fingerprint")
    return str(stored) if stored else claim_fingerprint(node.content or "")


class _NotOlder:
    """Exclusion set: every claim at or after a position in creation order."""

    def __init__(self, order: Dict[str, int], position: int) -> None:
        self._order = order
        self._position = position

    def __contains__(self, claim_id: object) -> bool:
        return self._order.get(str(claim_id), self._position) >= self._position


class ClaimIndex:
    """Fingerprints of one project's claims plus their embedding neighbourhood.

    Build one per ingestion batch and pass it to :func:`ingest_claim`; it is
    updated as claims are created. Building it embeds any claim whose vector
    is missing or stale in the vector store (pgvector or in-process).
    """

    def __init__(self, ctxflow: Any, project_id: Optional[str],
                 similarity: Optional[ClaimSimilarity] = None) -> None:
        self.project_id = project_id
        self.scope = project_id or DEFAULT_SCOPE
        self.similarity = similarity or get_claim_similarity()
        self._graph = ctxflow.graph
        self.by_fingerprint: Dict[str, str] = {}
        nodes = sorted(
            (
                n for n in ctxflow.graph.all_nodes()
                if is_claim(n) and (project_id is None or _in_project(n, project_id))
            ),
            key=lambda n: (n.timestamp, n.id),
        )
        for node in nodes:
            self.by_fingerprint.setdefault(node_fingerprint(node), node.id)
        self.similarity.sync(
            self.scope,
            [(n.id, node_fingerprint(n), n.content or "") for n in nodes if _comparable(n.content or "")],
        )

    def add(self, node: Any, vector: Optional[List[float]] = None) -> None:
        fingerprint = node_fingerprint(node)
        self.by_fingerprint.setdefault(fingerprint, node.id)
        if _comparable(node.content or ""):
            if vector is None:
                vector = self.similarity.embed([node.content or ""])[0]
            self.similarity.add(self.scope, node.id, fingerprint, vector)

    def embed(self, text: str) -> Optional[List[float]]:
        return self.similarity.embed([text])[0] if _comparable(text) else None

    def near_duplicate(
        self, text: str, exclude: Iterable[str] = (), vector: Optional[List[float]] = None
    ) -> Optional[Tuple[str, float, float]]:
        """Best verified match: ``(claim id, cosine, verification score)``, or ``None``.

        Retrieves the nearest stored claims above the candidate threshold, then
        verifies them all in one batch (NLI mutual entailment, or word rules).
        """
        if vector is None:
            vector = self.embed(text)
        if vector is None:
            return None
        skip = exclude if isinstance(exclude, (set, frozenset, _NotOlder)) else set(exclude)
        candidates: List[Tuple[str, str, float]] = []
        for node_id, score in self.similarity.nearest(self.scope, vector):
            if score < self.similarity.threshold:
                break
            if node_id in skip or not self._graph.has_node(node_id):
                continue  # excluded, or a stale vector of a merged or deleted claim
            candidates.append((node_id, self._graph.get_node(node_id).content or "", score))
        if not candidates:
            return None
        verdicts = self.similarity.verify(text, [(other, score) for _, other, score in candidates])
        matches = [
            (node_id, score, verified)
            for (node_id, _, score), (same, verified) in zip(candidates, verdicts) if same
        ]
        return max(matches, key=lambda m: (m[2], m[1])) if matches else None


@dataclass(frozen=True)
class ClaimResolution:
    claim_id: str
    outcome: str  # one of RESOLUTIONS
    duplicate_of: Optional[str] = None

    @property
    def created(self) -> bool:
        return self.outcome != "matched_existing"


def _extraction_record(metadata: Dict[str, Any], source_id: Optional[str], run_id: str) -> Dict[str, Any]:
    record: Dict[str, Any] = {"source_id": source_id, "at": time.time()}
    for key, field in (
        ("extraction_method", "method"), ("extractor_version", "version"), ("section", "section"),
        ("page", "page"), ("span_start", "span_start"), ("span_end", "span_end"),
        ("evidence_kind", "evidence_kind"), ("source_content_hash", "source_content_hash"),
    ):
        if metadata.get(key) is not None:
            record[field] = metadata[key]
    if run_id:
        record["run_id"] = run_id
    return record


def ingest_claim(
    ctxflow: Any,
    *,
    content: str,
    source_id: Optional[str],
    project_id: Optional[str],
    node_type: str = "claim",
    tags: Optional[set] = None,
    metadata: Optional[Dict[str, Any]] = None,
    check_contradictions: bool = True,
    index: Optional[ClaimIndex] = None,
    run_id: str = "",
) -> ClaimResolution:
    """Create a claim, or resolve it to an existing claim with the same text."""
    text = str(content or "").strip()[:MAX_CLAIM_CHARS]
    if not text:
        raise ValueError("claim text must be non-empty")
    index = index if index is not None else ClaimIndex(ctxflow, project_id)
    metadata = dict(metadata or {})
    fingerprint = claim_fingerprint(text)
    extraction = _extraction_record(metadata, source_id, run_id)

    existing_id = index.by_fingerprint.get(fingerprint)
    existing = ctxflow.graph.get_node(existing_id) if existing_id else None
    if existing is not None:
        existing_meta = dict(existing.metadata or {})
        extractions = list(existing_meta.get("extractions") or [])
        extractions.append(extraction)
        existing_meta["extractions"] = extractions[-MAX_EXTRACTIONS:]
        existing_meta.setdefault("claim_fingerprint", fingerprint)
        existing.metadata = existing_meta
        if source_id and source_id not in claim_sources(ctxflow, existing.id):
            ctxflow.graph.add_edge(
                Edge(source_id=source_id, target_id=existing.id, relation_type="extracted_from")
            )
        return ClaimResolution(existing.id, "matched_existing")

    vector = index.embed(text)
    candidate = index.near_duplicate(text, vector=vector)
    metadata.update(
        {
            "claim_fingerprint": fingerprint,
            "resolution": "possible_duplicate" if candidate else "created_new",
            "extractions": [extraction],
        }
    )
    if project_id and not metadata.get("project_id"):
        metadata["project_id"] = project_id
    if candidate:
        metadata["possible_duplicate_of"] = candidate[0]
        metadata["duplicate_similarity"] = _similarity_record(candidate[1], candidate[2], index.similarity)
    metadata.setdefault("review_status", "unreviewed")
    claim_id = ctxflow.ingest(
        content=text,
        node_type=node_type,
        source_id=source_id,
        relation_type="extracted_from",
        tags=tags,
        metadata=metadata,
        check_contradictions=check_contradictions,
    )
    if candidate:
        _link_possible_duplicate(ctxflow, claim_id, candidate[0],
                                 _similarity_record(candidate[1], candidate[2], index.similarity))
    node = ctxflow.graph.get_node(claim_id)
    if node is not None:
        index.add(node, vector)
    return ClaimResolution(
        claim_id, "possible_duplicate" if candidate else "created_new",
        candidate[0] if candidate else None,
    )


def _similarity_record(cosine_score: float, verified: float, similarity: ClaimSimilarity) -> Dict[str, Any]:
    return {"cosine": round(cosine_score, 4), "verification": round(verified, 4),
            "verifier": similarity.verifier.name, "method": similarity.method}


def _link_possible_duplicate(ctxflow: Any, claim_id: str, other_id: str, record: Dict[str, Any]) -> None:
    ctxflow.graph.add_edge(
        Edge(
            source_id=claim_id,
            target_id=other_id,
            relation_type="possible_duplicate_of",
            weight=record["cosine"],
            confidence=max(0.0, min(1.0, record["verification"])),
            created_by="embedding",
            metadata=dict(record),
        )
    )


def near_duplicate_pairs(
    ctxflow: Any, project_id: str, similarity: Optional[ClaimSimilarity] = None
) -> List[Dict[str, Any]]:
    """Semantic near-duplicate pairs among existing claims (newer -> older).

    Used to audit projects ingested before semantic detection existed. Exact
    duplicates are excluded (see :func:`duplicate_groups`).
    """
    index = ClaimIndex(ctxflow, project_id, similarity)
    claims = sorted(
        (n for n in ctxflow.graph.all_nodes() if is_claim(n) and _in_project(n, project_id)),
        key=lambda n: (n.timestamp, n.id),
    )
    order = {n.id: i for i, n in enumerate(claims)}
    comparable = [n for n in claims if _comparable(n.content or "")]
    vectors = index.similarity.embed([n.content or "" for n in comparable]) if comparable else []
    pairs: List[Dict[str, Any]] = []
    for node, vector in zip(comparable, vectors):
        fingerprint = node_fingerprint(node)
        # Only older claims are candidates, so each pair is reported once.
        match = index.near_duplicate(node.content or "", exclude=_NotOlder(order, order[node.id]), vector=vector)
        if match is None or node_fingerprint(ctxflow.graph.get_node(match[0])) == fingerprint:
            continue
        pairs.append({
            "claim_id": node.id,
            "possible_duplicate_of": match[0],
            "similarity": round(match[1], 4),
            "verification": round(match[2], 4),
            "text": (node.content or "")[:200],
            "other_text": (ctxflow.graph.get_node(match[0]).content or "")[:200],
            "already_flagged": (node.metadata or {}).get("possible_duplicate_of") == match[0],
        })
    return pairs


def flag_near_duplicates(
    ctxflow: Any, pairs: List[Dict[str, Any]], similarity: ClaimSimilarity
) -> int:
    """Mark unreviewed claims from :func:`near_duplicate_pairs` as possible duplicates."""
    flagged = 0
    for pair in pairs:
        node = ctxflow.graph.get_node(pair["claim_id"])
        if node is None or pair["already_flagged"]:
            continue
        metadata = dict(node.metadata or {})
        if str(metadata.get("review_status") or "unreviewed") != "unreviewed":
            continue
        record = _similarity_record(pair["similarity"], pair["verification"], similarity)
        metadata.update({
            "resolution": "possible_duplicate",
            "possible_duplicate_of": pair["possible_duplicate_of"],
            "duplicate_similarity": record,
        })
        node.metadata = metadata
        _link_possible_duplicate(ctxflow, node.id, pair["possible_duplicate_of"], record)
        flagged += 1
    return flagged


def duplicate_groups(ctxflow: Any, project_id: str) -> List[Dict[str, Any]]:
    """Claims sharing a fingerprint, oldest first (for audits and cleanup)."""
    groups: Dict[str, List[Any]] = {}
    for node in ctxflow.graph.all_nodes():
        if is_claim(node) and _in_project(node, project_id):
            groups.setdefault(node_fingerprint(node), []).append(node)
    result = []
    for fingerprint, nodes in groups.items():
        if len(nodes) < 2:
            continue
        nodes.sort(key=lambda n: (n.timestamp, n.id))
        result.append(
            {
                "fingerprint": fingerprint,
                "text": nodes[0].content,
                "claims": [
                    {
                        "claim_id": n.id,
                        "source_ids": claim_sources(ctxflow, n.id),
                        "review_status": str((n.metadata or {}).get("review_status") or "unreviewed"),
                        "extraction_method": (n.metadata or {}).get("extraction_method"),
                        "status": str(getattr(n.status, "value", n.status)),
                    }
                    for n in nodes
                ],
            }
        )
    return sorted(result, key=lambda g: (-len(g["claims"]), g["text"]))


def merge_duplicate_group(ctxflow: Any, claim_ids: List[str]) -> Dict[str, Any]:
    """Fold exact duplicates into the oldest claim, keeping all provenance.

    Sources and edges of the duplicates move to the kept claim; their
    extractions are appended. Conflicting review decisions are not resolved
    silently: the kept claim is set back to ``unreviewed`` and flagged.
    """
    nodes = [ctxflow.graph.get_node(cid) for cid in claim_ids]
    nodes = sorted((n for n in nodes if n is not None), key=lambda n: (n.timestamp, n.id))
    if len(nodes) < 2:
        return {"kept": nodes[0].id if nodes else None, "removed": [], "review_conflict": False}
    keep, others = nodes[0], nodes[1:]
    graph = ctxflow.graph
    meta = dict(keep.metadata or {})
    extractions = list(meta.get("extractions") or [])
    decisions = {str((n.metadata or {}).get("review_status") or "unreviewed") for n in nodes}
    for other in others:
        other_meta = other.metadata or {}
        extractions.extend(other_meta.get("extractions") or [
            _extraction_record(other_meta, (claim_sources(ctxflow, other.id) or [None])[0], "")
        ])
        for edge in graph.get_edges_to(other.id):
            if edge.source_id != keep.id and not graph.has_edge(edge.source_id, keep.id, edge.relation_type):
                graph.add_edge(Edge(edge.source_id, keep.id, edge.relation_type, edge.weight,
                                    edge.timestamp, dict(edge.metadata), edge.confidence, edge.created_by))
        for edge in graph.get_edges_from(other.id):
            if edge.target_id != keep.id and not graph.has_edge(keep.id, edge.target_id, edge.relation_type):
                graph.add_edge(Edge(keep.id, edge.target_id, edge.relation_type, edge.weight,
                                    edge.timestamp, dict(edge.metadata), edge.confidence, edge.created_by))
        for node in graph.all_nodes():
            if node.superseded_by == other.id:
                node.superseded_by = keep.id
        graph.remove_node(other.id)
    reviewed = decisions - {"unreviewed"}
    conflict = len(reviewed) > 1
    meta["extractions"] = extractions[-MAX_EXTRACTIONS:]
    meta["claim_fingerprint"] = node_fingerprint(keep)
    meta["merged_claim_ids"] = sorted(
        set(meta.get("merged_claim_ids") or []) | {n.id for n in others}
    )
    if conflict:
        meta["review_status"] = "unreviewed"
        meta["review_conflict"] = sorted(reviewed)
    elif reviewed and str(meta.get("review_status") or "unreviewed") == "unreviewed":
        meta["review_status"] = next(iter(reviewed))
    keep.metadata = meta
    return {"kept": keep.id, "removed": [n.id for n in others], "review_conflict": conflict}
