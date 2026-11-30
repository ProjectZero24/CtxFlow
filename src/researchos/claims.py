"""Claim provenance, listing and human review for a project's graph.

Claims are graph nodes extracted from a source. Each carries provenance set at
ingestion (origin, extraction method/version, page, section, source hash) and a
review status. Rejected claims are never packed as evidence or cited.
"""

from __future__ import annotations

import re
import time
from typing import Any, Collection, Dict, Iterable, List, Optional, Set

from ctxflow.vocabulary import RelationCategory, relations_in
from researchos.report_policy import topic_tokens
from researchos.sources import (
    CLAIM_ORIGIN_DEFAULT,
    SOURCE_NODE_TYPES,
    claim_sources,
    node_status,
)

CLAIM_NODE_TYPES = frozenset({"claim", "result", "method", "finding", "hypothesis"})
REVIEW_DECISIONS = ("accepted", "rejected", "unreviewed")
PRIORITY_TIERS = ("high", "medium", "low")
SENTENCE_SPLIT_VERSION = "1"
MAX_REVIEW_NOTE = 2000
MAX_HISTORY = 100
MAX_BATCH_REVIEW = 500
_FRAMING = re.compile(
    r"^\s*(?:in this (?:paper|work|study|article)|this (?:paper|work|study|article)|here,? we"
    r"|we (?:propose|present|introduce|describe|study|investigate|consider|report|discuss)"
    r"|our (?:approach|method|paper|work))\b",
    re.IGNORECASE,
)


class ClaimError(ValueError):
    """A claim cannot be found or reviewed."""


def claim_provenance(
    extraction_method: str,
    extractor_version: str,
    *,
    page: Optional[int] = None,
    section: Optional[str] = None,
    source_content_hash: Optional[str] = None,
    origin: str = CLAIM_ORIGIN_DEFAULT,
) -> Dict[str, Any]:
    """Metadata every newly extracted claim starts with."""
    return {
        "origin": origin,
        "extraction_method": extraction_method,
        "extractor_version": extractor_version,
        "review_status": "unreviewed",
        "page": page,
        "section": section,
        "source_content_hash": source_content_hash,
    }


def is_claim(node: Any) -> bool:
    if node is None or node.node_type in SOURCE_NODE_TYPES:
        return False
    metadata = node.metadata or {}
    return node.node_type in CLAIM_NODE_TYPES or bool(metadata.get("extraction_method"))


def review_status(node: Any) -> str:
    return str((node.metadata or {}).get("review_status") or "unreviewed")


def rejected_claim_ids(graph: Any) -> Set[str]:
    return {
        node.id
        for node in graph.graph.all_nodes()
        if is_claim(node) and review_status(node) == "rejected"
    }


def _in_project(node: Any, project_id: str) -> bool:
    return str((node.metadata or {}).get("project_id") or project_id) == project_id


def review_priority(
    graph: Any,
    node: Any,
    *,
    objective_tokens: Collection[str] = (),
    cited: Collection[str] = (),
) -> Dict[str, Any]:
    """How urgently an unreviewed claim needs a human, and why.

    Deterministic signals only (no model confidence): conflicts, review
    disagreements, use in a report, missing provenance, duplicate candidates,
    relevance to the objective and corroboration raise priority; framing
    sentences ("In this paper we ...") are routine and drop to ``low``.
    Reviewed claims have tier ``none``.
    """
    if review_status(node) != "unreviewed":
        return {"tier": "none", "score": 0, "reasons": []}
    metadata = node.metadata or {}
    score = 0
    reasons: List[str] = []

    def bump(points: int, reason: str) -> None:
        nonlocal score
        score += points
        reasons.append(reason)

    relations = {e.relation_type for e in graph.graph.get_edges_from(node.id)}
    relations |= {e.relation_type for e in graph.graph.get_edges_to(node.id)}
    if node_status(node) in ("contested", "superseded") or relations & {"contradicts", "supersedes"}:
        bump(40, "conflict")
    if metadata.get("review_conflict"):
        bump(40, "review_conflict")
    if node.id in cited:
        bump(30, "cited_in_report")
    sources = claim_sources(graph, node.id)
    if not sources:
        bump(25, "missing_provenance")
    elif len(sources) > 1:
        bump(10, "multi_source")
    if metadata.get("resolution") == "possible_duplicate":
        bump(15, "possible_duplicate")
    wanted = set(objective_tokens)
    if wanted and len(wanted & topic_tokens(node.content or "")) / len(wanted) >= 0.3:
        bump(20, "relevant_to_objective")
    framing = bool(_FRAMING.match(node.content or ""))
    if framing:
        bump(-30, "framing_sentence")
    tier = "high" if score >= 40 else "medium" if score >= 15 else "low"
    return {"tier": "low" if framing else tier, "score": score, "reasons": reasons}


