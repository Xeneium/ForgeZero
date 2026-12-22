"""Deterministic stdlib AST repo-map generator and TPM-safe tool output truncation."""

from __future__ import annotations

import ast
import os
import subprocess
from pathlib import Path

from forgezero.tools.workspace import is_blocked_relative_path

_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        ".forgezero",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".sentinel_tests",
        ".uv_cache",
        ".pytest_tmp",
        "node_modules",
    }
)
_ALLOWED_GIT_ENV_KEYS = ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP")


def default_tpm_safe_tool_caps() -> dict[str, int]:
    """Return conservative character caps suited for Groq Free Plan (8K TPM)."""
    return {
        "read_file": 6000,
        "git_diff": 4000,
        "git_log": 3000,
        "git_show_commit": 4000,
        "pytest": 4000,
        "ruff": 3000,
    }


def truncate_tool_output(
    text: str,
    max_chars: int | None,
    *,
    preserve_tail: bool = False,
) -> tuple[str, bool]:
    """Bound *text* to *max_chars* with an explicit marker; optionally keep failure tail."""
    if max_chars is None or max_chars < 1 or len(text) <= max_chars:
        return text, False
    omitted = len(text) - max_chars
    if preserve_tail:
        marker = f"[... truncated {omitted} leading chars ...]\n"
        keep = max(0, max_chars - len(marker))
        if keep == 0:
            return marker[:max_chars], True
        return marker + text[-keep:], True
    marker = f"\n[... truncated {omitted} chars ...]"
    keep = max(0, max_chars - len(marker))
    if keep == 0:
        return marker[:max_chars], True
    return text[:keep] + marker, True


def _read_git_head_short(workspace_root: Path) -> str | None:
    if not (workspace_root / ".git").exists():
        return None
    env = {k: v for k in _ALLOWED_GIT_ENV_KEYS if (v := os.environ.get(k)) is not None}
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        proc = subprocess.run(
            [
                "git",
                "-c",
                f"core.hooksPath={os.devnull}",
                "-c",
                "core.fsmonitor=false",
                "-c",
                "protocol.file.allow=never",
                "-c",
                "core.symlinks=false",
                "rev-parse",
                "--short",
                "HEAD",
            ],
            cwd=workspace_root,
            capture_output=True,
            timeout=5.0,
            shell=False,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    sha = (proc.stdout or b"").decode("utf-8", errors="replace").strip()
    return sha or None


def _format_args(args: ast.arguments) -> str:
    names: list[str] = [a.arg for a in args.posonlyargs]
    if args.posonlyargs:
        names.append("/")
    names.extend(a.arg for a in args.args)
    if args.vararg:
        names.append(f"*{args.vararg.arg}")
    elif args.kwonlyargs:
        names.append("*")
    names.extend(a.arg for a in args.kwonlyargs)
    if args.kwarg:
        names.append(f"**{args.kwarg.arg}")
    return ", ".join(names)


def _summarize_python_file(path: Path) -> list[str]:
    try:
        source = path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(source, filename=path.name)
    except SyntaxError:
        return ["  (syntax error)"]
    except OSError:
        return ["  (unreadable)"]

    lines: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            lines.append(f"  class {node.name}")
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    prefix = "async def" if isinstance(child, ast.AsyncFunctionDef) else "def"
                    lines.append(f"    {prefix} {child.name}({_format_args(child.args)})")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
            lines.append(f"  {prefix} {node.name}({_format_args(node.args)})")
    return lines


def build_repo_map(
    workspace_root: Path,
    *,
    max_chars: int = 4000,
    max_files: int = 80,
    include_git_head: bool = True,
) -> str:
    """Build a compact, deterministic AST summary of *workspace_root* for LLM context."""
    root = workspace_root.resolve(strict=True)
    header_lines: list[str] = []
    if include_git_head:
        head_sha = _read_git_head_short(root)
        if head_sha:
            header_lines.append(f"HEAD: {head_sha}")

    collected: list[Path] = []
    for current_root, dir_names, file_names in os.walk(root):
        dir_names[:] = sorted(d for d in dir_names if d not in _SKIP_DIRS)
        cur_path = Path(current_root)
        for fname in sorted(file_names):
            fpath = cur_path / fname
            if fpath.is_symlink():
                continue
            rel = fpath.relative_to(root)
            if is_blocked_relative_path(rel):
                continue
            collected.append(fpath)

    collected.sort(key=lambda p: p.relative_to(root).as_posix())
    entries_limit = max(1, max_files)
    body_lines: list[str] = list(header_lines)
    for fpath in collected[:entries_limit]:
        rel_posix = fpath.relative_to(root).as_posix()
        body_lines.append(rel_posix)
        if fpath.suffix == ".py":
            body_lines.extend(_summarize_python_file(fpath))

    if len(collected) > entries_limit:
        body_lines.append(f"[... {len(collected) - entries_limit} more file(s) omitted ...]")

    rendered = "\n".join(body_lines)
    marker = "\n[... repo map truncated ...]"
    if len(rendered) <= max_chars:
        return rendered
    keep = max(0, max_chars - len(marker))
    if keep == 0:
        return marker[:max_chars]
    return rendered[:keep] + marker
