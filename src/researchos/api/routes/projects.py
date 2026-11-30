"""Project listing, creation, objectives, milestones, decisions, sharing and export."""

from __future__ import annotations

import logging
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import APIRouter, BackgroundTasks, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from researchos.api.schemas import (
    CrossSearchRequest,
    DecisionRequest,
    MilestoneRequest,
    MilestoneUpdateRequest,
    ProjectCreateRequest,
    ProjectListResponse,
    ProjectResponse,
    ProjectUpdateRequest,
    SharingRequest,
)
from researchos.persistence import ProjectMeta, ResearchWorkspace, sanitize_project_id
from researchos.workspace_export import (
    MAX_IMPORT_BYTES,
    ExportError,
    export_project,
    import_project,
)
from researchos.workspace_views import (
    apply_sharing,
    cross_search,
    project_lineage,
    project_overview,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["projects"])

_app_state: dict = {}


def set_app_state(state: dict) -> None:
    global _app_state
    _app_state = state


def _workspace() -> ResearchWorkspace:
    workspace = _app_state.get("workspace")
    if workspace is None:
        raise HTTPException(503, detail="Workspace not initialized")
    return workspace


def _pid(project_id: str) -> str:
    try:
        return sanitize_project_id(project_id)
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc)) from None


def _existing(project_id: str) -> str:
    pid = _pid(project_id)
    if not _workspace().has_project(pid):
        raise HTTPException(404, detail=f"Project {pid!r} not found.")
    return pid


def _log(project_id: str, kind: str, data: Dict[str, Any], actor: str = "user") -> None:
    activity = _app_state.get("activity")
    if activity is None:
        return
    try:
        activity.record(project_id, kind, data, actor=actor)
    except Exception:  # noqa: BLE001 - activity is best-effort
        logger.warning("Could not record %s activity", kind)


def _response(meta: ProjectMeta) -> ProjectResponse:
    graph = _workspace().get_graph(meta.project_id)
    return ProjectResponse(
        project_id=meta.project_id,
        name=meta.name,
        description=meta.description,
        created_at=meta.created_at,
        updated_at=meta.updated_at,
        nodes=graph.graph.node_count,
        edges=graph.graph.edge_count,
        objective=meta.objective,
        milestones=list(meta.milestones),
        shared_with=list(meta.shared_with),
        report_policy=meta.report_policy,
    )


@router.get("/projects", response_model=ProjectListResponse)
async def list_projects() -> ProjectListResponse:
    return ProjectListResponse(projects=[_response(meta) for meta in _workspace().list_projects()])


@router.post("/projects", response_model=ProjectResponse)
async def create_project(request: ProjectCreateRequest) -> ProjectResponse:
    project_id = _pid(request.project_id)
    workspace = _workspace()
    created = not workspace.has_project(project_id)
    meta = workspace.create_project(
        project_id, name=request.name, description=request.description
    )
    if created:
        _log(project_id, "project_created", {"name": meta.name})
    return _response(meta)


@router.get("/projects/{project_id}", response_model=ProjectResponse)
def get_project(project_id: str) -> ProjectResponse:
    return _response(_workspace().get_meta(_existing(project_id)))


@router.patch("/projects/{project_id}", response_model=ProjectResponse)
def update_project(project_id: str, request: ProjectUpdateRequest) -> ProjectResponse:
    pid = _existing(project_id)
    changes = request.model_dump(exclude_none=True)
    if "name" in changes and not changes["name"].strip():
        raise HTTPException(400, detail="name cannot be empty.")
    workspace = _workspace()
    before = workspace.get_meta(pid).to_dict()
    meta = workspace.update_meta(pid, **changes)
    diff = {k: {"from": before.get(k), "to": v} for k, v in changes.items() if before.get(k) != v}
    if diff:
        _log(pid, "project_updated", diff)
    return _response(meta)


@router.post("/projects/{project_id}/milestones", response_model=ProjectResponse)
def add_milestone(project_id: str, request: MilestoneRequest) -> ProjectResponse:
    pid = _existing(project_id)
    workspace = _workspace()
    now = time.time()
    milestone = {
        "id": uuid.uuid4().hex[:12],
        "title": request.title.strip(),
        "due": request.due,
        "status": request.status,
        "created_at": now,
        "updated_at": now,
    }
    milestones = list(workspace.get_meta(pid).milestones) + [milestone]
    meta = workspace.update_meta(pid, milestones=milestones)
    _log(pid, "milestone_added", {"milestone_id": milestone["id"], "title": milestone["title"], "due": request.due})
    return _response(meta)


