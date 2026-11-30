"""Coordinator: preview the next step and run bounded automatic sessions."""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Query

from researchos.api.schemas import CoordinatorStartRequest
from researchos.coordinator import (
    CoordinatorBusy,
    CoordinatorError,
    CoordinatorLimit,
    CoordinatorManager,
    SessionNotFound,
)
from researchos.persistence import sanitize_project_id

router = APIRouter(prefix="/api", tags=["coordinator"])

_app_state: dict = {}


def set_app_state(state: dict) -> None:
    global _app_state
    _app_state = state


def _manager() -> CoordinatorManager:
    manager = _app_state.get("coordinator")
    if manager is None:
        raise HTTPException(503, detail="Coordinator not initialized")
    return manager


def _existing(project_id: str) -> str:
    workspace = _app_state.get("workspace")
    if workspace is None:
        raise HTTPException(503, detail="Workspace not initialized")
    try:
        pid = sanitize_project_id(project_id)
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc)) from None
    if not workspace.has_project(pid):
        raise HTTPException(404, detail=f"Project {pid!r} not found.")
    return pid


@router.get("/projects/{project_id}/coordinator/next")
def coordinator_next(
    project_id: str, selector: Optional[str] = Query(None, pattern="^(laya|rules)$")
) -> Dict[str, Any]:
    return _manager().preview(_existing(project_id), selector)


@router.post("/projects/{project_id}/coordinator/sessions", status_code=202)
def coordinator_start(project_id: str, request: CoordinatorStartRequest) -> Dict[str, Any]:
    pid = _existing(project_id)
    budgets = request.model_dump(exclude={"selector"})
    try:
        return _manager().start(pid, budgets=budgets, selector=request.selector)
    except CoordinatorBusy as exc:
        raise HTTPException(409, detail=str(exc)) from None
    except CoordinatorLimit as exc:
        raise HTTPException(429, detail=str(exc)) from None
    except CoordinatorError as exc:
        raise HTTPException(400, detail=str(exc)) from None


@router.get("/projects/{project_id}/coordinator/sessions")
def coordinator_sessions(project_id: str, limit: int = Query(20, ge=1, le=100)) -> Dict[str, Any]:
    pid = _existing(project_id)
    return {"project_id": pid, "sessions": _manager().list(pid, limit)}


@router.get("/projects/{project_id}/coordinator/sessions/{session_id}")
def coordinator_session(project_id: str, session_id: str) -> Dict[str, Any]:
    pid = _existing(project_id)
    try:
        return _manager().get(pid, session_id)
    except SessionNotFound as exc:
        raise HTTPException(404, detail=str(exc)) from None


@router.post("/projects/{project_id}/coordinator/sessions/{session_id}/stop")
def coordinator_stop(project_id: str, session_id: str) -> Dict[str, Any]:
    pid = _existing(project_id)
    try:
        return _manager().stop(pid, session_id)
    except SessionNotFound as exc:
        raise HTTPException(404, detail=str(exc)) from None
