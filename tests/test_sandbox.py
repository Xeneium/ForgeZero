"""Unit tests for Phase 1 CPU-only sandbox policy, path hardening, and controller."""

import shutil
import subprocess
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from forgezero import (
    MountSpec,
    SandboxConfigError,
    SandboxController,
    SandboxPolicy,
    SandboxPolicyViolationError,
    SandboxUnavailableError,
    WorkspaceBoundaryError,
    resolve_workspace_path,
    validate_task_workspace,
)
from forgezero.sandbox_policy import validate_mount, validate_policy


@pytest.fixture()
def ws_tmp() -> Iterator[Path]:
    """Create a temporary directory strictly inside the project workspace."""
    base = Path.cwd().resolve() / "tmp" / f"test_{uuid.uuid4().hex[:8]}"
    base.mkdir(parents=True, exist_ok=True)
    try:
        yield base
    finally:
        shutil.rmtree(base, ignore_errors=True)


def test_default_policy_is_fail_closed() -> None:
    """Default policy disables execution and enforces all isolation controls."""
    policy = SandboxPolicy()
    validate_policy(policy)
    assert policy.allow_execution is False
    assert policy.cpu_only is True
    assert policy.network_mode == "none"
    assert policy.read_only_root is True
    assert policy.drop_all_capabilities is True
    assert policy.no_new_privileges is True


@pytest.mark.parametrize(
    "overrides",
    [
        {"cpu_only": False},
        {"network_mode": "bridge"},
        {"network_mode": "host"},
        {"read_only_root": False},
        {"user": "root"},
        {"user": "0:0"},
        {"drop_all_capabilities": False},
        {"no_new_privileges": False},
        {"platform": "windows/amd64"},
        {"cpus": 0.0},
        {"memory_mb": 16},
        {"pids_limit": 2},
        {"timeout_seconds": 0.5},
        {"max_output_bytes": 100},
        {"image": ""},
        {"image": "bad image"},
        {"image": "--privileged"},
        {"allowed_operations": ()},
    ],
)
def test_invalid_policy_raises_config_error(overrides: dict[str, object]) -> None:
    """Relaxing any mandatory control raises SandboxConfigError."""
    policy = SandboxPolicy(**overrides)  # type: ignore[arg-type]
    with pytest.raises(SandboxConfigError):
        validate_policy(policy)


def test_path_rejects_nul_bytes_and_protected_workspaces(ws_tmp: Path) -> None:
    """NUL bytes, project root, and protected directories are rejected."""
    with pytest.raises(WorkspaceBoundaryError):
        resolve_workspace_path("bad\x00path", ws_tmp)

    with pytest.raises(WorkspaceBoundaryError):
        validate_task_workspace(ws_tmp, ws_tmp)

    git_dir = ws_tmp / ".git"
    git_dir.mkdir()
    with pytest.raises(WorkspaceBoundaryError):
        validate_task_workspace(git_dir, ws_tmp)


def test_symlink_escape_is_blocked(ws_tmp: Path) -> None:
    """Symlinks pointing outside the workspace root are rejected."""
    project_root = ws_tmp / "project"
    outside_dir = ws_tmp / "outside"
    project_root.mkdir()
    outside_dir.mkdir()
    escape_link = project_root / "escape"

    try:
        escape_link.symlink_to(outside_dir, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"OS permissions prevent symlink creation in this environment: {exc}")

    with pytest.raises(WorkspaceBoundaryError):
        resolve_workspace_path("escape/secret.txt", project_root)

    with pytest.raises(WorkspaceBoundaryError):
        validate_task_workspace(escape_link, project_root)


@pytest.mark.skipif(
    __import__("sys").platform != "win32",
    reason="Windows NTFS junction test applies only on Windows.",
)
def test_windows_junction_escape_is_blocked(ws_tmp: Path) -> None:
    """Windows NTFS junctions pointing outside the task workspace are rejected."""
    project_root = ws_tmp / "project"
    forbidden_dir = ws_tmp / "forbidden_dir"
    project_root.mkdir()
    forbidden_dir.mkdir()
    (forbidden_dir / "secret.txt").write_text("do_not_read", encoding="utf-8")
    junction = project_root / "escape_junction"

    try:
        import _winapi

        _winapi.CreateJunction(str(forbidden_dir), str(junction))
    except Exception:
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junction), str(forbidden_dir)],
            capture_output=True,
            text=True,
            shell=False,
        )
        if proc.returncode != 0:
            pytest.skip(f"Unable to create NTFS junction: {proc.stderr.strip()}")

    try:
        with pytest.raises(WorkspaceBoundaryError):
            resolve_workspace_path("escape_junction/secret.txt", project_root)
        with pytest.raises(WorkspaceBoundaryError):
            validate_task_workspace(junction, project_root)
    finally:
        if junction.exists():
            subprocess.run(
                ["cmd", "/c", "rmdir", str(junction)],
                capture_output=True,
                shell=False,
            )


