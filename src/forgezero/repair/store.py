"""Atomic workspace-local JSON checkpoint store for Phase 8 repair runs."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from forgezero.paths import resolve_workspace_path
from forgezero.repair.models import RUN_ID_RE, RepairRunState


class RepairStoreError(RuntimeError):
    """Raised when a repair checkpoint cannot be safely persisted or loaded."""


class RepairStore:
    """Persists RepairRunState checkpoints atomically inside .forgezero/repairs/."""

    def __init__(
        self,
        base_dir: Path | None = None,
        *,
        workspace_root: Path | None = None,
    ) -> None:
        self.workspace_root = (
            Path(workspace_root).resolve() if workspace_root is not None else Path.cwd().resolve()
        )
        self.base_dir = (
            resolve_workspace_path(base_dir, self.workspace_root)
            if base_dir is not None
            else resolve_workspace_path(".forgezero/repairs", self.workspace_root)
        )

    def _run_path(self, run_id: str) -> Path:
        cleaned = run_id.strip()
        if not RUN_ID_RE.fullmatch(cleaned):
            raise RepairStoreError(f"Invalid run_id {run_id!r}.")
        return resolve_workspace_path(f"{cleaned}.json", self.base_dir)

    def exists(self, run_id: str) -> bool:
        """Return True if a checkpoint exists for *run_id*."""
        return self._run_path(run_id).is_file()

    def save(self, run: RepairRunState) -> Path:
        """Atomically write *run* checkpoint JSON inside the workspace repairs directory."""
        target = self._run_path(run.run_id)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        resolved_dir = resolve_workspace_path(self.base_dir, self.workspace_root)
        payload = run.model_dump_json(indent=2) + "\n"

        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{run.run_id}.",
            suffix=".tmp",
            dir=str(resolved_dir),
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, target)
        except Exception as exc:
            tmp_path.unlink(missing_ok=True)
            raise RepairStoreError(
                f"Failed to save repair checkpoint {run.run_id!r}: {exc}"
            ) from exc
        return target

    def load(self, run_id: str) -> RepairRunState:
        """Load and validate a persisted RepairRunState from disk."""
        target = self._run_path(run_id)
        if not target.is_file():
            raise RepairStoreError(f"Repair checkpoint {run_id!r} not found at {target}.")
        try:
            return RepairRunState.model_validate_json(target.read_text(encoding="utf-8"))
        except Exception as exc:
            raise RepairStoreError(f"Failed to load repair checkpoint {run_id!r}: {exc}") from exc

    def list_run_ids(self) -> list[str]:
        """Return sorted repair run IDs stored in base_dir."""
        if not self.base_dir.exists():
            return []
        resolved_dir = resolve_workspace_path(self.base_dir, self.workspace_root)
        ids: list[str] = []
        for entry in resolved_dir.iterdir():
            if entry.is_file() and entry.suffix == ".json" and RUN_ID_RE.fullmatch(entry.stem):
                ids.append(entry.stem)
        return sorted(ids)

    def delete(self, run_id: str) -> bool:
        """Delete a repair checkpoint if it exists; return True if removed."""
        target = self._run_path(run_id)
        if not target.exists():
            return False
        target.unlink()
        return True
