"""Atomic workspace-local JSON persistence for ForgeZero TaskPlan state."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from forgezero.paths import resolve_workspace_path
from forgezero.planning.models import PLAN_ID_PATTERN, TaskPlan


class TaskStoreError(RuntimeError):
    """Raised when a task plan cannot be safely persisted or loaded."""


class TaskStore:
    """Stores TaskPlan JSON files atomically inside <workspace>/.forgezero/tasks/."""

    def __init__(
        self,
        workspace_root: str | Path,
        *,
        relative_dir: str = ".forgezero/tasks",
    ) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.tasks_dir = resolve_workspace_path(relative_dir, self.workspace_root)

    def _plan_path(self, plan_id: str) -> Path:
        cleaned = plan_id.strip()
        if not PLAN_ID_PATTERN.fullmatch(cleaned):
            raise TaskStoreError(f"Invalid plan_id {plan_id!r}.")
        return resolve_workspace_path(f"{cleaned}.json", self.tasks_dir)

    def exists(self, plan_id: str) -> bool:
        """Return True if a persisted plan exists for plan_id."""
        return self._plan_path(plan_id).is_file()

    def save(self, plan: TaskPlan) -> Path:
        """Atomically write plan JSON to disk inside the workspace tasks directory."""
        target = self._plan_path(plan.plan_id)
        self.tasks_dir.mkdir(parents=True, exist_ok=True)
        # Re-validate resolved tasks_dir after mkdir to guard against symlink/junction swaps.
        resolved_dir = resolve_workspace_path(self.tasks_dir, self.workspace_root)
        payload = plan.model_dump_json(indent=2) + "\n"

        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{plan.plan_id}.",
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
            raise TaskStoreError(f"Failed to save task plan {plan.plan_id!r}: {exc}") from exc
        return target

    def load(self, plan_id: str) -> TaskPlan:
        """Load and validate a persisted TaskPlan from disk."""
        target = self._plan_path(plan_id)
        if not target.is_file():
            raise TaskStoreError(f"Task plan {plan_id!r} not found at {target}.")
        try:
            raw = target.read_text(encoding="utf-8")
            return TaskPlan.model_validate_json(raw)
        except Exception as exc:
            raise TaskStoreError(f"Failed to load task plan {plan_id!r}: {exc}") from exc

    def list_plan_ids(self) -> list[str]:
        """Return sorted plan IDs stored in tasks_dir."""
        if not self.tasks_dir.exists():
            return []
        resolved_dir = resolve_workspace_path(self.tasks_dir, self.workspace_root)
        ids: list[str] = []
        for entry in resolved_dir.iterdir():
            if (
                entry.is_file()
                and entry.suffix == ".json"
                and PLAN_ID_PATTERN.fullmatch(entry.stem)
            ):
                ids.append(entry.stem)
        return sorted(ids)

    def delete(self, plan_id: str) -> bool:
        """Delete a persisted plan file if it exists; return True if removed."""
        target = self._plan_path(plan_id)
        if not target.exists():
            return False
        target.unlink()
        return True
