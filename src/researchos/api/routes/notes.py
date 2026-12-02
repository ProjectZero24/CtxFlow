"""Notes Routes — lightweight researcher notes inside a project workspace."""

from __future__ import annotations

import logging
from typing import Any, List, Optional

from fastapi import APIRouter, HTTPException

from researchos.api.graph_revision import bump_graph_revision
from researchos.api.schemas import (
    NoteCreateRequest,
    NoteListResponse,
    NoteResponse,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["notes"])


_app_state: dict = {}


def set_app_state(state: dict) -> None:
    """Inject application state."""
    global _app_state
    _app_state = state


def _to_response(node: Any) -> NoteResponse:
    metadata = node.metadata or {}
    return NoteResponse(
        node_id=node.id,
        content=node.content,
        title=str(metadata.get("title", "")),
        project_id=str(metadata.get("project_id", "default")),
        tags=sorted(node.tags),
        timestamp=node.timestamp,
        kind=str(metadata.get("note_kind") or "note"),
    )


def _resolve_ctxflow(project_id: str) -> Any:
    workspace = _app_state.get("workspace")
    if workspace is not None:
        return workspace.get_graph(project_id)
    ctxflow = _app_state.get("ctxflow")
    if ctxflow is None:
        raise HTTPException(503, detail="CtxFlow not initialized")
    return ctxflow


def create_researcher_note(project_id: str, content: str, *, title: str = "",
                           tags: Optional[List[str]] = None, kind: str = "note") -> Any:
    """Store researcher-provided information as a note node retrieval can surface.

    The node is marked ``origin=researcher`` so synthesis labels it as the
    researcher's own input rather than an independent source.
    """
    ctxflow = _resolve_ctxflow(project_id)
    title = title.strip()
    content = content.strip()
    if title:
        content = f"{title}\n\n{content}"

    note_tags = {tag.strip().lower() for tag in tags or [] if tag.strip()}
    note_tags.update({"note", "researcher"})
    if kind != "note":
        note_tags.add(kind.replace("_", "-"))

    node_id = ctxflow.ingest(
        content=content,
        node_type="note",
        tags=note_tags,
        metadata={
            "project_id": project_id,
            "title": title,
            "note_kind": kind,
            "origin": "researcher",
        },
        check_contradictions=False,
    )
    node = ctxflow.graph.get_node(node_id)
    bump_graph_revision(project_id)
    workspace = _app_state.get("workspace")
    if workspace is not None:
        workspace.save_graph(project_id)
    activity = _app_state.get("activity")
    if activity is not None:
        try:
            activity.record(project_id, "researcher_note_added",
                            {"node_id": node_id, "kind": kind, "title": title[:200]}, actor="researcher")
        except Exception:  # noqa: BLE001 - activity is best-effort
            logger.warning("Could not record note activity")
    return node


@router.post("/notes", response_model=NoteResponse)
async def create_note(request: NoteCreateRequest) -> NoteResponse:
    """Store a researcher note as a CtxFlow node."""
    try:
        node = create_researcher_note(request.project_id, request.content, title=request.title,
                                      tags=request.tags, kind=request.kind)
        return _to_response(node)
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Note creation failed: %s", exc, exc_info=True)
        raise HTTPException(500, detail=str(exc))


@router.get("/notes", response_model=NoteListResponse)
async def list_notes(project_id: str = "default") -> NoteListResponse:
    """List notes for a project (newest first)."""
    ctxflow = _resolve_ctxflow(project_id)

    notes: List[NoteResponse] = []
    for node in ctxflow.graph.all_nodes():
        if node.node_type != "note":
            continue
        if str((node.metadata or {}).get("project_id", "default")) != project_id:
            continue
        notes.append(_to_response(node))

    notes.sort(key=lambda note: note.timestamp, reverse=True)
    return NoteListResponse(notes=notes, total=len(notes))