@router.patch("/projects/{project_id}/milestones/{milestone_id}", response_model=ProjectResponse)
def update_milestone(project_id: str, milestone_id: str, request: MilestoneUpdateRequest) -> ProjectResponse:
    pid = _existing(project_id)
    workspace = _workspace()
    milestones = [dict(m) for m in workspace.get_meta(pid).milestones]
    target = next((m for m in milestones if m.get("id") == milestone_id), None)
    if target is None:
        raise HTTPException(404, detail=f"Milestone {milestone_id!r} not found.")
    changes = request.model_dump(exclude_none=True)
    target.update(changes)
    target["updated_at"] = time.time()
    meta = workspace.update_meta(pid, milestones=milestones)
    _log(pid, "milestone_updated", {"milestone_id": milestone_id, **changes})
    return _response(meta)


@router.post("/projects/{project_id}/decisions")
def record_decision(project_id: str, request: DecisionRequest) -> Dict[str, Any]:
    pid = _existing(project_id)
    activity = _app_state.get("activity")
    if activity is None:
        raise HTTPException(503, detail="Activity log is not initialized.")
    return activity.record(pid, "decision", request.model_dump(), actor="user")


@router.get("/projects/{project_id}/activity")
def project_activity(
    project_id: str,
    kind: Optional[str] = Query(None, max_length=64),
    limit: int = Query(100, ge=1, le=1000),
    before: Optional[float] = None,
) -> Dict[str, Any]:
    pid = _existing(project_id)
    activity = _app_state.get("activity")
    entries = activity.list(pid, kind=kind, limit=limit, before=before) if activity else []
    return {"project_id": pid, "entries": entries}


@router.get("/projects/{project_id}/overview")
def overview(project_id: str) -> Dict[str, Any]:
    pid = _existing(project_id)
    return project_overview(_workspace(), _app_state.get("workstation"), _app_state.get("activity"), pid)


@router.get("/projects/{project_id}/lineage")
def lineage(project_id: str) -> Dict[str, Any]:
    pid = _existing(project_id)
    return project_lineage(_app_state.get("workstation"), _workspace().get_graph(pid), pid)


@router.put("/projects/{project_id}/sharing", response_model=ProjectResponse)
def update_sharing(project_id: str, request: SharingRequest) -> ProjectResponse:
    pid = _existing(project_id)
    targets = [_pid(p) for p in request.shared_with]
    workspace = _workspace()
    unknown = apply_sharing(workspace, pid, targets)
    if unknown:
        raise HTTPException(404, detail=f"Unknown project(s): {', '.join(unknown)}")
    meta = workspace.get_meta(pid)
    _log(pid, "sharing_updated", {"shared_with": list(meta.shared_with)})
    return _response(meta)


@router.post("/projects/{project_id}/cross-search")
def project_cross_search(project_id: str, request: CrossSearchRequest) -> Dict[str, Any]:
    pid = _existing(project_id)
    result = cross_search(_workspace(), pid, request.query, limit=request.limit)
    _log(pid, "cross_search", {
        "query": request.query[:200],
        "projects_searched": result["projects_searched"],
        "results": len(result["results"]),
    })
    return result


@router.get("/projects/{project_id}/export")
def export(project_id: str, background: BackgroundTasks) -> FileResponse:
    pid = _existing(project_id)
    workspace = _workspace()
    workstation = _app_state.get("workstation")
    root = workstation.store.project_dir(pid) if workstation is not None else None
    handle = tempfile.NamedTemporaryFile(prefix="researchos-export-", suffix=".zip", delete=False)
    handle.close()
    output = Path(handle.name)
    try:
        manifest = export_project(workspace, pid, output, project_root=root)
    except ExportError as exc:
        output.unlink(missing_ok=True)
        raise HTTPException(404, detail=str(exc)) from None
    except Exception:
        output.unlink(missing_ok=True)
        raise
    background.add_task(output.unlink, missing_ok=True)
    _log(pid, "project_exported", {"files": len(manifest["files"])})
    return FileResponse(output, media_type="application/zip", filename=f"{pid}-export.zip")


@router.post("/projects/import")
async def import_archive(file: UploadFile = File(...)) -> Dict[str, Any]:
    workspace = _workspace()
    workstation = _app_state.get("workstation")
    if workstation is not None and Path(workstation.store.root).resolve() != Path(workspace.data_dir).resolve():
        raise HTTPException(409, detail="Import requires the workstation to share the workspace data directory.")
    payload = await file.read(MAX_IMPORT_BYTES + 1)
    if len(payload) > MAX_IMPORT_BYTES:
        raise HTTPException(413, detail="Archive is too large.")
    handle = tempfile.NamedTemporaryFile(prefix="researchos-import-", suffix=".zip", delete=False)
    try:
        handle.write(payload)
        handle.close()
        result = await run_in_threadpool(import_project, workspace, Path(handle.name))
    except ExportError as exc:
        status = 409 if "already exists" in str(exc) else 400
        raise HTTPException(status, detail=str(exc)) from None
    finally:
        handle.close()
        Path(handle.name).unlink(missing_ok=True)
    _log(result["project_id"], "project_imported", {"files": result["files"], "runs": result["runs"]})
    return result
