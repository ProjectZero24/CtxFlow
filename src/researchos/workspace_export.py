"""Single-project export/import archives.

An export is a zip with ``manifest.json`` (sha256 per file), ``project/``
(the project directory with a freshly serialised ``graph.json`` and
``meta.json``, so it works with any graph backend) and ``runs/`` (that
project's run records). Import is restore-only: the archive's project id must
not exist yet, every member must be listed in the manifest with a matching
checksum, and absolute paths, ``..`` segments and symlinks are rejected.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tempfile
import time
import uuid
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional

from researchos.persistence import sanitize_project_id

EXPORT_FORMAT = "researchos-project-export"
EXPORT_VERSION = 1
MAX_IMPORT_BYTES = 200 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 1024 * 1024 * 1024
MAX_MEMBERS = 20_000
_GENERATED = {"graph.json", "meta.json"}


class ExportError(ValueError):
    """An export or import cannot be completed safely."""


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def export_project(
    workspace: Any, project_id: str, output: Path, *, project_root: Optional[Path] = None
) -> Dict[str, Any]:
    """Write a project archive to ``output`` and return its manifest."""
    project_id = sanitize_project_id(project_id)
    if not workspace.has_project(project_id):
        raise ExportError(f"Project {project_id!r} not found.")
    graph = workspace.get_graph(project_id)
    meta = workspace.get_meta(project_id)
    files: Dict[str, Dict[str, Any]] = {}
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:

        def put(name: str, payload: bytes) -> None:
            archive.writestr(name, payload)
            files[name] = {"sha256": _sha256(payload), "bytes": len(payload)}

        with tempfile.TemporaryDirectory(prefix="researchos-export-") as tmp:
            graph_path = Path(tmp) / "graph.json"
            graph.export(str(graph_path), format="json")
            put("project/graph.json", graph_path.read_bytes())
        put("project/meta.json", json.dumps(meta.to_dict(), indent=2).encode("utf-8"))

        root = Path(project_root) if project_root is not None else (
            Path(workspace.data_dir) / "projects" / project_id
        )
        if root.is_dir():
            for path in sorted(root.rglob("*")):
                rel = path.relative_to(root).as_posix()
                if path.is_symlink() or not path.is_file() or rel in _GENERATED:
                    continue
                if any(part.startswith((".tmp-", ".")) for part in path.relative_to(root).parts):
                    continue
                put(f"project/{rel}", path.read_bytes())

        runs_dir = Path(workspace.data_dir) / "runs"
        if workspace.persist and runs_dir.is_dir():
            for path in sorted(runs_dir.glob("*.json")):
                try:
                    payload = path.read_bytes()
                    record = json.loads(payload)
                except (OSError, json.JSONDecodeError):
                    continue
                if isinstance(record, dict) and record.get("project_id") == project_id:
                    put(f"runs/{path.name}", payload)

        manifest = {
            "format": EXPORT_FORMAT,
            "version": EXPORT_VERSION,
            "project_id": project_id,
            "exported_at": time.time(),
            "backend": workspace.backend,
            "files": files,
        }
        archive.writestr("manifest.json", json.dumps(manifest, indent=2, sort_keys=True))
    return manifest


def _check_member(info: zipfile.ZipInfo) -> str:
    name = info.filename
    if "\\" in name or name.startswith("/") or (len(name) > 1 and name[1] == ":"):
        raise ExportError(f"Archive member {name!r} has an unsafe path.")
    parts = PurePosixPath(name).parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise ExportError(f"Archive member {name!r} has an unsafe path.")
    if stat.S_ISLNK(info.external_attr >> 16):
        raise ExportError(f"Archive member {name!r} is a symlink.")
    if parts[0] not in ("project", "runs") and name != "manifest.json":
        raise ExportError(f"Archive member {name!r} is outside project/ or runs/.")
    if parts[0] == "runs" and (len(parts) != 2 or not parts[1].endswith(".json")):
        raise ExportError(f"Archive member {name!r} is not a run record.")
    return name


def import_project(workspace: Any, archive_path: Path) -> Dict[str, Any]:
    """Restore a project archive into a workspace where it does not yet exist."""
    if not workspace.persist:
        raise ExportError("Import requires a persistent workspace.")
    if archive_path.stat().st_size > MAX_IMPORT_BYTES:
        raise ExportError("Archive is too large.")
    try:
        archive = zipfile.ZipFile(archive_path)
    except zipfile.BadZipFile:
        raise ExportError("File is not a valid zip archive.") from None
    with archive:
        infos = [i for i in archive.infolist() if not i.is_dir()]
        if len(infos) > MAX_MEMBERS:
            raise ExportError("Archive has too many members.")
        if sum(i.file_size for i in infos) > MAX_UNCOMPRESSED_BYTES:
            raise ExportError("Archive expands beyond the size limit.")
        names = [_check_member(i) for i in infos]
        if len(set(names)) != len(names):
            raise ExportError("Archive contains duplicate members.")
        if "manifest.json" not in names:
            raise ExportError("Archive has no manifest.json.")
        try:
            manifest = json.loads(archive.read("manifest.json"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise ExportError("manifest.json is not valid JSON.") from None
        if not isinstance(manifest, dict) or manifest.get("format") != EXPORT_FORMAT:
            raise ExportError("Not a ResearchOS project export.")
        if manifest.get("version") != EXPORT_VERSION:
            raise ExportError(f"Unsupported export version {manifest.get('version')!r}.")
        try:
            project_id = sanitize_project_id(str(manifest.get("project_id") or ""))
        except ValueError as exc:
            raise ExportError(str(exc)) from None
        expected = manifest.get("files")
        if not isinstance(expected, dict):
            raise ExportError("Manifest has no file list.")
        members = set(names) - {"manifest.json"}
        if members != set(expected):
            raise ExportError("Archive members do not match the manifest.")
        if workspace.has_project(project_id):
            raise ExportError(f"Project {project_id!r} already exists; import is restore-only.")

        data_dir = Path(workspace.data_dir)
        target = data_dir / "projects" / project_id
        runs_dir = data_dir / "runs"
        staging = data_dir / f".import-{uuid.uuid4().hex}"
        run_files: List[str] = []
        try:
            for name in sorted(members):
                payload = archive.read(name)
                if _sha256(payload) != str((expected[name] or {}).get("sha256")):
                    raise ExportError(f"Checksum mismatch for {name!r}.")
                if name.startswith("runs/"):
                    try:
                        record = json.loads(payload)
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        raise ExportError(f"Run record {name!r} is not valid JSON.") from None
                    if not isinstance(record, dict) or record.get("project_id") != project_id:
                        raise ExportError(f"Run record {name!r} belongs to another project.")
                    if (runs_dir / PurePosixPath(name).name).exists():
                        raise ExportError(f"Run {PurePosixPath(name).name!r} already exists.")
                    run_files.append(name)
                path = staging.joinpath(*PurePosixPath(name).parts)
                if staging.resolve() not in path.resolve().parents:
                    raise ExportError(f"Archive member {name!r} escapes the import directory.")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(payload)
            meta_path = staging / "project" / "meta.json"
            if not meta_path.exists():
                raise ExportError("Archive has no project/meta.json.")
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if str(meta.get("project_id")) != project_id:
                raise ExportError("meta.json project_id does not match the manifest.")
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staging / "project", target)
            runs_dir.mkdir(parents=True, exist_ok=True)
            for name in run_files:
                os.replace(staging.joinpath(*PurePosixPath(name).parts), runs_dir / PurePosixPath(name).name)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
    workspace.reload_project(project_id)
    workspace.get_graph(project_id)
    return {
        "project_id": project_id,
        "files": len(members),
        "runs": len(run_files),
        "exported_at": manifest.get("exported_at"),
    }