def _summary(graph: Any, node: Any) -> Dict[str, Any]:
    metadata = node.metadata or {}
    sources = claim_sources(graph, node.id)
    source = graph.graph.get_node(sources[0]) if sources else None
    return {
        "claim_id": node.id,
        "text": node.content,
        "node_type": node.node_type,
        "status": node_status(node),
        "origin": str(metadata.get("origin") or CLAIM_ORIGIN_DEFAULT),
        "review_status": review_status(node),
        "extraction_method": metadata.get("extraction_method"),
        "extractor_version": metadata.get("extractor_version"),
        "page": metadata.get("page"),
        "section": metadata.get("section"),
        "source_ids": sources,
        "source_count": len(sources),
        "source_title": str(
            ((source.metadata or {}).get("title") if source is not None else "")
            or metadata.get("source_paper")
            or ""
        ),
        "reviewed_at": metadata.get("reviewed_at"),
        "timestamp": node.timestamp,
        "extraction_count": max(1, len(metadata.get("extractions") or [])),
        "resolution": metadata.get("resolution") or "created_new",
        "possible_duplicate_of": metadata.get("possible_duplicate_of"),
        "review_conflict": list(metadata.get("review_conflict") or []),
    }


def list_claims(
    graph: Any,
    project_id: str,
    *,
    review: Optional[str] = None,
    source_id: Optional[str] = None,
    status: Optional[str] = None,
    query: str = "",
    offset: int = 0,
    limit: int = 50,
    priority: Optional[str] = None,
    sort: str = "timestamp",
    objective: str = "",
    cited: Collection[str] = (),
) -> Dict[str, Any]:
    needle = query.strip().lower()
    counts = {decision: 0 for decision in REVIEW_DECISIONS}
    priority_counts = {tier: 0 for tier in PRIORITY_TIERS}
    objective_tokens = topic_tokens(objective)
    matched: List[Dict[str, Any]] = []
    nodes = sorted(
        (n for n in graph.graph.all_nodes() if is_claim(n) and _in_project(n, project_id)),
        key=lambda n: (n.timestamp, n.id),
    )
    for node in nodes:
        item = _summary(graph, node)
        item["review_priority"] = review_priority(
            graph, node, objective_tokens=objective_tokens, cited=cited
        )
        counts[item["review_status"]] = counts.get(item["review_status"], 0) + 1
        tier = item["review_priority"]["tier"]
        if tier in priority_counts:
            priority_counts[tier] += 1
        if review and item["review_status"] != review:
            continue
        if priority and tier != priority:
            continue
        if status and item["status"] != status:
            continue
        if source_id and source_id not in item["source_ids"]:
            continue
        if needle and needle not in item["text"].lower():
            continue
        matched.append(item)
    if sort == "priority":
        rank = {tier: index for index, tier in enumerate(PRIORITY_TIERS + ("none",))}
        matched.sort(key=lambda i: (rank[i["review_priority"]["tier"]], -i["review_priority"]["score"],
                                    i["timestamp"], i["claim_id"]))
    return {
        "claims": matched[offset : offset + limit],
        "total": len(matched),
        "offset": offset,
        "limit": limit,
        "review_counts": counts,
        "priority_counts": priority_counts,
    }


def review_queue(
    graph: Any,
    project_id: str,
    *,
    objective: str = "",
    cited: Collection[str] = (),
    limit: int = 50,
) -> Dict[str, Any]:
    """Unreviewed claims by priority, with duplicate candidates grouped under one item."""
    listing = list_claims(
        graph, project_id, review="unreviewed", sort="priority", objective=objective,
        cited=cited, limit=1_000_000,
    )
    items = listing["claims"]
    present = {item["claim_id"] for item in items}
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for item in items:
        target = item.get("possible_duplicate_of")
        if target and target in present and target != item["claim_id"]:
            grouped.setdefault(target, []).append(item)
    nested = {item["claim_id"] for members in grouped.values() for item in members}
    queue = []
    for item in items:
        if item["claim_id"] in nested:
            continue
        queue.append({**item, "duplicates": grouped.get(item["claim_id"], [])})
    return {
        "items": queue[:limit],
        "total": len(queue),
        "claims": len(items),
        "priority_counts": listing["priority_counts"],
    }


