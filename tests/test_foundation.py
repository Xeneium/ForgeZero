"""Phase 0 foundation tests for ForgeZero."""

import importlib.metadata
import sys
from pathlib import Path

import pytest

import forgezero
from forgezero import WorkspaceBoundaryError, resolve_workspace_path


def test_python_version_is_3_13() -> None:
    """ForgeZero requires Python 3.13.x."""
    assert (3, 13) <= sys.version_info[:2] < (3, 14)


def test_package_import_and_version_metadata() -> None:
    """Package imports cleanly and matches installed distribution metadata."""
    assert forgezero.__version__ == "0.1.0"
    assert importlib.metadata.version("forgezero") == forgezero.__version__


def test_resolve_workspace_path_allows_internal_paths() -> None:
    """Paths within workspace_root resolve inside workspace_root."""
    root = Path.cwd().resolve()
    resolved = resolve_workspace_path("src/forgezero/__init__.py", root)
    assert resolved == root / "src" / "forgezero" / "__init__.py"
    assert resolved.is_relative_to(root)


def test_resolve_workspace_path_blocks_traversal() -> None:
    """Parent-directory traversal outside workspace_root raises WorkspaceBoundaryError."""
    root = Path.cwd().resolve()
    with pytest.raises(WorkspaceBoundaryError):
        resolve_workspace_path("../outside_file.txt", root)


def test_env_example_contains_placeholders_only() -> None:
    """Example configuration exists and does not embed real API key prefixes."""
    env_example = Path.cwd() / ".env.example"
    assert env_example.is_file()
    content = env_example.read_text(encoding="utf-8")
    assert "GROQ_API_KEY=your_groq_api_key_here" in content
    assert "BAND_USER_API_KEY=your_band_user_api_key_here" in content
    assert "gsk_" not in content
