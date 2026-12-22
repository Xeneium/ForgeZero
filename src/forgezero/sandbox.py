"""Minimal fail-closed Docker sandbox controller for ForgeZero."""

import os
import re
import subprocess
import threading
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from forgezero.paths import WorkspaceBoundaryError, validate_task_workspace
from forgezero.sandbox_policy import (
    SandboxPolicy,
    validate_policy,
)

_SENSITIVE_ENV_SUBSTRINGS: tuple[str, ...] = (
    "KEY",
    "SECRET",
    "TOKEN",
    "PASSWORD",
    "CREDENTIAL",
    "AUTH",
)

_READ_CHUNK_BYTES = 4096
_SAFE_CONTAINER_NAME_RE = re.compile(r"^forgezero-(?:sbx|svc)-[a-zA-Z0-9_-]+$")
_BLOCKED_RUFF_PREFIXES = ("--config", "--stdin-filename")


class SandboxError(RuntimeError):
    """Base error for sandbox controller failures."""


class SandboxUnavailableError(SandboxError):
    """Raised when sandbox execution is disabled or Docker is unavailable."""


class SandboxPolicyViolationError(SandboxError):
    """Raised when an invocation violates sandbox policy."""


@dataclass(frozen=True, slots=True)
class SandboxExecutionResult:
    """Structured result of a sandboxed execution attempt."""

    exit_code: int | None
    stdout: str
    stderr: str
    truncated: bool
    timed_out: bool
    container_name: str
    command: tuple[str, ...]
    error: str | None = None
    cleanup_ok: bool = True


def _truncate_output(raw: bytes | str | None, limit: int) -> tuple[str, bool]:
    if raw is None:
        return "", False
    data = raw.encode("utf-8", errors="replace") if isinstance(raw, str) else raw
    if len(data) <= limit:
        return data.decode("utf-8", errors="replace"), False
    return data[:limit].decode("utf-8", errors="replace"), True


def _read_bounded_stream(stream: IO[bytes] | None, limit: int, out_buf: bytearray) -> bool:
    """Read *stream* up to *limit* bytes into *out_buf*, draining excess without storing it."""
    if stream is None:
        return False
    truncated = False
    try:
        while True:
            chunk = stream.read(_READ_CHUNK_BYTES)
            if not chunk:
                break
            remaining = limit - len(out_buf)
            if remaining > 0:
                out_buf.extend(chunk[:remaining])
            if len(chunk) > remaining:
                truncated = True
    finally:
        stream.close()
    return truncated


def _clean_host_env() -> dict[str, str]:
    """Minimal host environment for invoking the Docker CLI without leaking project secrets."""
    allowed = ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP")
    return {k: v for k in allowed if (v := os.environ.get(k)) is not None}


def _validate_container_env(env_vars: Mapping[str, str] | None) -> dict[str, str]:
    if not env_vars:
        return {}
    clean: dict[str, str] = {}
    for key, value in env_vars.items():
        upper = key.upper()
        if any(marker in upper for marker in _SENSITIVE_ENV_SUBSTRINGS):
            raise SandboxPolicyViolationError(
                f"Environment variable '{key}' is blocked by credential-isolation policy."
            )
        if "\x00" in key or "\x00" in value:
            raise SandboxPolicyViolationError("Environment variable contains NUL byte.")
        clean[key] = value
    return clean


_ALLOWED_PYTEST_EXACT_FLAGS = frozenset(
    {"-q", "-qq", "-v", "-vv", "-s", "-x", "--no-header", "--lf", "--ff", "--disable-warnings"}
)
_BLOCKED_PYTEST_PREFIXES = (
    "-c",
    "--override-ini",
    "--rootdir",
    "-p",
    "--confcutdir",
    "--basetemp",
    "--import-mode",
)
_ALLOWED_PYTEST_O_PREFIXES = ("pythonpath=", "cache_dir=")


def _validate_pytest_args(args: Sequence[str]) -> None:
    """Reject untrusted pytest flags while preserving trusted `-o pythonpath=.`."""
    idx = 0
    while idx < len(args):
        arg = args[idx]
        if any(
            arg == p or arg.startswith(p + "=") or (len(p) == 2 and arg.startswith(p))
            for p in _BLOCKED_PYTEST_PREFIXES
        ):
            raise SandboxPolicyViolationError(f"Blocked pytest option '{arg}'.")
        if arg == "-o":
            if idx + 1 >= len(args) or not args[idx + 1].startswith(_ALLOWED_PYTEST_O_PREFIXES):
                raise SandboxPolicyViolationError("Only allowlisted pytest -o options are allowed.")
            idx += 2
            continue
        if arg.startswith("-o"):
            val = arg[2:].lstrip("=")
            if not val.startswith(_ALLOWED_PYTEST_O_PREFIXES):
                raise SandboxPolicyViolationError(f"Blocked pytest -o option '{arg}'.")
            idx += 1
            continue
        if arg in {"-k", "--tb", "--maxfail", "--color"}:
            idx += 2
            continue
        if arg.startswith(("--tb=", "--maxfail=", "--color=")):
            idx += 1
            continue
        if arg.startswith("-"):
            if arg not in _ALLOWED_PYTEST_EXACT_FLAGS:
                raise SandboxPolicyViolationError(f"Unsupported pytest flag '{arg}'.")
        idx += 1


