"""Graph integrity checks and quality metrics for a project's knowledge graph.

Node and edge counts say nothing about whether a graph is useful. This module
reports structural problems (claims without a source, references to missing
nodes, relation types outside the vocabulary) and quality metrics (duplicate
rate, provenance coverage, unresolved duplicate candidates, conflicts, review
backlog). Support is counted by distinct sources, never by number of claims,
so repeated extractions are not mistaken for independent corroboration.
"""

from __future__ import annotations

from typing import Any, Dict, List

from ctxflow.vocabulary import is_known_node_type, is_known_relation
from researchos.claim_identity import duplicate_groups
from researchos.claims import _in_project, is_claim, list_claims, review_status
from researchos.sources import SOURCE_NODE_TYPES, claim_sources, node_status

MAX_EXAMPLES = 5
_LOCATION_KEYS = ("page", "section", "span_start")


def _issue(code: str, severity: str, message: str, ids: List[str]) -> Dict[str, Any]:
    return {"code": code, "severity": severity, "message": message, "count": len(ids),
            "examples": ids[:MAX_EXAMPLES]}


def _ratio(part: int, whole: int) -> float:
    return round(part / whole, 4) if whole else 0.0


def graph_quality(graph: Any, project_id: str, *, objective: str = "") -> Dict[str, Any]:
    """Integrity issues and quality metrics for one project's graph."""
    nodes = [n for n in graph.graph.all_nodes() if _in_project(n, project_id)]
    node_ids = {n.id for n in nodes}
    claims = [n for n in nodes if is_claim(n)]
    sources = [n for n in nodes if n.node_type in SOURCE_NODE_TYPES]

    claim_sources_map = {c.id: claim_sources(graph, c.id) for c in claims}
    orphan_claims = [cid for cid, srcs in claim_sources_map.items() if not srcs]
    sourced = [c for c in claims if claim_sources_map[c.id]]
    located = [c for c in sourced if any((c.metadata or {}).get(k) is not None for k in _LOCATION_KEYS)]
    used_sources = {s for srcs in claim_sources_map.values() for s in srcs}
    sources_without_claims = [s.id for s in sources if s.id not in used_sources]

    missing_refs = [
        n.id for n in nodes
        if n.superseded_by and n.superseded_by not in node_ids and not graph.graph.has_node(n.superseded_by)
    ]
    missing_refs += [
        c.id for c in claims
        if (c.metadata or {}).get("possible_duplicate_of")
        and not graph.graph.has_node((c.metadata or {})["possible_duplicate_of"])
    ]
    unknown_relations: Dict[str, int] = {}
    self_loops: List[str] = []
    contradiction_claims = set()
    for node in nodes:
        for edge in graph.graph.get_edges_from(node.id):
            if not is_known_relation(edge.relation_type):
                unknown_relations[edge.relation_type] = unknown_relations.get(edge.relation_type, 0) + 1
            if edge.source_id == edge.target_id:
                self_loops.append(node.id)
            if edge.relation_type in ("contradicts", "supersedes"):
                contradiction_claims.update({edge.source_id, edge.target_id})
    unknown_types = sorted({n.node_type for n in nodes if not is_known_node_type(n.node_type)})

    groups = duplicate_groups(graph, project_id)
    redundant = sum(len(g["claims"]) - 1 for g in groups)
    possible = [c.id for c in claims if (c.metadata or {}).get("resolution") == "possible_duplicate"
                and review_status(c) == "unreviewed"]
    review_conflicts = [c.id for c in claims if (c.metadata or {}).get("review_conflict")]
    listing = list_claims(graph, project_id, limit=1, objective=objective)
    source_counts = [len(srcs) for srcs in claim_sources_map.values() if srcs]

    issues: List[Dict[str, Any]] = []
    if orphan_claims:
        issues.append(_issue("claim_without_source", "error",
                             "Claims with no source cannot be cited or verified.", orphan_claims))
    if groups:
        issues.append(_issue("duplicate_claims", "warning",
                             "Claims with identical normalized text; run scripts/claim_dedup.py.",
                             [c["claim_id"] for g in groups for c in g["claims"][1:]]))
    if missing_refs:
        issues.append(_issue("missing_reference", "error",
                             "Nodes refer to nodes that no longer exist.", missing_refs))
    if self_loops:
        issues.append(_issue("self_loop", "warning", "Edges from a node to itself.", self_loops))
    if review_conflicts:
        issues.append(_issue("review_conflict", "warning",
                             "Merged duplicates had conflicting review decisions.", review_conflicts))
    if possible:
        issues.append(_issue("unresolved_possible_duplicate", "info",
                             "Possible duplicates awaiting a review decision.", possible))
    if sources_without_claims:
        issues.append(_issue("source_without_claims", "info",
                             "Sources no claim was extracted from.", sources_without_claims))
    if unknown_relations:
        issues.append({"code": "unknown_relation_type", "severity": "info",
                       "message": "Relation types outside the registered vocabulary.",
                       "count": sum(unknown_relations.values()),
                       "examples": sorted(unknown_relations)[:MAX_EXAMPLES]})

    metrics = {
        "nodes": len(nodes),
        "sources": len(sources),
        "claims": len(claims),
        "active_claims": sum(1 for c in claims if node_status(c) == "active"),
        "claims_per_source": _ratio(len(claims), len(sources)),
        "duplicate_groups": len(groups),
        "duplicate_rate": _ratio(redundant, len(claims)),
        "possible_duplicates_unresolved": len(possible),
        "provenance_coverage": _ratio(len(sourced), len(claims)),
        "location_coverage": _ratio(len(located), len(claims)),
        "orphan_claim_rate": _ratio(len(orphan_claims), len(claims)),
        "multi_source_claims": sum(1 for n in source_counts if n > 1),
        "mean_sources_per_claim": round(sum(source_counts) / len(source_counts), 3) if source_counts else 0.0,
        "conflict_claims": len(contradiction_claims & {c.id for c in claims}),
        "review_counts": listing["review_counts"],
        "review_backlog_by_priority": listing["priority_counts"],
        "unknown_node_types": unknown_types,
    }
    return {
        "project_id": project_id,
        "healthy": not any(i["severity"] == "error" for i in issues),
        "similarity": _similarity_description(),
        "metrics": metrics,
        "issues": issues,
    }


def _similarity_description() -> Dict[str, Any]:
    try:
        from researchos.claim_similarity import get_claim_similarity

        return get_claim_similarity().describe()
    except Exception as exc:  # noqa: BLE001 - metrics do not depend on the embedder
        return {"method": "unavailable", "error": str(exc)[:200]}
