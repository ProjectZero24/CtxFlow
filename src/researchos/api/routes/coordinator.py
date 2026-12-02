"""Coordinator: preview the next step and run bounded automatic sessions."""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Query

from researchos.api.schemas import CoordinatorRespondRequest, CoordinatorStartRequest, SessionInputRequest
from researchos.collaboration import CollaborationError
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
    budgets = request.model_dump(exclude={"selector", "autonomous"})
    try:
        return _manager().start(pid, budgets=budgets, selector=request.selector,
                                autonomous=request.autonomous)
    except CoordinatorBusy as exc:
        raise HTTPException(409, detail=str(exc)) from None
    except CoordinatorLimit as exc:
        raise HTTPException(429, detail=str(exc)) from None
    except CoordinatorError as exc:
        raise HTTPException(400, detail=str(exc)) from None


@router.post("/projects/{project_id}/coordinator/sessions/{session_id}/respond")
def coordinator_respond(project_id: str, session_id: str, request: CoordinatorRespondRequest) -> Dict[str, Any]:
    """The researcher's answer to a paused session's proposal; resumes the session."""
    pid = _existing(project_id)
    payload = request.model_dump(exclude_none=True)
    try:
        return _manager().respond(pid, session_id, payload)
    except SessionNotFound as exc:
        raise HTTPException(404, detail=str(exc)) from None
    except CoordinatorBusy as exc:
        raise HTTPException(409, detail=str(exc)) from None
    except CoordinatorLimit as exc:
        raise HTTPException(429, detail=str(exc)) from None
    except (CoordinatorError, CollaborationError) as exc:
        raise HTTPException(400, detail=str(exc)) from None


@router.post("/projects/{project_id}/coordinator/sessions/{session_id}/input")
def coordinator_input(project_id: str, session_id: str, request: SessionInputRequest) -> Dict[str, Any]:
    """Steer a live session: save guidance, a hypothesis or a note; the next step sees it."""
    pid = _existing(project_id)
    collaboration = _app_state.get("collaboration")
    if collaboration is None:
        raise HTTPException(503, detail="Researcher collaboration is not initialized")
    manager = _manager()
    try:
        manager.get(pid, session_id)
        if request.type == "guidance":
            saved = collaboration.add_guidance(pid, kind=request.kind or "instruction", text=request.text,
                                               session_id=session_id)
            entry = {"type": "guidance", "guidance_id": saved["guidance_id"], "kind": saved["kind"],
                     "text": saved["text"]}
        elif request.type == "hypothesis":
            saved = collaboration.create_hypothesis(pid, statement=request.text)
            entry = {"type": "hypothesis", "hypothesis_id": saved["hypothesis_id"], "text": saved["statement"]}
        else:
            from researchos.api.routes.notes import create_researcher_note
            from researchos.collaboration import NOTE_KINDS

            kind = request.kind or "note"
            if kind not in NOTE_KINDS:
                raise HTTPException(400, detail=f"Note kind must be one of {list(NOTE_KINDS)}.")
            node = create_researcher_note(pid, request.text, title=request.title or "", kind=kind)
            saved = {"node_id": node.id}
            entry = {"type": "note", "node_id": node.id, "kind": kind, "text": request.text[:300]}
    except SessionNotFound as exc:
        raise HTTPException(404, detail=str(exc)) from None
    except CollaborationError as exc:
        raise HTTPException(400, detail=str(exc)) from None
    try:
        session = manager.add_input(pid, session_id, entry)
        live = True
    except CoordinatorError:
        session, live = manager.get(pid, session_id), False
    return {"saved": saved, "session": session, "applied_to_live_session": live}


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