def _related(graph: Any, node_id: str, relations: Iterable[str]) -> List[Dict[str, Any]]:
    wanted = set(relations)
    seen: Dict[tuple, Dict[str, Any]] = {}
    for edge in graph.graph.get_edges_from(node_id):
        if edge.relation_type in wanted:
            seen[(edge.target_id, edge.relation_type, "out")] = {
                "node_id": edge.target_id, "relation": edge.relation_type, "direction": "out",
            }
    for edge in graph.graph.get_edges_to(node_id):
        if edge.relation_type in wanted:
            seen[(edge.source_id, edge.relation_type, "in")] = {
                "node_id": edge.source_id, "relation": edge.relation_type, "direction": "in",
            }
    items = []
    for item in seen.values():
        other = graph.graph.get_node(item["node_id"])
        item["text"] = (other.content if other is not None else "")[:300]
        item["status"] = node_status(other) if other is not None else "missing"
        items.append(item)
    return sorted(items, key=lambda i: (i["relation"], i["node_id"]))


def get_claim(graph: Any, project_id: str, claim_id: str, registry: Any = None) -> Dict[str, Any]:
    node = graph.graph.get_node(claim_id)
    if not is_claim(node) or not _in_project(node, project_id):
        raise ClaimError(f"Claim {claim_id!r} not found in project {project_id!r}.")
    detail = _summary(graph, node)
    metadata = node.metadata or {}
    source = None
    if registry is not None and detail["source_ids"]:
        source = registry.get(project_id, detail["source_ids"][0])
    detail.update(
        {
            "source": source,
            "source_content_hash": metadata.get("source_content_hash"),
            "superseded_by": node.superseded_by,
            "contradictions": _related(graph, claim_id, relations_in(RelationCategory.CONTRADICTION) - {"supersedes"}),
            "supersessions": _related(graph, claim_id, {"supersedes"}),
            "review_note": metadata.get("review_note") or "",
            "reviewed_by": metadata.get("reviewed_by"),
            "review_history": list(metadata.get("review_history") or []),
        }
    )
    return detail


def review_claim(
    graph: Any,
    project_id: str,
    claim_id: str,
    decision: str,
    *,
    note: str = "",
    actor: str = "user",
) -> Dict[str, Any]:
    """Record a human review decision on a claim (sources cannot be reviewed)."""
    if decision not in REVIEW_DECISIONS:
        raise ClaimError(f"decision must be one of {list(REVIEW_DECISIONS)}.")
    node = graph.graph.get_node(claim_id)
    if node is not None and node.node_type in SOURCE_NODE_TYPES:
        raise ClaimError(f"{claim_id!r} is a source, not a claim; sources cannot be reviewed.")
    if not is_claim(node) or not _in_project(node, project_id):
        raise ClaimError(f"Claim {claim_id!r} not found in project {project_id!r}.")
    metadata = dict(node.metadata or {})
    now = time.time()
    previous = str(metadata.get("review_status") or "unreviewed")
    history = list(metadata.get("review_history") or [])
    history.append(
        {
            "from": previous,
            "to": decision,
            "note": note[:MAX_REVIEW_NOTE],
            "actor": actor[:100] or "user",
            "at": now,
        }
    )
    metadata.update(
        {
            "review_status": decision,
            "review_note": note[:MAX_REVIEW_NOTE],
            "reviewed_by": actor[:100] or "user",
            "reviewed_at": now,
            "review_history": history[-MAX_HISTORY:],
        }
    )
    if decision != "unreviewed":
        # A human decision resolves a conflict left by merging duplicate claims.
        metadata.pop("review_conflict", None)
    node.metadata = metadata
    return get_claim(graph, project_id, claim_id)


def review_claims_batch(
    graph: Any,
    project_id: str,
    claim_ids: Iterable[str],
    decision: str,
    *,
    note: str = "",
    actor: str = "user",
) -> Dict[str, Any]:
    """Apply one decision to many claims; each keeps its own review history."""
    ids = list(dict.fromkeys(str(c) for c in claim_ids))
    if len(ids) > MAX_BATCH_REVIEW:
        raise ClaimError(f"A batch review is limited to {MAX_BATCH_REVIEW} claims.")
    updated: List[str] = []
    errors: Dict[str, str] = {}
    for claim_id in ids:
        try:
            review_claim(graph, project_id, claim_id, decision, note=note, actor=actor)
            updated.append(claim_id)
        except ClaimError as exc:
            errors[claim_id] = str(exc)
    return {"decision": decision, "updated": updated, "errors": errors}


def claims_for_source(graph: Any, project_id: str, source_id: str, *, review: str = "unreviewed") -> List[str]:
    """Claim ids extracted from one source, optionally filtered by review status."""
    return [
        node.id
        for node in graph.graph.all_nodes()
        if is_claim(node) and _in_project(node, project_id)
        and source_id in claim_sources(graph, node.id)
        and (not review or review_status(node) == review)
    ]
