"""Claim listing, detail and review routes."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from researchos.api.graph_revision import bump_graph_revision
from researchos.claims import (
    MAX_BATCH_REVIEW,
    ClaimError,
    claims_for_source,
    get_claim,
    list_claims,
    review_claim,
    review_claims_batch,
    review_queue,
)
from researchos.ingest import ingest_document
from researchos.paper_view import PaperViewError, paper_view
from researchos.persistence import sanitize_project_id
from researchos.research_gaps import find_research_gaps
from researchos.source_text import get_source_texts

router = APIRouter(prefix="/api", tags=["claims"])

_app_state: dict = {}


def set_app_state(state: dict) -> None:
    global _app_state
    _app_state = state


def _project(project_id: str) -> str:
    try:
        return sanitize_project_id(project_id)
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc)) from None


def _graph(project_id: str) -> Any:
    workspace = _app_state.get("workspace")
    if workspace is not None:
        return workspace.get_graph(project_id)
    ctxflow = _app_state.get("ctxflow")
    if ctxflow is None:
        raise HTTPException(503, detail="CtxFlow not initialized")
    return ctxflow


def _registry(project_id: str, graph: Any) -> Any:
    workstation = _app_state.get("workstation")
    if workstation is None:
        return None
    workstation.sources.sync(project_id, graph)
    return workstation.sources


class ClaimReviewRequest(BaseModel):
    project_id: str = "default"
    decision: Literal["accepted", "rejected", "unreviewed"]
    note: str = Field(default="", max_length=2000)
    actor: str = Field(default="user", max_length=100)


class ClaimBatchReviewRequest(ClaimReviewRequest):
    claim_ids: List[str] = Field(default_factory=list, max_length=MAX_BATCH_REVIEW)
    # Review every unreviewed claim extracted from this source instead.
    source_id: Optional[str] = Field(default=None, max_length=100)


def _objective(project_id: str) -> str:
    workspace = _app_state.get("workspace")
    if workspace is None:
        return ""
    try:
        return workspace.get_meta(project_id).objective
    except Exception:  # noqa: BLE001 - priority still works without the objective
        return ""


def _cited(project_id: str) -> set:
    workstation = _app_state.get("workstation")
    if workstation is None:
        return set()
    try:
        return workstation.artifacts.cited_claim_ids(project_id)
    except Exception:  # noqa: BLE001 - priority still works without report citations
        return set()


def _persist(project_id: str) -> None:
    bump_graph_revision(project_id)
    workspace = _app_state.get("workspace")
    if workspace is not None:
        workspace.save_graph(project_id)


@router.get("/claims")
def claims(
    project_id: str = "default",
    review_status: Optional[Literal["accepted", "rejected", "unreviewed"]] = None,
    source_id: Optional[str] = None,
    status: Optional[str] = None,
    priority: Optional[Literal["high", "medium", "low"]] = None,
    sort: Literal["timestamp", "priority"] = "timestamp",
    q: str = Query("", max_length=200),
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=500),
) -> Dict[str, Any]:
    pid = _project(project_id)
    return list_claims(
        _graph(pid), pid, review=review_status, source_id=source_id,
        status=status, query=q, offset=offset, limit=limit, priority=priority, sort=sort,
        objective=_objective(pid), cited=_cited(pid),
    )


@router.get("/claims/review-queue")
def claims_review_queue(
    project_id: str = "default", limit: int = Query(50, ge=1, le=500)
) -> Dict[str, Any]:
    """Unreviewed claims by priority, with duplicate candidates grouped."""
    pid = _project(project_id)
    return review_queue(_graph(pid), pid, objective=_objective(pid), cited=_cited(pid), limit=limit)


@router.post("/claims/review-batch")
def claims_review_batch(request: ClaimBatchReviewRequest) -> Dict[str, Any]:
    pid = _project(request.project_id)
    graph = _graph(pid)
    ids = list(request.claim_ids)
    if request.source_id:
        ids += claims_for_source(graph, pid, request.source_id)
    if not ids:
        raise HTTPException(400, detail="Provide claim_ids or a source_id with unreviewed claims.")
    try:
        result = review_claims_batch(graph, pid, ids, request.decision, note=request.note, actor=request.actor)
    except ClaimError as exc:
        raise HTTPException(400, detail=str(exc)) from None
    if result["updated"]:
        _persist(pid)
        log = _app_state.get("activity")
        if log is not None:
            log.record(pid, "claims_batch_reviewed", {
                "decision": request.decision, "count": len(result["updated"]),
                "source_id": request.source_id, "claim_ids": result["updated"][:50],
                "note": request.note[:200]}, actor=request.actor)
    return result


@router.get("/claims/{claim_id}")
def claim_detail(claim_id: str, project_id: str = "default") -> Dict[str, Any]:
    pid = _project(project_id)
    graph = _graph(pid)
    try:
        return get_claim(graph, pid, claim_id, _registry(pid, graph))
    except ClaimError as exc:
        raise HTTPException(404, detail=str(exc)) from None


@router.post("/claims/{claim_id}/review")
def claim_review(claim_id: str, request: ClaimReviewRequest) -> Dict[str, Any]:
    pid = _project(request.project_id)
    graph = _graph(pid)
    try:
        review_claim(graph, pid, claim_id, request.decision, note=request.note, actor=request.actor)
    except ClaimError as exc:
        status = 404 if "not found" in str(exc) else 400
        raise HTTPException(status, detail=str(exc)) from None
    bump_graph_revision(pid)
    workspace = _app_state.get("workspace")
    if workspace is not None:
        workspace.save_graph(pid)
    log = _app_state.get("activity")
    if log is not None:
        log.record(pid, "claim_reviewed", {"claim_id": claim_id, "decision": request.decision, "note": request.note[:200]}, actor=request.actor)
    return get_claim(graph, pid, claim_id, _registry(pid, graph))


def _source_texts() -> Any:
    return _app_state.get("source_texts") or get_source_texts()


def _recover_upload_text(pid: str, node: Any, texts: Any) -> Optional[Dict[str, Any]]:
    """Re-parse an upload ingested before source texts were stored."""
    digest = str((node.metadata or {}).get("content_hash") or "")
    workstation = _app_state.get("workstation")
    if not digest or workstation is None:
        return None
    try:
        directory = workstation.store.kind_dir(pid, "uploads", digest)
        original = next(iter(sorted(directory.glob("original*"))), None)
        if original is None:
            return None
        result = ingest_document(original.read_bytes(), str((node.metadata or {}).get("filename") or original.name))
    except Exception:  # noqa: BLE001 - fall back to the stored excerpt
        return None
    return texts.save(pid, node.id, kind="full_text",
                      sections=[(s.title, s.text, s.page) for s in result.sections])


@router.get("/papers/{source_id}/view")
def paper_reader_view(source_id: str, project_id: str = "default") -> Dict[str, Any]:
    """A source's text with its claims highlighted, stated-gap cues and gaps."""
    pid = _project(project_id)
    graph = _graph(pid)
    texts = _source_texts()
    node = graph.graph.get_node(source_id)
    record = texts.load(pid, source_id)
    if record is None and node is not None:
        record = _recover_upload_text(pid, node, texts)
    try:
        return paper_view(graph, pid, source_id, texts=texts, text_record=record,
                          objective=_objective(pid), cited=_cited(pid))
    except PaperViewError as exc:
        raise HTTPException(404, detail=str(exc)) from None


@router.get("/gaps")
def research_gaps(
    project_id: str = "default",
    source_id: Optional[str] = None,
    limit: int = Query(100, ge=1, le=500),
) -> Dict[str, Any]:
    """Ranked research gaps: conflicts, stated limitations, uncovered objective terms, ..."""
    pid = _project(project_id)
    return find_research_gaps(_graph(pid), pid, objective=_objective(pid), texts=_source_texts(),
                              source_id=source_id, limit=limit)