def _build_operation_argv(operation: str, args: Sequence[str], policy: SandboxPolicy) -> list[str]:
    if operation not in policy.allowed_operations:
        raise SandboxPolicyViolationError(f"Operation '{operation}' is not in allowed_operations.")

    for arg in args:
        if "\x00" in arg:
            raise SandboxPolicyViolationError("Operation argument contains NUL byte.")

    if operation == "python_version":
        return ["python3", "--version"]
    if operation == "pytest":
        _validate_pytest_args(args)
        return ["pytest", "--rootdir=/workspace", "-o", "cache_dir=/tmp/pytest_cache", *args]
    if operation == "ruff":
        effective = list(args) if args else ["check", "."]
        for rarg in effective:
            if any(rarg == p or rarg.startswith(p + "=") for p in _BLOCKED_RUFF_PREFIXES):
                raise SandboxPolicyViolationError(f"Blocked ruff option '{rarg}'.")
        subcmd = effective[0]
        has_cache_dir = any(a == "--cache-dir" or a.startswith("--cache-dir=") for a in effective)
        if subcmd in {"check", "format"} and not has_cache_dir:
            return ["ruff", subcmd, "--cache-dir=/tmp/ruff_cache", *effective[1:]]
        return ["ruff", *effective]
    raise SandboxPolicyViolationError(f"Unsupported operation '{operation}'.")


