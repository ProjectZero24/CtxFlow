"""Append-only per-project activity and decision log.

Each project has ``projects/<id>/activity/log.jsonl``. Entries are only ever
appended; corrupt lines are skipped on read so one bad write cannot hide history.
"""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from researchos.project_store import ProjectStore

MAX_DETAIL_CHARS = 4000


class ActivityLog:
    def __init__(self, store: ProjectStore) -> None:
        self.store = store

    def _path(self, project_id: str) -> Path:
        return self.store.project_dir(project_id) / "activity" / "log.jsonl"

    def record(
        self,
        project_id: str,
        kind: str,
        data: Optional[Dict[str, Any]] = None,
        *,
        actor: str = "system",
    ) -> Dict[str, Any]:
        entry = {
            "id": uuid.uuid4().hex[:16],
            "project_id": project_id,
            "kind": kind,
            "actor": actor or "system",
            "at": time.time(),
            "data": data or {},
        }
        line = json.dumps(entry, ensure_ascii=False, default=str)
        if len(line) > MAX_DETAIL_CHARS:
            entry["data"] = {"truncated": True}
            line = json.dumps(entry, ensure_ascii=False, default=str)
        path = self._path(project_id)
        with self.store.lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        return entry

    def list(
        self,
        project_id: str,
        *,
        kind: Optional[str] = None,
        limit: int = 100,
        before: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        path = self._path(project_id)
        if not path.exists():
            return []
        entries: List[Dict[str, Any]] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(entry, dict):
                continue
            if kind and entry.get("kind") != kind:
                continue
            if before is not None and float(entry.get("at") or 0) >= before:
                continue
            entries.append(entry)
        entries.reverse()
        return entries[:limit]