@pytest.mark.parametrize(
    "host_path",
    [
        "/var/run/docker.sock",
        "//./pipe/docker_engine",
        ".env",
        ".env.local",
        ".git",
        ".venv",
        "~/.ssh",
        "../outside",
    ],
)
def test_forbidden_mounts_rejected(ws_tmp: Path, host_path: str) -> None:
    """Docker socket, credentials, git metadata, and external mounts are rejected."""
    mount = MountSpec(host_path=host_path, container_path="/mnt/data", read_only=True)
    with pytest.raises(SandboxConfigError):
        validate_mount(mount, str(ws_tmp))


def test_build_command_enforces_isolation_flags(ws_tmp: Path) -> None:
    """Constructed docker run invocation enforces CPU-only, no-network, non-root, and limits."""
    task_ws = ws_tmp / "task_1"
    task_ws.mkdir()
    controller = SandboxController(ws_tmp)

    cmd, container_name = controller.build_command(
        task_workspace=task_ws,
        operation="pytest",
        args=("-q",),
    )

    assert container_name.startswith("forgezero-sbx-")
    assert cmd[:4] == ["docker", "run", "--rm", "--init"]
    assert "--network=none" in cmd
    assert "--read-only" in cmd
    assert "--cap-drop=ALL" in cmd
    assert "--security-opt=no-new-privileges:true" in cmd
    assert "--user" in cmd and "65532:65532" in cmd
    assert "--cpus=1.0" in cmd
    assert "--memory=512m" in cmd
    assert "--memory-swap=512m" in cmd
    assert "--pids-limit=64" in cmd
    assert not any(
        flag.startswith("--gpus") or flag == "--device" or flag == "--privileged" for flag in cmd
    )
    assert cmd[-6:] == [
        "forgezero-sandbox:phase1",
        "pytest",
        "--rootdir=/workspace",
        "-o",
        "cache_dir=/tmp/pytest_cache",
        "-q",
    ]
    assert cmd.count("-v") == 1


def test_unsupported_operation_and_secret_env_rejected(ws_tmp: Path) -> None:
    """Unallowlisted operations and secret-like env vars fail closed."""
    task_ws = ws_tmp / "task_1"
    task_ws.mkdir()
    controller = SandboxController(ws_tmp)

    with pytest.raises(SandboxPolicyViolationError):
        controller.build_command(task_workspace=task_ws, operation="bash")

    with pytest.raises(SandboxPolicyViolationError):
        controller.build_command(
            task_workspace=task_ws,
            operation="python_version",
            env_vars={"GROQ_API_KEY": "placeholder"},
        )


