"""Researcher collaboration routes: hypotheses, guidance and checkpoint policy."""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Query

from researchos.api.schemas import (
    CheckpointPolicyRequest,
    GuidanceInput,
    GuidanceUpdateRequest,
    HypothesisCreateRequest,
    HypothesisUpdateRequest,
)
from researchos.collaboration import (
    CHECKPOINT_MODES,
    DEFAULT_CHECKPOINTS,
    CollaborationError,
    NotFound,
    ResearcherCollaboration,
)
from researchos.persistence import sanitize_project_id

router = APIRouter(prefix="/api", tags=["collaboration"])

_app_state: dict = {}


def set_app_state(state: dict) -> None:
    global _app_state
    _app_state = state


def _collaboration() -> ResearcherCollaboration:
    collaboration = _app_state.get("collaboration")
    if collaboration is None:
        raise HTTPException(503, detail="Researcher collaboration is not initialized")
    return collaboration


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


def _call(fn: Any, *args: Any, **kwargs: Any) -> Any:
    try:
        return fn(*args, **kwargs)
    except NotFound as exc:
        raise HTTPException(404, detail=str(exc)) from None
    except CollaborationError as exc:
        raise HTTPException(400, detail=str(exc)) from None


# -- hypotheses ---------------------------------------------------------------

@router.get("/projects/{project_id}/hypotheses")
def list_hypotheses(project_id: str, status: Optional[str] = Query(None, max_length=32)) -> Dict[str, Any]:
    pid = _existing(project_id)
    return {"project_id": pid, "hypotheses": _collaboration().list_hypotheses(pid, status=status)}


@router.post("/projects/{project_id}/hypotheses", status_code=201)
def create_hypothesis(project_id: str, request: HypothesisCreateRequest) -> Dict[str, Any]:
    pid = _existing(project_id)
    return _call(_collaboration().create_hypothesis, pid, statement=request.statement,
                 rationale=request.rationale, priority=request.priority, variables=request.variables)


@router.get("/projects/{project_id}/hypotheses/{hypothesis_id}")
def get_hypothesis(project_id: str, hypothesis_id: str) -> Dict[str, Any]:
    return _call(_collaboration().get_hypothesis, _existing(project_id), hypothesis_id)


@router.patch("/projects/{project_id}/hypotheses/{hypothesis_id}")
def update_hypothesis(project_id: str, hypothesis_id: str, request: HypothesisUpdateRequest) -> Dict[str, Any]:
    pid = _existing(project_id)
    return _call(_collaboration().update_hypothesis, pid, hypothesis_id,
                 request.model_dump(exclude_none=True), actor="researcher")


@router.delete("/projects/{project_id}/hypotheses/{hypothesis_id}", status_code=204)
def delete_hypothesis(project_id: str, hypothesis_id: str) -> None:
    _call(_collaboration().delete_hypothesis, _existing(project_id), hypothesis_id)


# -- guidance -----------------------------------------------------------------

@router.get("/projects/{project_id}/guidance")
def list_guidance(project_id: str) -> Dict[str, Any]:
    pid = _existing(project_id)
    return {"project_id": pid, "guidance": _collaboration().list_guidance(pid)}


@router.post("/projects/{project_id}/guidance", status_code=201)
def add_guidance(project_id: str, request: GuidanceInput) -> Dict[str, Any]:
    pid = _existing(project_id)
    return _call(_collaboration().add_guidance, pid, kind=request.kind, text=request.text)


@router.patch("/projects/{project_id}/guidance/{guidance_id}")
def update_guidance(project_id: str, guidance_id: str, request: GuidanceUpdateRequest) -> Dict[str, Any]:
    pid = _existing(project_id)
    return _call(_collaboration().update_guidance, pid, guidance_id, active=request.active, text=request.text)


@router.delete("/projects/{project_id}/guidance/{guidance_id}", status_code=204)
def delete_guidance(project_id: str, guidance_id: str) -> None:
    _call(_collaboration().delete_guidance, _existing(project_id), guidance_id)


# -- checkpoint policy --------------------------------------------------------

@router.get("/projects/{project_id}/checkpoints")
def get_checkpoints(project_id: str) -> Dict[str, Any]:
    pid = _existing(project_id)
    return {"project_id": pid, "policy": _collaboration().checkpoint_policy(pid),
            "defaults": dict(DEFAULT_CHECKPOINTS), "modes": list(CHECKPOINT_MODES)}


@router.put("/projects/{project_id}/checkpoints")
def set_checkpoints(project_id: str, request: CheckpointPolicyRequest) -> Dict[str, Any]:
    pid = _existing(project_id)
    policy = _call(_collaboration().set_checkpoint_policy, pid, request.policy)
    return {"project_id": pid, "policy": policy, "defaults": dict(DEFAULT_CHECKPOINTS),
            "modes": list(CHECKPOINT_MODES)}
