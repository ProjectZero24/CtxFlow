"""Runs API — list and retrieve saved research run records."""

from __future__ import annotations

import re
from typing import Optional

from fastapi import APIRouter, HTTPException, Query

from researchos.api.schemas import RunListResponse, RunResponse
from researchos.persistence import sanitize_project_id

router = APIRouter(prefix="/api", tags=["runs"])

_app_state: dict = {}
_SAFE_RUN_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def set_app_state(state: dict) -> None:
    global _app_state
    _app_state = state


def _project(project_id: str) -> str:
    try:
        return sanitize_project_id(project_id)
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc)) from exc


def _workspace():
    ws = _app_state.get("workspace")
    if ws is None:
        raise HTTPException(503, detail="Workspace not initialized")
    return ws


@router.get("/runs", response_model=RunListResponse)
async def list_runs(
    project_id: str = "default",
    session_id: Optional[str] = None,
    limit: int = Query(50, ge=1, le=500),
) -> RunListResponse:
    """List saved research runs of one project, optionally filtered by session."""
    ws = _workspace()
    project_id = _project(project_id)
    records = ws.list_runs(
        project_id=project_id,
        limit=limit,
        session_id=session_id,
    )
    runs = []
    for rec in records:
        try:
            valid_keys = set(RunResponse.model_fields.keys())
            runs.append(RunResponse(**{k: v for k, v in rec.items() if k in valid_keys}))
        except Exception:
            # Corrupt or partial record — include basic info only
            runs.append(
                RunResponse(
                    run_id=str(rec.get("run_id") or "unknown"),
                    project_id=str(rec.get("project_id") or "default"),
                    query=str(rec.get("query") or ""),
                    status=str(rec.get("status") or "unknown"),
                )
            )
    return RunListResponse(runs=runs)


@router.get("/runs/{run_id}", response_model=RunResponse)
async def get_run(run_id: str, project_id: str = "default") -> RunResponse:
    """Retrieve one run record; runs of other projects are reported as not found."""
    ws = _workspace()
    project_id = _project(project_id)
    rec = ws.load_run(run_id) if _SAFE_RUN_ID.match(run_id) else None
    if rec is None or str(rec.get("project_id") or "default") != project_id:
        raise HTTPException(404, detail=f"Run {run_id!r} not found")
    try:
        valid_keys = set(RunResponse.model_fields.keys())
        return RunResponse(**{k: v for k, v in rec.items() if k in valid_keys})
    except Exception as exc:
        raise HTTPException(500, detail=f"Could not deserialize run record: {exc}") from exc
