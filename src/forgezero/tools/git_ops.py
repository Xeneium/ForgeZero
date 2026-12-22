"""Safe, workspace-confined Git tools and exact-commit snapshot export."""

import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import IO

from forgezero.inference.errors import sanitize_error_message
from forgezero.paths import (
    WorkspaceBoundaryError,
    resolve_workspace_path,
    validate_task_workspace,
)
from forgezero.tools.repo_map import truncate_tool_output
from forgezero.tools.workspace import is_blocked_relative_path

_GIT_REF_RE = re.compile(r"^(?:HEAD|[0-9a-fA-F]{7,40})$")
_ALLOWED_HOST_ENV_KEYS = ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP")
_IGNORED_CACHE_SEGMENTS = frozenset({"__pycache__", ".pytest_cache", ".ruff_cache", ".venv"})
_ARCHIVE_CHUNK_BYTES = 65_536


class _ArchiveLimitError(ValueError):
    """Raised when a streamed Git archive violates size, count, path, or timeout bounds."""


class _BoundedArchiveReader:
    """File-like streaming reader capping total bytes read and enforcing a wall deadline."""

    def __init__(self, stream: IO[bytes], *, max_bytes: int, deadline: float) -> None:
        self._stream = stream
        self._max_bytes = max_bytes
        self._deadline = deadline
        self.bytes_read = 0

    def read(self, size: int = -1) -> bytes:
        if time.monotonic() > self._deadline:
            raise _ArchiveLimitError("Git archive streaming timed out.")
        if size is None or size < 0:
            to_read = min(_ARCHIVE_CHUNK_BYTES, self._max_bytes - self.bytes_read + 1)
        else:
            to_read = min(size, self._max_bytes - self.bytes_read + 1)
        if to_read <= 0:
            raise _ArchiveLimitError(f"Git archive exceeds max_archive_bytes ({self._max_bytes}).")
        chunk = self._stream.read(to_read)
        if not chunk:
            return b""
        self.bytes_read += len(chunk)
        if self.bytes_read > self._max_bytes:
            raise _ArchiveLimitError(f"Git archive exceeds max_archive_bytes ({self._max_bytes}).")
        return chunk


def _drain_bounded_stderr(stream: IO[bytes] | None, limit: int, out_buf: bytearray) -> None:
    if stream is None:
        return
    try:
        while True:
            chunk = stream.read(4096)
            if not chunk:
                break
            remaining = limit - len(out_buf)
            if remaining > 0:
                out_buf.extend(chunk[:remaining])
    finally:
        stream.close()


def _is_link_or_junction(path: Path) -> bool:
    is_junction = getattr(os.path, "isjunction", None)
    return path.is_symlink() or (is_junction is not None and is_junction(path))


def _validate_archive_member_name(name: str) -> str:
    if not name or "\x00" in name:
        raise _ArchiveLimitError(f"Unsafe tar member rejected: '{name}'.")
    if name.startswith(("/", "\\")):
        raise _ArchiveLimitError(f"Unsafe tar member rejected: '{name}'.")
    win_path = PureWindowsPath(name)
    posix_path = PurePosixPath(name.replace("\\", "/"))
    if win_path.is_absolute() or win_path.drive or posix_path.is_absolute():
        raise _ArchiveLimitError(f"Unsafe tar member rejected: '{name}'.")
    parts = [p for p in re.split(r"[/\\]+", name) if p and p != "."]
    if any(part == ".." or ":" in part for part in parts):
        raise _ArchiveLimitError(f"Unsafe tar member rejected: '{name}'.")
    return "/".join(parts)


def _is_ignorable_cache_path(rel_path: str) -> bool:
    parts = [p for p in Path(rel_path.replace("\\", "/")).parts if p not in {".", ""}]
    return any(part in _IGNORED_CACHE_SEGMENTS for part in parts)


def _scrubbed_git_env() -> dict[str, str]:
    """Minimal host env for git CLI without leaking API keys, tokens, or GPU vars."""
    env = {k: v for k in _ALLOWED_HOST_ENV_KEYS if (v := os.environ.get(k)) is not None}
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _safe_git_config_args() -> tuple[str, ...]:
    """Disable hooks, fsmonitor, file-protocol clones, and symlink checkout in untrusted repos."""
    return (
        "-c",
        f"core.hooksPath={os.devnull}",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "protocol.file.allow=never",
        "-c",
        "core.symlinks=false",
    )