def test_run_fails_closed_when_execution_disabled(ws_tmp: Path) -> None:
    """Default allow_execution=False refuses to invoke Docker."""
    task_ws = ws_tmp / "task_1"
    task_ws.mkdir()
    called = False

    def fake_runner(*args: object, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        nonlocal called
        called = True
        return subprocess.CompletedProcess(args=[], returncode=0, stdout=b"linux\n", stderr=b"")

    controller = SandboxController(ws_tmp, runner=fake_runner)
    with pytest.raises(SandboxUnavailableError, match="allow_execution=False"):
        controller.run(task_workspace=task_ws, operation="python_version")
    assert called is False


def test_missing_docker_cli_and_daemon_failure(ws_tmp: Path) -> None:
    """Missing Docker CLI or unreachable daemon fails closed."""
    task_ws = ws_tmp / "task_1"
    task_ws.mkdir()
    enabled = SandboxPolicy(allow_execution=True)

    def missing_cli(*args: object, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        raise FileNotFoundError("docker")

    c1 = SandboxController(ws_tmp, policy=enabled, runner=missing_cli)
    with pytest.raises(SandboxUnavailableError, match="not found"):
        c1.run(task_workspace=task_ws, operation="python_version")

    def denied_daemon(*args: object, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(
            args=[], returncode=1, stdout=b"", stderr=b"permission denied"
        )

    c2 = SandboxController(ws_tmp, policy=enabled, runner=denied_daemon)
    with pytest.raises(SandboxUnavailableError, match="permission denied"):
        c2.run(task_workspace=task_ws, operation="python_version")


def test_timeout_triggers_cleanup_and_truncation(
    ws_tmp: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Timeout cleans up the container, truncates output, and never leaks host secrets."""
    monkeypatch.setenv("GROQ_API_KEY", "fake_secret_value_should_not_leak")
    task_ws = ws_tmp / "task_1"
    task_ws.mkdir()
    policy = SandboxPolicy(allow_execution=True, timeout_seconds=2.0, max_output_bytes=1024)
    recorded_calls: list[tuple[list[str], dict[str, object]]] = []

    def fake_runner(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        recorded_calls.append((cmd, kwargs))
        assert kwargs.get("shell") is False
        passed_env = kwargs.get("env")
        assert isinstance(passed_env, dict)
        assert "GROQ_API_KEY" not in passed_env

        if cmd[:2] == ["docker", "info"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=b"linux\n", stderr=b"")
        if cmd[:2] == ["docker", "run"]:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=2.0, output=b"x" * 2048, stderr=b"err")
        if cmd[:3] == ["docker", "rm", "-f"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")
        raise AssertionError(f"Unexpected command: {cmd}")

    controller = SandboxController(ws_tmp, policy=policy, runner=fake_runner)
    result = controller.run(task_workspace=task_ws, operation="python_version")

    assert result.timed_out is True
    assert result.truncated is True
    assert len(result.stdout.encode("utf-8")) == 1024
    assert result.cleanup_ok is True
    assert result.exit_code is None
    assert any(call[0][:3] == ["docker", "rm", "-f"] for call in recorded_calls)


def test_startup_oserror_returns_structured_error(ws_tmp: Path) -> None:
    """OSError during docker run returns a structured failure without raising."""
    task_ws = ws_tmp / "task_1"
    task_ws.mkdir()
    policy = SandboxPolicy(allow_execution=True)

    def fake_runner(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if cmd[:2] == ["docker", "info"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=b"linux\n", stderr=b"")
        if cmd[:2] == ["docker", "run"]:
            raise OSError("spawn failed")
        if cmd[:3] == ["docker", "rm", "-f"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")
        raise AssertionError(f"Unexpected command: {cmd}")

    controller = SandboxController(ws_tmp, policy=policy, runner=fake_runner)
    result = controller.run(task_workspace=task_ws, operation="python_version")

    assert result.exit_code is None
    assert result.timed_out is False
    assert result.error is not None and "spawn failed" in result.error
    assert result.cleanup_ok is True


def test_bounded_popen_caps_output_in_flight_and_cleans_up_on_interrupt(ws_tmp: Path) -> None:
    """Popen streaming caps memory in-flight and cleans up container on KeyboardInterrupt."""
    import io

    task_ws = ws_tmp / "task_1"
    task_ws.mkdir()
    policy = SandboxPolicy(allow_execution=True, max_output_bytes=1024)

    class FakeProc:
        def __init__(self, stdout_data: bytes, interrupt: bool = False) -> None:
            self.stdout = io.BytesIO(stdout_data)
            self.stderr = io.BytesIO(b"")
            self._interrupt = interrupt
            self.killed = False

        def wait(self, timeout: float | None = None) -> int:
            if self._interrupt:
                raise KeyboardInterrupt()
            return 0

        def kill(self) -> None:
            self.killed = True

    cleanup_calls: list[list[str]] = []

    def fake_runner(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if cmd[:2] == ["docker", "info"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=b"linux\n", stderr=b"")
        if cmd[:3] == ["docker", "rm", "-f"]:
            cleanup_calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")
        raise AssertionError(f"Unexpected runner call: {cmd}")

    # 1. Oversized output is bounded in-flight
    c1 = SandboxController(
        ws_tmp,
        policy=policy,
        runner=fake_runner,
        popen_factory=lambda *a, **kw: FakeProc(b"A" * 10000),  # type: ignore[arg-type]
    )
    res = c1.run(task_workspace=task_ws, operation="python_version")
    assert res.exit_code == 0
    assert res.truncated is True
    assert len(res.stdout.encode("utf-8")) == 1024

    # 2. KeyboardInterrupt kills process and runs docker rm -f
    c2 = SandboxController(
        ws_tmp,
        policy=policy,
        runner=fake_runner,
        popen_factory=lambda *a, **kw: FakeProc(b"", interrupt=True),  # type: ignore[arg-type]
    )
    with pytest.raises(KeyboardInterrupt):
        c2.run(task_workspace=task_ws, operation="python_version")
    assert len(cleanup_calls) == 1


def test_ruff_cache_dir_placed_after_subcommand(ws_tmp: Path) -> None:
    """Ruff --cache-dir=/tmp/ruff_cache must appear after check/format, never before."""
    task_ws = ws_tmp / "task_ruff"
    task_ws.mkdir()
    ctrl = SandboxController(ws_tmp, policy=SandboxPolicy(allow_execution=True))

    cmd_check, _ = ctrl.build_command(task_ws, "ruff", ["check", "."])
    idx_ruff = cmd_check.index("ruff")
    assert cmd_check[idx_ruff : idx_ruff + 4] == [
        "ruff",
        "check",
        "--cache-dir=/tmp/ruff_cache",
        ".",
    ]

    cmd_fmt, _ = ctrl.build_command(task_ws, "ruff", ["format", "--check", "."])
    idx_fmt = cmd_fmt.index("ruff")
    assert cmd_fmt[idx_fmt : idx_fmt + 5] == [
        "ruff",
        "format",
        "--cache-dir=/tmp/ruff_cache",
        "--check",
        ".",
    ]

    cmd_default, _ = ctrl.build_command(task_ws, "ruff", [])
    idx_def = cmd_default.index("ruff")
    assert cmd_default[idx_def : idx_def + 4] == [
        "ruff",
        "check",
        "--cache-dir=/tmp/ruff_cache",
        ".",
    ]

    cmd_custom, _ = ctrl.build_command(task_ws, "ruff", ["check", "--cache-dir=/tmp/c", "."])
    idx_cus = cmd_custom.index("ruff")
    assert cmd_custom[idx_cus : idx_cus + 4] == ["ruff", "check", "--cache-dir=/tmp/c", "."]


@pytest.mark.parametrize(
    "bad_args",
    [
        ["-c", "evil.ini"],
        ["--override-ini=addopts=-s"],
        ["--rootdir=/etc"],
        ["-p", "no:terminal"],
        ["--confcutdir=/etc"],
        ["--basetemp=/tmp/evil"],
        ["-o", "addopts=--version"],
        ["--unknown-flag"],
    ],
)
def test_pytest_unsafe_flags_rejected_while_pythonpath_preserved(
    ws_tmp: Path, bad_args: list[str]
) -> None:
    """Untrusted pytest flags fail closed; SentinelVerifier's -o pythonpath=. stays allowed."""
    task_ws = ws_tmp / "task_pytest"
    task_ws.mkdir()
    ctrl = SandboxController(ws_tmp, policy=SandboxPolicy(allow_execution=True))

    with pytest.raises(SandboxPolicyViolationError):
        ctrl.build_command(task_ws, "pytest", bad_args)

    ok_cmd, _ = ctrl.build_command(
        task_ws, "pytest", ["-q", "-o", "pythonpath=.", ".sentinel_tests/test_a.py"]
    )
    assert "pythonpath=." in ok_cmd


def test_security_hardening_ruff_cleanup_mount_and_paths(ws_tmp: Path) -> None:
    """Block ruff --config, invalid container names, secret mounts, and ADS/device paths."""
    from forgezero.paths import (
        WorkspaceBoundaryError,
        resolve_workspace_path,
        validate_task_workspace,
    )
    from forgezero.sandbox_policy import MountSpec, SandboxConfigError, validate_mount

    task_ws = ws_tmp / "task_sec"
    task_ws.mkdir()
    ctrl = SandboxController(ws_tmp, policy=SandboxPolicy(allow_execution=True))

    with pytest.raises(SandboxPolicyViolationError):
        ctrl.build_command(task_ws, "ruff", ["check", "--config=/etc/ruff.toml", "."])
    with pytest.raises(SandboxPolicyViolationError):
        ctrl.build_command(task_ws, "ruff", ["check", "--stdin-filename=evil.py", "."])
    assert ctrl._cleanup_container("not-a-forgezero-container") is False  # noqa: SLF001

    with pytest.raises(SandboxConfigError):
        validate_mount(MountSpec(host_path="app.secrets.json", container_path="/m"), str(ws_tmp))
    with pytest.raises(SandboxConfigError):
        validate_mount(MountSpec(host_path="id_rsa", container_path="/m"), str(ws_tmp))

    with pytest.raises(WorkspaceBoundaryError):
        resolve_workspace_path("file.txt:hidden", ws_tmp)
    bad_dir = ws_tmp / ".ENV"
    bad_dir.mkdir()
    with pytest.raises(WorkspaceBoundaryError):
        validate_task_workspace(bad_dir, ws_tmp)
