"""Readable text of each source, kept beside the project graph.

Paper nodes hold metadata only; the abstract, excerpts or parsed full text a
claim was extracted from is stored here so the paper reader can show claims in
place. Keeping it out of the graph stops large documents from growing every
graph save and every context-assembly pass.

Persistent stores write ``<root>/projects/<project>/source_texts/<id>.json``;
without a root (tests, non-persistent workspaces) texts live in memory.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from researchos.project_store import ProjectStore, StoreError, safe_key, sha256_bytes, stable_hash

logger = logging.getLogger(__name__)

MAX_SOURCE_TEXT_CHARS = 400_000
TEXT_KINDS = ("abstract", "excerpts", "content", "full_text")

SectionInput = Tuple[str, str, Optional[int]]


def compose_sections(sections: Iterable[SectionInput]) -> Tuple[str, List[Dict[str, Any]]]:
    """Join ``(title, text, page)`` sections and record where each one starts."""
    parts: List[str] = []
    records: List[Dict[str, Any]] = []
    offset = 0
    for title, body, page in sections:
        heading = str(title or "").strip()
        body = str(body or "").strip()
        if not heading and not body:
            continue
        block = f"{heading}\n{body}" if heading and body else heading or body
        if parts:
            offset += 2
        records.append({
            "title": heading,
            "page": page,
            "start": offset,
            "body_start": offset + (len(heading) + 1 if heading and body else 0),
            "end": offset + len(block),
        })
        parts.append(block)
        offset += len(block)
    return "\n\n".join(parts), records


def _file_key(source_id: str) -> str:
    try:
        return safe_key(source_id)
    except StoreError:
        return stable_hash(source_id, length=32)


class SourceTextStore:
    """Per-project source texts, on disk when given a root."""

    def __init__(self, root: Optional[Path] = None) -> None:
        self._store = ProjectStore(Path(root)) if root is not None else None
        self._memory: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self._lock = threading.Lock()

    @property
    def persistent(self) -> bool:
        return self._store is not None

    def _path(self, project_id: str, source_id: str) -> Path:
        assert self._store is not None
        return self._store.kind_dir(project_id, "source_texts") / f"{_file_key(source_id)}.json"

    def save(
        self,
        project_id: str,
        source_id: str,
        *,
        kind: str,
        text: str = "",
        sections: Optional[Sequence[SectionInput]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Store the text for one source; returns the record, or None when empty."""
        section_records: List[Dict[str, Any]] = []
        if sections:
            text, section_records = compose_sections(sections)
        text = str(text or "")
        if not text.strip():
            return None
        truncated = len(text) > MAX_SOURCE_TEXT_CHARS
        if truncated:
            text = text[:MAX_SOURCE_TEXT_CHARS]
            section_records = [s for s in section_records if s["start"] < MAX_SOURCE_TEXT_CHARS]
            for record in section_records:
                record["end"] = min(record["end"], MAX_SOURCE_TEXT_CHARS)
        record = {
            "source_id": source_id,
            "kind": kind if kind in TEXT_KINDS else "content",
            "text": text,
            "sections": section_records,
            "chars": len(text),
            "truncated": truncated,
            "content_hash": sha256_bytes(text.encode("utf-8")),
            "saved_at": time.time(),
        }
        if self._store is None:
            with self._lock:
                self._memory[(project_id, source_id)] = record
        else:
            self._store.write_json(self._path(project_id, source_id), record)
        return record

    def load(self, project_id: str, source_id: str) -> Optional[Dict[str, Any]]:
        if self._store is None:
            with self._lock:
                return self._memory.get((project_id, source_id))
        try:
            payload = self._store.read_json(self._path(project_id, source_id))
        except (OSError, ValueError, StoreError):
            return None
        return payload if isinstance(payload, dict) and payload.get("text") else None

    def delete(self, project_id: str, source_id: str) -> None:
        if self._store is None:
            with self._lock:
                self._memory.pop((project_id, source_id), None)
            return
        try:
            self._path(project_id, source_id).unlink(missing_ok=True)
        except (OSError, StoreError):
            pass


_DEFAULT: Optional[SourceTextStore] = None
_DEFAULT_LOCK = threading.Lock()


def get_source_texts() -> SourceTextStore:
    global _DEFAULT
    with _DEFAULT_LOCK:
        if _DEFAULT is None:
            _DEFAULT = SourceTextStore()
        return _DEFAULT


def set_source_texts(store: Optional[SourceTextStore]) -> None:
    global _DEFAULT
    with _DEFAULT_LOCK:
        _DEFAULT = store


def configure_source_texts(root: Optional[Path]) -> SourceTextStore:
    """Install the process-wide store (on disk under *root*, else in memory)."""
    store = SourceTextStore(root)
    set_source_texts(store)
    return store


def remember_source_text(
    project_id: Optional[str],
    source_id: str,
    *,
    kind: str,
    text: str = "",
    sections: Optional[Sequence[SectionInput]] = None,
) -> None:
    """Best-effort save used by ingestion paths; never fails an ingest."""
    try:
        get_source_texts().save(
            project_id or "default", source_id, kind=kind, text=text, sections=sections
        )
    except Exception as exc:  # noqa: BLE001 - the reader view is optional
        logger.warning("Could not store text for source %s: %s", source_id, exc)
