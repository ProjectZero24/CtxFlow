"""Claim listing, detail and review routes."""

from __future__ import annotations

from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from researchos.api.graph_revision import bump_graph_revision
from researchos.claims import ClaimError, get_claim, list_claims, review_claim
from researchos.persistence import sanitize_project_id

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


@router.get("/claims")
def claims(
    project_id: str = "default",
    review_status: Optional[Literal["accepted", "rejected", "unreviewed"]] = None,
    source_id: Optional[str] = None,
    status: Optional[str] = None,
    q: str = Query("", max_length=200),
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=500),
) -> Dict[str, Any]:
    pid = _project(project_id)
    return list_claims(
        _graph(pid), pid, review=review_status, source_id=source_id,
        status=status, query=q, offset=offset, limit=limit,
    )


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