def _decode_bounded(raw: bytes, limit: int) -> tuple[str, bool]:
    if len(raw) <= limit:
        return raw.decode("utf-8", errors="replace"), False
    return raw[:limit].decode("utf-8", errors="replace"), True


class GitTools:
    """Bounded, shell=False Git operations scoped to a single task workspace."""

    def __init__(
        self,
        task_workspace: str | Path,
        *,
        workspace_root: str | Path | None = None,
        max_output_bytes: int = 65_536,
        timeout_seconds: float = 20.0,
        max_archive_bytes: int = 50_000_000,
        max_member_bytes: int = 10_000_000,
        max_extracted_bytes: int = 50_000_000,
        max_archive_files: int = 1_000,
        min_free_disk_bytes: int = 16 * 1024 * 1024,
        popen_factory: Callable[..., subprocess.Popen[bytes]] = subprocess.Popen,
    ) -> None:
        self.workspace_root = (
            Path(workspace_root).resolve(strict=False)
            if workspace_root is not None
            else Path.cwd().resolve(strict=False)
        )
        self.task_workspace = validate_task_workspace(task_workspace, self.workspace_root)
        self.max_output_bytes = max_output_bytes
        self.timeout_seconds = timeout_seconds
        self.max_archive_bytes = max_archive_bytes
        self.max_member_bytes = max_member_bytes
        self.max_extracted_bytes = max_extracted_bytes
        self.max_archive_files = max_archive_files
        self.min_free_disk_bytes = min_free_disk_bytes
        self._popen_factory = popen_factory

    def _run_git(self, args: list[str]) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            ["git", *_safe_git_config_args(), *args],
            cwd=self.task_workspace,
            capture_output=True,
            timeout=self.timeout_seconds,
            shell=False,
            env=_scrubbed_git_env(),
        )

    def _validate_ref(self, ref: str) -> str:
        if not _GIT_REF_RE.match(ref):
            raise ValueError(f"Invalid Git ref '{ref}'; expected HEAD or 7-40 hex SHA.")
        return ref

    def init_repo(self) -> dict[str, object]:
        """Initialize a local task Git repository with repo-local identity only."""
        proc = self._run_git(["init"])
        if proc.returncode != 0:
            err, _ = _decode_bounded(proc.stderr, self.max_output_bytes)
            return {"ok": False, "error": sanitize_error_message(err.strip())}
        self._run_git(["config", "--local", "user.name", "ForgeZero"])
        self._run_git(["config", "--local", "user.email", "forgezero@local"])
        return {"ok": True, "workspace": str(self.task_workspace)}

    def git_status(self) -> dict[str, object]:
        """Return porcelain-v1 working tree status."""
        proc = self._run_git(["status", "--porcelain=v1"])
        out, trunc = _decode_bounded(proc.stdout, self.max_output_bytes)
        if proc.returncode != 0:
            err, _ = _decode_bounded(proc.stderr, self.max_output_bytes)
            return {"ok": False, "error": sanitize_error_message(err.strip())}
        lines = [line for line in out.splitlines() if line.strip()]
        return {"ok": True, "clean": len(lines) == 0, "entries": lines, "truncated": trunc}

    def git_diff(
        self, ref: str = "HEAD", *, max_output_chars: int | None = None
    ) -> dict[str, object]:
        """Return bounded unified diff against *ref* (handles unborn HEAD cleanly)."""
        try:
            safe_ref = self._validate_ref(ref)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}

        if safe_ref == "HEAD":
            head_check = self._run_git(["rev-parse", "--verify", "HEAD"])
            if head_check.returncode != 0:
                proc = self._run_git(["diff", "--no-ext-diff"])
            else:
                proc = self._run_git(["diff", "--no-ext-diff", "HEAD"])
        else:
            proc = self._run_git(["diff", "--no-ext-diff", safe_ref])

        if proc.returncode != 0:
            err, _ = _decode_bounded(proc.stderr, self.max_output_bytes)
            return {"ok": False, "error": sanitize_error_message(err.strip())}
        out, trunc = _decode_bounded(proc.stdout, self.max_output_bytes)
        out, char_trunc = truncate_tool_output(out, max_output_chars)
        return {"ok": True, "ref": safe_ref, "diff": out, "truncated": trunc or char_trunc}

    def git_log(
        self, max_count: int = 10, *, max_output_chars: int | None = None
    ) -> dict[str, object]:
        """Return bounded recent commit summaries."""
        limit = max(1, min(max_count, 50))
        head_check = self._run_git(["rev-parse", "--verify", "HEAD"])
        if head_check.returncode != 0:
            return {"ok": True, "commits": []}

        proc = self._run_git(["log", f"-n{limit}", "--format=%H|%s"])
        if proc.returncode != 0:
            err, _ = _decode_bounded(proc.stderr, self.max_output_bytes)
            return {"ok": False, "error": sanitize_error_message(err.strip())}
        out, _ = _decode_bounded(proc.stdout, self.max_output_bytes)
        out, _ = truncate_tool_output(out, max_output_chars)
        commits = []
        for line in out.splitlines():
            if "|" in line:
                sha, subject = line.split("|", 1)
                commits.append({"sha": sha, "subject": subject})
        return {"ok": True, "commits": commits}

    def git_show_commit(
        self, commit_sha: str, *, max_output_chars: int | None = None
    ) -> dict[str, object]:
        """Return bounded commit summary and patch for *commit_sha*."""
        try:
            safe_sha = self._validate_ref(commit_sha)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}

        proc = self._run_git(["show", "--no-ext-diff", "--stat", "--patch", safe_sha])
        if proc.returncode != 0:
            err, _ = _decode_bounded(proc.stderr, self.max_output_bytes)
            return {"ok": False, "error": sanitize_error_message(err.strip())}
        out, trunc = _decode_bounded(proc.stdout, self.max_output_bytes)
        out, char_trunc = truncate_tool_output(out, max_output_chars)
        return {"ok": True, "commit_sha": safe_sha, "output": out, "truncated": trunc or char_trunc}

    def git_commit(self, message: str, paths: list[str] | None = None) -> dict[str, object]:
        """Stage safe task files and create a commit with *message*."""
        cleaned_msg = message.replace("\x00", "").strip()
        if not cleaned_msg:
            return {"ok": False, "error": "Commit message must not be empty."}

        rel_paths: list[str] = []
        if paths is not None:
            for p in paths:
                if is_blocked_relative_path(p) or Path(p).is_absolute():
                    return {"ok": False, "error": f"Blocked or invalid commit path '{p}'."}
                try:
                    resolved = resolve_workspace_path(p, self.task_workspace)
                except WorkspaceBoundaryError as exc:
                    return {"ok": False, "error": str(exc)}
                rel_paths.append(resolved.relative_to(self.task_workspace).as_posix())
            add_proc = self._run_git(["add", "--", *rel_paths])
        else:
            # Stage only non-blocked files
            st = self.git_status()
            if not st.get("ok"):
                return st
            for entry in st.get("entries", []):  # type: ignore[union-attr]
                candidate = str(entry)[3:].strip()
                if " -> " in candidate:
                    candidate = candidate.split(" -> ", 1)[1].strip()
                if _is_ignorable_cache_path(candidate):
                    continue
                if is_blocked_relative_path(candidate):
                    return {
                        "ok": False,
                        "error": f"Refusing to commit blocked secret/internal file '{candidate}'.",
                    }
                rel_paths.append(candidate)
            if not rel_paths:
                return {"ok": False, "error": "No changes to commit."}
            add_proc = self._run_git(["add", "--", *rel_paths])

        if add_proc.returncode != 0:
            err, _ = _decode_bounded(add_proc.stderr, self.max_output_bytes)
            return {"ok": False, "error": sanitize_error_message(err.strip())}

        # Verify no blocked file is staged
        staged = self._run_git(["diff", "--cached", "--name-only"])
        staged_files = [
            f.strip()
            for f in staged.stdout.decode("utf-8", errors="replace").splitlines()
            if f.strip()
        ]
        for f in staged_files:
            if is_blocked_relative_path(f):
                self._run_git(["reset", "HEAD", "--", f])
                return {"ok": False, "error": f"Blocked file '{f}' cannot be committed."}

        commit_proc = self._run_git(["commit", "-m", cleaned_msg])
        if commit_proc.returncode != 0:
            err, _ = _decode_bounded(commit_proc.stderr, self.max_output_bytes)
            return {"ok": False, "error": sanitize_error_message(err.strip())}

        sha_proc = self._run_git(["rev-parse", "HEAD"])
        sha = sha_proc.stdout.decode("utf-8", errors="replace").strip()
        return {"ok": True, "commit_sha": sha, "message": cleaned_msg, "files": staged_files}

    def export_commit_snapshot(self, commit_sha: str, target_dir: str | Path) -> dict[str, object]:
        """Stream an exact committed snapshot into *target_dir* with strict bounds and cleanup."""
        try:
            safe_sha = self._validate_ref(commit_sha)
            dest = resolve_workspace_path(target_dir, self.workspace_root)
        except (ValueError, WorkspaceBoundaryError) as exc:
            return {"ok": False, "error": str(exc)}

        if dest == self.task_workspace or dest.is_relative_to(self.task_workspace):
            return {
                "ok": False,
                "error": "Snapshot target_dir must be distinct from task_workspace.",
            }
        if _is_link_or_junction(dest):
            return {"ok": False, "error": "Snapshot target_dir cannot be a symlink or junction."}
        if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
            return {
                "ok": False,
                "error": "Snapshot target_dir must not already exist with contents.",
            }

        dest_parent = resolve_workspace_path(dest.parent, self.workspace_root)
        dest_parent.mkdir(parents=True, exist_ok=True)
        try:
            free_bytes = shutil.disk_usage(dest_parent).free
        except OSError as exc:
            return {"ok": False, "error": f"Unable to check available disk space: {exc}"}
        if free_bytes < self.min_free_disk_bytes:
            return {
                "ok": False,
                "error": (
                    f"Insufficient free disk space for snapshot extraction "
                    f"({free_bytes} < {self.min_free_disk_bytes} bytes)."
                ),
            }

        stage_dir = Path(tempfile.mkdtemp(prefix=".snapshot_stage_", dir=str(dest_parent)))
        deadline = time.monotonic() + self.timeout_seconds
        timed_out = False
        err_buf = bytearray()
        proc: subprocess.Popen[bytes] | None = None
        stderr_thread: threading.Thread | None = None
        watchdog: threading.Timer | None = None
        file_count = 0
        entry_count = 0
        total_extracted = 0
        seen_files: set[str] = set()
        committed = False

        def _on_timeout() -> None:
            nonlocal timed_out
            timed_out = True
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass

        try:
            proc = self._popen_factory(
                ["git", *_safe_git_config_args(), "archive", "--format=tar", safe_sha],
                cwd=self.task_workspace,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
                env=_scrubbed_git_env(),
            )
            watchdog = threading.Timer(self.timeout_seconds, _on_timeout)
            watchdog.daemon = True
            watchdog.start()

            stderr_thread = threading.Thread(
                target=_drain_bounded_stderr,
                args=(proc.stderr, self.max_output_bytes, err_buf),
                daemon=True,
            )
            stderr_thread.start()

            if proc.stdout is None:
                return {"ok": False, "error": "git archive did not provide stdout pipe."}

            bounded_reader = _BoundedArchiveReader(
                proc.stdout,
                max_bytes=self.max_archive_bytes,
                deadline=deadline,
            )

            with tarfile.open(fileobj=bounded_reader, mode="r|") as tf:  # type: ignore[arg-type]
                for member in tf:
                    if timed_out or time.monotonic() > deadline:
                        raise _ArchiveLimitError("Git archive extraction timed out.")
                    entry_count += 1
                    if entry_count > self.max_archive_files * 2:
                        raise _ArchiveLimitError("Archive exceeds maximum entry count.")

                    normalized = _validate_archive_member_name(member.name)
                    if not (member.isdir() or member.isreg()):
                        raise _ArchiveLimitError(f"Unsafe tar member rejected: '{member.name}'.")
                    if not normalized:
                        continue
                    if is_blocked_relative_path(normalized):
                        raise _ArchiveLimitError(
                            f"Blocked secret/internal path in archive: '{member.name}'."
                        )
                    out_path = resolve_workspace_path(normalized, stage_dir)
                    if _is_link_or_junction(out_path):
                        raise _ArchiveLimitError(f"Unsafe tar member rejected: '{member.name}'.")

                    if member.isdir():
                        out_path.mkdir(parents=True, exist_ok=True)
                        continue

                    if member.size < 0 or member.size > self.max_member_bytes:
                        raise _ArchiveLimitError(
                            f"Archive member '{member.name}' exceeds max_member_bytes "
                            f"({self.max_member_bytes})."
                        )
                    norm_key = normalized.lower() if os.name == "nt" else normalized
                    if norm_key in seen_files:
                        raise _ArchiveLimitError(
                            f"Duplicate archive member rejected: '{member.name}'."
                        )
                    seen_files.add(norm_key)

                    file_count += 1
                    if file_count > self.max_archive_files:
                        raise _ArchiveLimitError(
                            f"Archive exceeds max_archive_files ({self.max_archive_files})."
                        )
                    if total_extracted + member.size > self.max_extracted_bytes:
                        raise _ArchiveLimitError(
                            f"Archive exceeds max_extracted_bytes ({self.max_extracted_bytes})."
                        )

                    extracted = tf.extractfile(member)
                    if extracted is None:
                        raise _ArchiveLimitError(
                            f"Malformed archive member has no data: '{member.name}'."
                        )

                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    written = 0
                    header_prefix = b""
                    with out_path.open("wb") as out_fh:
                        while True:
                            if timed_out or time.monotonic() > deadline:
                                raise _ArchiveLimitError("Git archive extraction timed out.")
                            chunk = extracted.read(_ARCHIVE_CHUNK_BYTES)
                            if not chunk:
                                break
                            written += len(chunk)
                            total_extracted += len(chunk)
                            if written > member.size or written > self.max_member_bytes:
                                raise _ArchiveLimitError(
                                    f"Archive member '{member.name}' exceeds size limit."
                                )
                            if total_extracted > self.max_extracted_bytes:
                                raise _ArchiveLimitError(
                                    f"Archive exceeds max_extracted_bytes "
                                    f"({self.max_extracted_bytes})."
                                )
                            if len(header_prefix) < 2:
                                header_prefix += chunk[: 2 - len(header_prefix)]
                            out_fh.write(chunk)
                    if written != member.size:
                        raise _ArchiveLimitError(
                            f"Malformed archive member truncated: '{member.name}'."
                        )
                    mode = 0o755 if header_prefix.startswith(b"#!") else 0o644
                    try:
                        os.chmod(out_path, mode)
                    except OSError:
                        pass

            # Drain remaining archive padding/EOF within max_archive_bytes and deadline
            while bounded_reader.read(_ARCHIVE_CHUNK_BYTES):
                pass
            remaining_timeout = max(0.1, deadline - time.monotonic())
            rc = proc.wait(timeout=remaining_timeout)
            if timed_out:
                return {"ok": False, "error": "Git archive extraction timed out."}
            if rc != 0:
                if stderr_thread is not None:
                    stderr_thread.join(timeout=1.0)
                err = bytes(err_buf).decode("utf-8", errors="replace").strip()
                return {
                    "ok": False,
                    "error": sanitize_error_message(err or f"git archive exited with {rc}."),
                }

            if dest.exists():
                if any(dest.iterdir()):
                    return {
                        "ok": False,
                        "error": "Snapshot target_dir became non-empty during extraction.",
                    }
                dest.rmdir()
            stage_dir.rename(dest)
            committed = True
            return {
                "ok": True,
                "commit_sha": safe_sha,
                "snapshot_dir": str(dest),
                "file_count": file_count,
            }
        except (_ArchiveLimitError, tarfile.TarError, EOFError, WorkspaceBoundaryError) as exc:
            return {"ok": False, "error": sanitize_error_message(str(exc))}
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "Git archive extraction timed out."}
        except OSError as exc:
            return {"ok": False, "error": sanitize_error_message(str(exc))}
        finally:
            if watchdog is not None:
                watchdog.cancel()
            if proc is not None:
                if proc.poll() is None:
                    try:
                        proc.kill()
                        proc.wait(timeout=2.0)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                if proc.stdout is not None:
                    try:
                        proc.stdout.close()
                    except OSError:
                        pass
            if stderr_thread is not None:
                stderr_thread.join(timeout=1.0)
            if not committed and stage_dir.exists():
                shutil.rmtree(stage_dir, ignore_errors=True)
