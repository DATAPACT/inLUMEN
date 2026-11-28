"""Filesystem store for the large payloads of pipeline runs.

manager.PipelineRunManager keeps here the executable bundle of each run and the
outputs that the code generation service returns inline; the run records in
store.PipelineRunStore hold only paths to these files. Files live under
``<root>/<workspace_id>/<run_id>/``. Runner replicas must share the root.
"""
from __future__ import annotations

import base64
import json
import os
import tempfile
import re
import shutil
from copy import deepcopy
from pathlib import Path, PurePosixPath
from typing import Any

SAFE_RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,159}$")


def atomic_write(path: Path, body: bytes) -> None:
    """Write a file so that readers see either the old file or the complete new one.

    The bytes go to a temporary file in the same directory, are flushed to
    disk, and the file is then renamed over ``path``.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, staging = tempfile.mkstemp(prefix=".pending-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(staging, path)
    finally:
        if os.path.exists(staging): os.unlink(staging)


class PipelineArtifactStore:
    """Filesystem payload store; lifecycle metadata remains in the job database."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def store_bundle(
        self,
        run_id: str,
        files: list[dict[str, Any]],
        workspace_id: str = "local-workspace",
    ) -> str:
        """Save the bundle file list of a run and return the file path.

        The run record keeps the path as ``_bundle_reference``. Raises
        ValueError for an unsafe run or workspace id.
        """
        path = self._run_root(run_id, workspace_id) / "bundle-files.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, json.dumps(files, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        return str(path)

    def load_bundle(self, reference: str) -> list[dict[str, Any]]:
        """Read a bundle saved by ``store_bundle``; entries that are not objects are dropped.

        Raises ValueError when the reference points outside the store and
        TypeError when the file does not hold a list.
        """
        path = self._safe_reference(reference)
        parsed = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(parsed, list):
            raise TypeError("Stored executable bundle is not a file list.")
        return [deepcopy(item) for item in parsed if isinstance(item, dict)]

    def store_outputs(
        self,
        run_id: str,
        outputs: list[dict[str, Any]],
        workspace_id: str = "local-workspace",
    ) -> list[dict[str, Any]]:
        """Write inline run outputs to disk and return their metadata without content.

        Each written file's location is recorded in ``_storage_path``. Entries
        with ``storage == "minio"`` are already in object storage and are only
        copied without their content. Raises ValueError for an unsafe output
        path or invalid base64 content.
        """
        stored = []
        output_root = self._run_root(run_id, workspace_id) / "artifacts"
        for entry in outputs:
            path = self._safe_relative(entry.get("path"))
            if entry.get("storage") == "minio":
                # Codegen already stored the bytes in object storage; keep the reference.
                stored.append({
                    key: deepcopy(value)
                    for key, value in entry.items()
                    if key not in {"content", "content_encoding"}
                })
                continue
            destination = (output_root / Path(*path.parts)).resolve()
            if output_root.resolve() not in destination.parents:
                raise ValueError(f"Unsafe pipeline output path: {path}")
            destination.parent.mkdir(parents=True, exist_ok=True)
            content = str(entry.get("content") or "")
            body = (
                base64.b64decode(content, validate=True)
                if str(entry.get("content_encoding") or "") == "base64"
                else content.encode("utf-8")
            )
            atomic_write(destination, body)
            metadata = {
                key: deepcopy(value)
                for key, value in entry.items()
                if key not in {"content", "content_encoding"}
            }
            metadata["_storage_path"] = str(destination)
            stored.append(metadata)
        return stored

    def read_output(
        self, reference: str, offset: int = 0, length: int | None = None
    ) -> tuple[bytes, int]:
        """Return a byte window of a stored output and the output's full size."""
        path = self._safe_reference(reference)
        size = path.stat().st_size
        with path.open("rb") as handle:
            handle.seek(min(max(offset, 0), size))
            body = handle.read() if length is None else handle.read(max(length, 0))
        return body, size

    def clear(self, workspace_id: str | None = None) -> int:
        """Remove run payloads, optionally constrained to one workspace.

        Returns the number of entries removed directly under the workspace
        directory, or under the root when no workspace is given. With a
        workspace id, the workspace directory itself is removed as well.
        """
        removed = 0
        target = (
            self.root if workspace_id is None else self._workspace_root(workspace_id)
        )
        if not target.exists():
            return 0
        for child in target.iterdir():
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
            removed += 1
        if workspace_id is not None:
            target.rmdir()
        return removed

    def _workspace_root(self, workspace_id: str) -> Path:
        if not SAFE_RUN_ID.fullmatch(workspace_id):
            raise ValueError("Unsafe workspace id.")
        return self.root / workspace_id

    def _run_root(self, run_id: str, workspace_id: str = "local-workspace") -> Path:
        if not SAFE_RUN_ID.fullmatch(run_id):
            raise ValueError("Unsafe pipeline run id.")
        return self._workspace_root(workspace_id) / run_id

    def _safe_reference(self, reference: str) -> Path:
        path = Path(str(reference or "")).expanduser().resolve()
        if self.root != path and self.root not in path.parents:
            raise ValueError("Artifact reference escapes the runner artifact store.")
        return path

    @staticmethod
    def _safe_relative(value: Any) -> PurePosixPath:
        path = PurePosixPath(str(value or "").strip())
        if not str(path) or path.is_absolute() or ".." in path.parts:
            raise ValueError(f"Unsafe pipeline artifact path: {value!r}")
        return path
