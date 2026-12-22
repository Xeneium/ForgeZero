"""Workspace path boundary utilities for ForgeZero."""

import os
from pathlib import Path


class WorkspaceBoundaryError(ValueError):
    """Raised when a path resolves outside the authorized workspace root."""


_FORBIDDEN_WORKSPACE_NAMES = frozenset({".git", ".env", ".venv"})
_WINDOWS_RESERVED_DEVICE_NAMES = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)


def _check_no_nul_bytes(value: str | Path) -> str:
    text = str(value)
    if "\x00" in text or "\r" in text or "\n" in text:
        raise WorkspaceBoundaryError("Path contains invalid control characters.")
    if text.startswith(("\\\\", "//")):
        raise WorkspaceBoundaryError("UNC network paths are not permitted.")
    return text


def _check_no_ntfs_ads(target: Path) -> None:
    """Reject NTFS Alternate Data Stream colons in path segments (preserving Windows drive)."""
    parts = target.parts
    start_idx = 1 if target.drive else 0
    for part in parts[start_idx:]:
        if ":" in part:
            raise WorkspaceBoundaryError("NTFS alternate data stream syntax is not permitted.")


def _is_link_or_junction(path: Path) -> bool:
    is_junction = getattr(os.path, "isjunction", None)
    return path.is_symlink() or (is_junction is not None and is_junction(path))


def _ensure_no_escaping_links(candidate: Path, root: Path) -> None:
    """Reject symlinks or Windows junctions along *candidate* that escape *root*."""
    current = root
    for part in candidate.parts:
        current = current / part
        if _is_link_or_junction(current):
            target = current.resolve(strict=False)
            if not target.is_relative_to(root):
                raise WorkspaceBoundaryError(
                    f"Link '{current}' resolves outside workspace root '{root}'."
                )


def resolve_workspace_path(target: str | Path, workspace_root: str | Path) -> Path:
    """Resolve *target* relative to *workspace_root* and verify it stays inside.

    Note: This is an application-level path check and does not replace
    OS-level filesystem or container isolation, and is subject to TOCTOU races
    if the host filesystem is mutated concurrently.
    """
    _check_no_nul_bytes(target)
    _check_no_nul_bytes(workspace_root)

    root = Path(workspace_root).resolve(strict=False)
    candidate = Path(target)
    _check_no_ntfs_ads(candidate)

    if not candidate.is_absolute():
        _ensure_no_escaping_links(candidate, root)
        resolved = (root / candidate).resolve(strict=False)
    else:
        resolved = candidate.resolve(strict=False)
        if resolved.is_relative_to(root):
            _ensure_no_escaping_links(resolved.relative_to(root), root)

    if not resolved.is_relative_to(root):
        raise WorkspaceBoundaryError(f"Path '{target}' resolves outside workspace root '{root}'.")
    return resolved


def validate_task_workspace(task_workspace: str | Path, project_root: str | Path) -> Path:
    """Validate that *task_workspace* is a dedicated directory inside *project_root*."""
    root = Path(project_root).resolve(strict=False)
    raw_candidate = Path(task_workspace)
    unresolved = raw_candidate if raw_candidate.is_absolute() else root / raw_candidate
    if _is_link_or_junction(unresolved):
        raise WorkspaceBoundaryError(
            f"Task workspace '{unresolved}' cannot be a symlink or junction."
        )

    resolved = resolve_workspace_path(task_workspace, root)

    if resolved == root:
        raise WorkspaceBoundaryError("Task workspace must be a subdirectory, not the project root.")

    rel_parts = resolved.relative_to(root).parts
    for part in rel_parts:
        normalized = part.rstrip(". ").lower()
        stem = normalized.split(".", 1)[0]
        if (
            normalized in _FORBIDDEN_WORKSPACE_NAMES
            or normalized.startswith(".env.")
            or stem in _WINDOWS_RESERVED_DEVICE_NAMES
        ):
            raise WorkspaceBoundaryError(
                f"Task workspace '{resolved}' overlaps a protected project path."
            )

    if not resolved.is_dir():
        raise WorkspaceBoundaryError(f"Task workspace '{resolved}' must be an existing directory.")

    return resolved
