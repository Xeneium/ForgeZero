"""Workspace-confined, role-safe file tools for ForgeZero Phase 5."""

from pathlib import Path

from forgezero.paths import (
    WorkspaceBoundaryError,
    resolve_workspace_path,
    validate_task_workspace,
)

BLOCKED_PATH_SEGMENTS = frozenset({".git", ".venv", ".pytest_cache", ".ruff_cache", "__pycache__"})
BLOCKED_FILE_SUFFIXES = (".secret.json", ".pem", ".key")


def is_blocked_relative_path(rel_path: str | Path) -> bool:
    """Return True if *rel_path* targets credentials, keys, or protected internal dirs."""
    raw = str(rel_path).replace("\\", "/")
    if "\x00" in raw:
        return True
    parts = [p for p in Path(raw).parts if p not in {".", ""}]
    for part in parts:
        lower = part.lower()
        if part in BLOCKED_PATH_SEGMENTS or lower == ".env" or lower.startswith(".env."):
            return True
    if ".forgezero/band" in raw.lower():
        return True
    lower_raw = raw.lower()
    return any(lower_raw.endswith(suf) for suf in BLOCKED_FILE_SUFFIXES)


class WorkspaceTools:
    """Bounded, workspace-confined file inspection and editing tools."""

    def __init__(
        self,
        task_workspace: str | Path,
        *,
        workspace_root: str | Path | None = None,
        max_file_bytes: int = 200_000,
        max_list_entries: int = 200,
    ) -> None:
        self.workspace_root = (
            Path(workspace_root).resolve(strict=False)
            if workspace_root is not None
            else Path.cwd().resolve(strict=False)
        )
        self.task_workspace = validate_task_workspace(task_workspace, self.workspace_root)
        self.max_file_bytes = max_file_bytes
        self.max_list_entries = max_list_entries

    def _safe_path(self, rel_path: str) -> Path:
        if "\x00" in rel_path:
            raise WorkspaceBoundaryError("Path contains NUL byte.")
        if Path(rel_path).is_absolute():
            raise WorkspaceBoundaryError("Absolute paths are not permitted; use relative paths.")
        if is_blocked_relative_path(rel_path):
            raise WorkspaceBoundaryError(f"Access to protected path '{rel_path}' is denied.")
        return resolve_workspace_path(rel_path, self.task_workspace)

    def list_files(self, rel_path: str = ".", max_entries: int = 200) -> dict[str, object]:
        """List files and directories relative to *task_workspace*."""
        limit = max(1, min(max_entries, self.max_list_entries))
        try:
            target = self._safe_path(rel_path)
        except WorkspaceBoundaryError as exc:
            return {"ok": False, "error": str(exc)}

        if not target.exists():
            return {"ok": False, "error": f"Path '{rel_path}' does not exist."}
        if not target.is_dir():
            return {"ok": False, "error": f"Path '{rel_path}' is not a directory."}

        entries: list[str] = []
        truncated = False
        for item in sorted(target.rglob("*")):
            rel = item.relative_to(self.task_workspace)
            if is_blocked_relative_path(rel):
                continue
            label = f"{rel.as_posix()}/" if item.is_dir() else rel.as_posix()
            entries.append(label)
            if len(entries) >= limit:
                truncated = True
                break
        return {"ok": True, "entries": entries, "truncated": truncated}

    def read_file(
        self,
        rel_path: str,
        start_line: int = 1,
        max_lines: int = 300,
    ) -> dict[str, object]:
        """Read UTF-8 text from *rel_path* within bounded line and byte limits."""
        if start_line < 1 or max_lines < 1:
            return {"ok": False, "error": "start_line and max_lines must be >= 1."}
        try:
            target = self._safe_path(rel_path)
        except WorkspaceBoundaryError as exc:
            return {"ok": False, "error": str(exc)}

        if not target.is_file():
            return {"ok": False, "error": f"File '{rel_path}' does not exist."}

        raw = target.read_bytes()
        if len(raw) > self.max_file_bytes:
            return {
                "ok": False,
                "error": f"File '{rel_path}' exceeds max_file_bytes ({self.max_file_bytes}).",
            }
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return {"ok": False, "error": f"File '{rel_path}' is not valid UTF-8 text."}

        lines = text.splitlines()
        total_lines = len(lines)
        start_idx = start_line - 1
        end_idx = min(start_idx + max_lines, total_lines)
        slice_lines = lines[start_idx:end_idx] if start_idx < total_lines else []
        return {
            "ok": True,
            "path": target.relative_to(self.task_workspace).as_posix(),
            "start_line": start_line,
            "end_line": start_idx + len(slice_lines) if slice_lines else start_line - 1,
            "total_lines": total_lines,
            "truncated": end_idx < total_lines,
            "content": "\n".join(slice_lines),
        }

    def write_file(self, rel_path: str, content: str) -> dict[str, object]:
        """Write UTF-8 text to *rel_path* inside *task_workspace*."""
        encoded = content.encode("utf-8")
        if len(encoded) > self.max_file_bytes:
            return {
                "ok": False,
                "error": f"Content exceeds max_file_bytes ({self.max_file_bytes}).",
            }
        try:
            target = self._safe_path(rel_path)
        except WorkspaceBoundaryError as exc:
            return {"ok": False, "error": str(exc)}

        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(encoded)
        return {
            "ok": True,
            "path": target.relative_to(self.task_workspace).as_posix(),
            "bytes_written": len(encoded),
        }

    def replace_in_file(self, rel_path: str, old_text: str, new_text: str) -> dict[str, object]:
        """Replace a single unique occurrence of *old_text* with *new_text* in *rel_path*."""
        if not old_text:
            return {"ok": False, "error": "old_text must not be empty."}
        try:
            target = self._safe_path(rel_path)
        except WorkspaceBoundaryError as exc:
            return {"ok": False, "error": str(exc)}

        if not target.is_file():
            return {"ok": False, "error": f"File '{rel_path}' does not exist."}

        try:
            existing = target.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return {"ok": False, "error": f"File '{rel_path}' is not valid UTF-8 text."}

        count = existing.count(old_text)
        if count == 0:
            return {"ok": False, "error": "old_text not found in file."}
        if count > 1:
            return {
                "ok": False,
                "error": (
                    f"old_text matched {count} times; provide more context for a unique match."
                ),
            }

        updated = existing.replace(old_text, new_text, 1)
        encoded = updated.encode("utf-8")
        if len(encoded) > self.max_file_bytes:
            return {
                "ok": False,
                "error": f"Resulting file exceeds max_file_bytes ({self.max_file_bytes}).",
            }
        target.write_bytes(encoded)
        return {
            "ok": True,
            "path": target.relative_to(self.task_workspace).as_posix(),
            "bytes_written": len(encoded),
        }
