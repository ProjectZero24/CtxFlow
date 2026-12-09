"""Project overview, lineage and permission-checked cross-project search.

These are read models over existing stores: they never mutate state. Sharing is
default-deny: project ``P`` is readable from ``R`` only if ``R`` is listed in
``P.shared_with``.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from researchos.claims import is_claim, review_status
from researchos.sources import claim_sources, node_status

logger = logging.getLogger(__name__)

MAX_LINEAGE_CLAIMS = 500


def _safe(fn: Any, default: Any) -> Any:
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 - one broken store must not hide the rest
        logger.warning("Overview section failed: %s", exc)
        return default


def project_overview(
    workspace: Any, workstation: Any, activity: Any, project_id: str
) -> Dict[str, Any]:
    meta = workspace.get_meta(project_id)
    graph = workspace.get_graph(project_id)
    review_counts = {"accepted": 0, "rejected": 0, "unreviewed": 0}
    status_counts: Dict[str, int] = {}
    claims = 0
    for node in graph.graph.all_nodes():
        if not is_claim(node):
            continue
        claims += 1
        review = review_status(node)
        review_counts[review] = review_counts.get(review, 0) + 1
        status = node_status(node)
        status_counts[status] = status_counts.get(status, 0) + 1

    sources: List[Dict[str, Any]] = []
    datasets: List[Any] = []
    analyses: List[Any] = []
    charts: List[Any] = []
    artifacts: List[Dict[str, Any]] = []
    stale: List[Dict[str, Any]] = []
    if workstation is not None:
        sources = _safe(lambda: workstation.sources.sync(project_id, graph), [])
        datasets = _safe(lambda: workstation.datasets.list(project_id), [])
        analyses = _safe(lambda: workstation.analyses.list(project_id), [])
        charts = _safe(lambda: workstation.charts.list(project_id), [])
        artifacts = _safe(lambda: workstation.artifacts.list(project_id), [])
        for item in artifacts:
            check = _safe(
                lambda: workstation.artifacts.staleness(project_id, item["artifact_id"], graph), None
            )
            if check and check.get("stale"):
                stale.append({"artifact_id": item["artifact_id"], "title": item.get("title"),
                              "reasons": check.get("reasons", [])[:5]})

    runs = _safe(lambda: workspace.list_runs(project_id=project_id, limit=200), [])
    recent_runs = [
        {
            "run_id": r.get("run_id"),
            "query": str(r.get("query") or "")[:200],
            "status": r.get("status"),
            "model_status": r.get("model_status"),
            "started_at": r.get("started_at"),
        }
        for r in runs[:5]
    ]
    degraded_runs = sum(1 for r in runs if r.get("status") in ("degraded", "failed"))
    recent_activity = _safe(lambda: activity.list(project_id, limit=10), []) if activity else []

    milestones = list(meta.milestones)
    open_milestones = [m for m in milestones if m.get("status", "open") == "open"]
    dated = sorted((m for m in open_milestones if m.get("due")), key=lambda m: str(m["due"]))

    notices: List[Dict[str, str]] = []
    if review_counts["unreviewed"]:
        notices.append({"level": "info", "message": f"{review_counts['unreviewed']} claim(s) await review."})
    if review_counts["rejected"]:
        notices.append({"level": "info", "message": f"{review_counts['rejected']} rejected claim(s) are excluded from evidence."})
    if stale:
        notices.append({"level": "warning", "message": f"{len(stale)} artifact(s) are stale."})
    if degraded_runs:
        notices.append({"level": "warning", "message": f"{degraded_runs} recent run(s) were degraded or failed."})
    if not meta.objective:
        notices.append({"level": "info", "message": "No research objective set."})

    return {
        "project": meta.to_dict(),
        "counts": {
            "nodes": graph.graph.node_count,
            "edges": graph.graph.edge_count,
            "sources": len(sources),
            "claims": claims,
            "datasets": len(datasets),
            "analyses": len(analyses),
            "charts": len(charts),
            "artifacts": len(artifacts),
            "runs": len(runs),
        },
        "claims_by_review": review_counts,
        "claims_by_status": status_counts,
        "milestones": {
            "open": len(open_milestones),
            "done": sum(1 for m in milestones if m.get("status") == "done"),
            "next": dated[0] if dated else None,
        },
        "stale_artifacts": stale,
        "recent_runs": recent_runs,
        "recent_activity": recent_activity,
        "notices": notices,
    }


def project_lineage(workstation: Any, graph: Any, project_id: str) -> Dict[str, Any]:
    """Sources -> claims -> analyses/charts -> artifacts as a small DAG."""
    nodes: Dict[str, Dict[str, Any]] = {}
    edges: List[Dict[str, str]] = []
    seen_edges = set()

    def add(kind: str, ident: str, label: str, **extra: Any) -> str:
        key = f"{kind}:{ident}"
        if key not in nodes:
            nodes[key] = {"id": key, "kind": kind, "ref": ident, "label": label[:200], **extra}
        return key

    def link(source: str, target: str, relation: str) -> None:
        if (source, target, relation) not in seen_edges:
            seen_edges.add((source, target, relation))
            edges.append({"source": source, "target": target, "relation": relation})

    if workstation is not None:
        for record in _safe(lambda: workstation.sources.sync(project_id, graph), []):
            add("source", record["source_id"], str(record.get("title") or record["source_id"]),
                claim_count=record.get("claim_count", 0))

    truncated = False
    claim_total = 0
    for node in graph.graph.all_nodes():
        if not is_claim(node):
            continue
        claim_total += 1
        if claim_total > MAX_LINEAGE_CLAIMS:
            truncated = True
            continue
        key = add("claim", node.id, node.content, review_status=review_status(node),
                  status=node_status(node))
        for source_id in claim_sources(graph, node.id):
            link(key, add("source", source_id, source_id), "extracted_from")

    if workstation is not None:
        for record in _safe(lambda: workstation.datasets.list(project_id), []):
            add("dataset", record["dataset_id"], str(record.get("name") or record["dataset_id"]))
        for record in _safe(lambda: workstation.analyses.list(project_id), []):
            key = add("analysis", record["analysis_id"], str(record.get("operation") or record["analysis_id"]))
            dataset_id = (record.get("dataset") or {}).get("dataset_id")
            if dataset_id:
                link(key, add("dataset", dataset_id, dataset_id), "uses")
        for record in _safe(lambda: workstation.charts.list(project_id), []):
            spec = record.get("spec") or {}
            key = add("chart", record["chart_id"], str(spec.get("title") or spec.get("chart_type") or record["chart_id"]))
            if record.get("analysis_id"):
                link(key, add("analysis", record["analysis_id"], record["analysis_id"]), "uses")
            elif (record.get("dataset") or {}).get("dataset_id"):
                dataset_id = record["dataset"]["dataset_id"]
                link(key, add("dataset", dataset_id, dataset_id), "uses")
        for summary in _safe(lambda: workstation.artifacts.list(project_id), []):
            artifact_id = summary["artifact_id"]
            key = add("artifact", artifact_id, str(summary.get("title") or artifact_id),
                      status=summary.get("status"))
            record = _safe(lambda: workstation.artifacts.get(project_id, artifact_id), {})
            builds = [b for b in record.get("builds", []) if b.get("status") in ("ok", "partial")]
            deps = builds[-1].get("dependencies", {}) if builds else {}
            for source_id in deps.get("sources", {}):
                link(key, add("source", source_id, source_id), "cites")
            for claim_id in deps.get("claims", {}):
                link(key, add("claim", claim_id, claim_id), "cites")
            for analysis_id in deps.get("analyses", {}):
                link(key, add("analysis", analysis_id, analysis_id), "uses")
            for chart_id in deps.get("charts", {}):
                link(key, add("chart", chart_id, chart_id), "uses")

    return {
        "project_id": project_id,
        "nodes": list(nodes.values()),
        "edges": edges,
        "truncated": truncated,
        "claim_total": claim_total,
    }


def readable_projects(workspace: Any, requester: str) -> List[str]:
    """The requester plus every project that explicitly shares with it."""
    allowed = [requester]
    for meta in workspace.list_projects():
        if meta.project_id != requester and requester in meta.shared_with:
            allowed.append(meta.project_id)
    return allowed


def cross_search(
    workspace: Any, requester: str, query: str, *, limit: int = 10
) -> Dict[str, Any]:
    projects = readable_projects(workspace, requester)
    results: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []
    for project_id in projects:
        try:
            graph = workspace.get_graph(project_id)
            meta = workspace.get_meta(project_id)
            hits = graph.query(query, k=limit)
        except Exception as exc:  # noqa: BLE001 - report per-project failures
            errors.append({"project_id": project_id, "error": str(exc)[:200]})
            continue
        for hit in hits:
            node = hit.node
            if is_claim(node) and review_status(node) == "rejected":
                continue
            node_project = str((node.metadata or {}).get("project_id") or project_id)
            if node_project != project_id:
                continue
            results.append({
                "project_id": project_id,
                "project_name": meta.name,
                "shared": project_id != requester,
                "node_id": node.id,
                "node_type": node.node_type,
                "text": str(node.content)[:500],
                "score": float(hit.score),
                "review_status": review_status(node) if is_claim(node) else None,
            })
    results.sort(key=lambda item: item["score"], reverse=True)
    return {
        "query": query,
        "requester": requester,
        "projects_searched": projects,
        "results": results[:limit],
        "errors": errors,
    }


def apply_sharing(workspace: Any, project_id: str, shared_with: List[str]) -> Optional[List[str]]:
    """Validate and store the share list; returns unknown ids on failure."""
    cleaned = sorted({p for p in shared_with if p and p != project_id})
    unknown = [p for p in cleaned if not workspace.has_project(p)]
    if unknown:
        return unknown
    workspace.update_meta(project_id, shared_with=cleaned)
    return None