class SandboxController:
    """Fail-closed controller for CPU-only Linux container execution."""

    def __init__(
        self,
        project_root: str | Path,
        policy: SandboxPolicy | None = None,
        runner: Callable[..., subprocess.CompletedProcess[bytes]] | None = None,
        popen_factory: Callable[..., subprocess.Popen[bytes]] | None = None,
    ) -> None:
        self.project_root = Path(project_root).resolve(strict=False)
        self.policy = policy if policy is not None else SandboxPolicy()
        validate_policy(self.policy)
        self._runner = runner if runner is not None else subprocess.run
        self._popen_factory = popen_factory if popen_factory is not None else subprocess.Popen

    def check_docker_available(self) -> tuple[bool, str]:
        """Check whether Docker CLI and a Linux container daemon are accessible."""
        try:
            proc = self._runner(
                ["docker", "info", "--format", "{{.OSType}}"],
                capture_output=True,
                timeout=5.0,
                shell=False,
                env=_clean_host_env(),
            )
        except FileNotFoundError:
            return False, "Docker CLI executable not found."
        except subprocess.TimeoutExpired:
            return False, "Docker daemon check timed out."
        except OSError as exc:
            return False, f"Failed to execute Docker CLI: {exc}"

        if proc.returncode != 0:
            err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
            return False, err or f"docker info exited with code {proc.returncode}."

        os_type = (proc.stdout or b"").decode("utf-8", errors="replace").strip().lower()
        if os_type != "linux":
            return False, f"Docker daemon OSType must be 'linux', got '{os_type or 'unknown'}'."
        return True, "ok"

    def build_command(
        self,
        task_workspace: str | Path,
        operation: str,
        args: Sequence[str] = (),
        env_vars: Mapping[str, str] | None = None,
    ) -> tuple[list[str], str]:
        """Build a policy-enforced `docker run` argument array mounting only *task_workspace*."""
        validate_policy(self.policy)
        try:
            resolved_workspace = validate_task_workspace(task_workspace, self.project_root)
        except WorkspaceBoundaryError as exc:
            raise SandboxPolicyViolationError(str(exc)) from exc

        op_argv = _build_operation_argv(operation, args, self.policy)
        safe_env = _validate_container_env(env_vars)
        container_name = f"forgezero-sbx-{uuid.uuid4().hex[:12]}"

        cmd: list[str] = [
            "docker",
            "run",
            "--rm",
            "--init",
            "--name",
            container_name,
            f"--platform={self.policy.platform}",
            f"--network={self.policy.network_mode}",
            "--read-only",
            "--tmpfs",
            f"/tmp:rw,noexec,nosuid,nodev,size={self.policy.tmpfs_size_mb}m",  # noqa: S108
            "--user",
            self.policy.user,
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            f"--cpus={self.policy.cpus}",
            f"--memory={self.policy.memory_mb}m",
            f"--memory-swap={self.policy.memory_mb}m",
            f"--pids-limit={self.policy.pids_limit}",
            "--workdir=/workspace",
            "-v",
            f"{resolved_workspace}:/workspace:rw",
        ]

        base_env = {
            "HOME": "/tmp",  # noqa: S108
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1",
        }
        for key, value in {**base_env, **safe_env}.items():
            cmd.extend(["-e", f"{key}={value}"])

        cmd.append(self.policy.image)
        cmd.extend(op_argv)
        return cmd, container_name

    def _cleanup_container(self, container_name: str) -> bool:
        if not _SAFE_CONTAINER_NAME_RE.fullmatch(container_name):
            return False
        try:
            proc = self._runner(
                ["docker", "rm", "-f", container_name],
                capture_output=True,
                timeout=5.0,
                shell=False,
                env=_clean_host_env(),
            )
            return proc.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    def _run_bounded_popen(self, cmd: list[str], container_name: str) -> SandboxExecutionResult:
        """Execute *cmd* via Popen while bounding stdout/stderr memory in-flight."""
        proc = self._popen_factory(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            env=_clean_host_env(),
        )
        out_buf = bytearray()
        err_buf = bytearray()
        out_trunc = [False]
        err_trunc = [False]

        def _read_out() -> None:
            out_trunc[0] = _read_bounded_stream(proc.stdout, self.policy.max_output_bytes, out_buf)

        def _read_err() -> None:
            err_trunc[0] = _read_bounded_stream(proc.stderr, self.policy.max_output_bytes, err_buf)

        t_out = threading.Thread(target=_read_out, daemon=True)
        t_err = threading.Thread(target=_read_err, daemon=True)
        t_out.start()
        t_err.start()

        try:
            exit_code = proc.wait(timeout=self.policy.timeout_seconds)
        except subprocess.TimeoutExpired:
            proc.kill()
            cleanup_ok = self._cleanup_container(container_name)
            t_out.join(timeout=1.0)
            t_err.join(timeout=1.0)
            return SandboxExecutionResult(
                exit_code=None,
                stdout=bytes(out_buf).decode("utf-8", errors="replace"),
                stderr=bytes(err_buf).decode("utf-8", errors="replace"),
                truncated=out_trunc[0] or err_trunc[0],
                timed_out=True,
                container_name=container_name,
                command=tuple(cmd),
                error=f"Execution timed out after {self.policy.timeout_seconds}s.",
                cleanup_ok=cleanup_ok,
            )
        except KeyboardInterrupt:
            proc.kill()
            self._cleanup_container(container_name)
            raise

        t_out.join(timeout=1.0)
        t_err.join(timeout=1.0)
        return SandboxExecutionResult(
            exit_code=exit_code,
            stdout=bytes(out_buf).decode("utf-8", errors="replace"),
            stderr=bytes(err_buf).decode("utf-8", errors="replace"),
            truncated=out_trunc[0] or err_trunc[0],
            timed_out=False,
            container_name=container_name,
            command=tuple(cmd),
            error=None if exit_code == 0 else f"Container exited with code {exit_code}.",
            cleanup_ok=True,
        )

    def run(
        self,
        task_workspace: str | Path,
        operation: str,
        args: Sequence[str] = (),
        env_vars: Mapping[str, str] | None = None,
    ) -> SandboxExecutionResult:
        """Execute an allowlisted operation inside the fail-closed sandbox."""
        if not self.policy.allow_execution:
            raise SandboxUnavailableError(
                "Sandbox execution is disabled by policy (allow_execution=False)."
            )

        available, reason = self.check_docker_available()
        if not available:
            raise SandboxUnavailableError(f"Docker sandbox unavailable: {reason}")

        cmd, container_name = self.build_command(
            task_workspace=task_workspace,
            operation=operation,
            args=args,
            env_vars=env_vars,
        )

        try:
            if self._runner is subprocess.run or self._popen_factory is not subprocess.Popen:
                return self._run_bounded_popen(cmd, container_name)

            try:
                proc = self._runner(
                    cmd,
                    capture_output=True,
                    timeout=self.policy.timeout_seconds,
                    shell=False,
                    env=_clean_host_env(),
                )
            except KeyboardInterrupt:
                self._cleanup_container(container_name)
                raise
        except subprocess.TimeoutExpired as exc:
            cleanup_ok = self._cleanup_container(container_name)
            stdout, out_trunc = _truncate_output(exc.stdout, self.policy.max_output_bytes)
            stderr, err_trunc = _truncate_output(exc.stderr, self.policy.max_output_bytes)
            return SandboxExecutionResult(
                exit_code=None,
                stdout=stdout,
                stderr=stderr,
                truncated=out_trunc or err_trunc,
                timed_out=True,
                container_name=container_name,
                command=tuple(cmd),
                error=f"Execution timed out after {self.policy.timeout_seconds}s.",
                cleanup_ok=cleanup_ok,
            )
        except OSError as exc:
            cleanup_ok = self._cleanup_container(container_name)
            return SandboxExecutionResult(
                exit_code=None,
                stdout="",
                stderr="",
                truncated=False,
                timed_out=False,
                container_name=container_name,
                command=tuple(cmd),
                error=f"Container startup failed: {exc}",
                cleanup_ok=cleanup_ok,
            )

        stdout, out_trunc = _truncate_output(proc.stdout, self.policy.max_output_bytes)
        stderr, err_trunc = _truncate_output(proc.stderr, self.policy.max_output_bytes)
        return SandboxExecutionResult(
            exit_code=proc.returncode,
            stdout=stdout,
            stderr=stderr,
            truncated=out_trunc or err_trunc,
            timed_out=False,
            container_name=container_name,
            command=tuple(cmd),
            error=None
            if proc.returncode == 0
            else f"Container exited with code {proc.returncode}.",
            cleanup_ok=True,
        )
