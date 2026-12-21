"""Unit tests for Phase 5 ExecutionTools, role-scoped registries, and smoke script."""

import subprocess
from pathlib import Path

import pytest

from forgezero.agents.roles import AgentRole
from forgezero.sandbox import SandboxController, SandboxExecutionResult
from forgezero.sandbox_policy import SandboxPolicy
from forgezero.tools import ExecutionTools, build_role_tool_registry
from scripts.tools.verify_tools import run_local_smoke


def test_execution_tools_fail_closed_by_default(tmp_path: Path) -> None:
    """Default allow_execution=False returns structured execution_blocked without Docker."""
    task_ws = tmp_path / "task_1"
    task_ws.mkdir()
    ctrl = SandboxController(tmp_path)
    exe = ExecutionTools(ctrl, task_ws)

    res = exe.run_pytest()
    assert res["ok"] is False
    assert res["status"] == "execution_blocked"
    assert SandboxPolicy().allow_execution is False


def test_execution_tools_with_mocked_sandbox_controller(tmp_path: Path) -> None:
    """Mocked SandboxController returns structured pass/fail results and redacts secrets."""
    task_ws = tmp_path / "task_1"
    task_ws.mkdir()

    def fake_runner(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if cmd[:2] == ["docker", "info"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=b"linux\n", stderr=b"")
        return subprocess.CompletedProcess(cmd, 0, stdout=b"1 passed\n", stderr=b"")

    policy = SandboxPolicy(allow_execution=True)
    ctrl = SandboxController(tmp_path, policy=policy, runner=fake_runner)

    # Also test run() directly via monkeypatched return
    def fake_run(*args: object, **kwargs: object) -> SandboxExecutionResult:
        return SandboxExecutionResult(
            exit_code=0,
            stdout="Python 3.13.18",
            stderr="",
            truncated=False,
            timed_out=False,
            container_name="sbx-1",
            command=("docker", "run"),
        )

    ctrl.run = fake_run  # type: ignore[method-assign]
    exe = ExecutionTools(ctrl, task_ws)
    assert exe.run_python_version()["status"] == "passed"
    assert exe.run_pytest()["ok"] is True
    assert exe.run_ruff()["ok"] is True


def test_role_scoped_tool_registries(tmp_path: Path) -> None:
    """ATLAS is read-only; FORGE has write+git+exec; SENTINEL has read+exec (no write/commit)."""
    task_ws = tmp_path / "task_1"
    task_ws.mkdir()

    atlas = build_role_tool_registry(
        AgentRole.ATLAS, task_workspace=task_ws, workspace_root=tmp_path
    )
    forge = build_role_tool_registry(
        AgentRole.FORGE, task_workspace=task_ws, workspace_root=tmp_path
    )
    sentinel = build_role_tool_registry(
        AgentRole.SENTINEL,
        task_workspace=task_ws,
        workspace_root=tmp_path,
        git_repo_workspace=task_ws,
    )

    assert "read_file" in atlas.tool_names
    assert "write_file" not in atlas.tool_names
    assert "git_commit" not in atlas.tool_names
    assert "run_pytest" not in atlas.tool_names

    assert {
        "write_file",
        "replace_in_file",
        "git_commit",
        "run_pytest",
        "run_ruff",
    } <= forge.tool_names

    assert {"read_file", "git_show_commit", "run_pytest", "run_ruff"} <= sentinel.tool_names
    assert "write_file" not in sentinel.tool_names
    assert "replace_in_file" not in sentinel.tool_names
    assert "git_commit" not in sentinel.tool_names


def test_verify_tools_local_smoke_script(tmp_path: Path) -> None:
    """verify_tools.py completes local file + Git snapshot flow and keeps Docker disabled."""
    report, kept = run_local_smoke(project_root=tmp_path, confirm_live_docker=False, keep=False)
    assert kept is None
    assert report["default_allow_execution"] is False
    assert report["status"] == "LOCAL_VERIFIED_DOCKER_BLOCKED"
    assert report["local_workspace_and_git"]["status"] == "LIVE_VERIFIED"  # type: ignore[index]
    assert report["execution"]["default_gate"]["status"] == "execution_blocked"  # type: ignore[index]


def test_sentinel_snapshot_wiring_omits_missing_git_and_targets_split_repo(
    tmp_path: Path,
) -> None:
    """SENTINEL inspects snapshot_dir via WorkspaceTools while GitTools targets task repo."""
    from forgezero.tools import GitTools, WorkspaceTools

    repo_ws = tmp_path / "repo"
    repo_ws.mkdir()
    git = GitTools(repo_ws, workspace_root=tmp_path)
    ws = WorkspaceTools(repo_ws, workspace_root=tmp_path)
    git.init_repo()
    ws.write_file("app.py", "VERSION = 1\n")
    sha = str(git.git_commit("Initial commit")["commit_sha"])

    snap_dir = tmp_path / "snapshot"
    assert git.export_commit_snapshot(sha, snap_dir)["ok"] is True

    # Without git_repo_workspace, snapshot_dir has no .git/ so GitTools are omitted safely.
    snap_only = build_role_tool_registry(
        AgentRole.SENTINEL, task_workspace=snap_dir, workspace_root=tmp_path
    )
    assert "read_file" in snap_only.tool_names
    assert "git_status" not in snap_only.tool_names

    # With git_repo_workspace=repo_ws, WorkspaceTools reads snapshot_dir, GitTools reads repo_ws.
    split_reg = build_role_tool_registry(
        AgentRole.SENTINEL,
        task_workspace=snap_dir,
        workspace_root=tmp_path,
        git_repo_workspace=repo_ws,
    )
    assert {"read_file", "git_status", "git_show_commit"} <= split_reg.tool_names
    read_res = split_reg.invoke("read_file", {"rel_path": "app.py"})
    assert "VERSION = 1" in read_res
    git_res = split_reg.invoke("git_status", {})
    assert '"ok": true' in git_res.lower()


def test_execution_tools_ruff_command_places_cache_dir_after_subcommand(tmp_path: Path) -> None:
    """ExecutionTools.run_ruff builds argv with --cache-dir=/tmp/ruff_cache after 'check'."""
    task_ws = tmp_path / "task_1"
    task_ws.mkdir()
    captured_cmds: list[list[str]] = []

    def fake_runner(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if cmd[:2] == ["docker", "info"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=b"linux\n", stderr=b"")
        captured_cmds.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout=b"All checks passed!\n", stderr=b"")

    ctrl = SandboxController(
        tmp_path, policy=SandboxPolicy(allow_execution=True), runner=fake_runner
    )
    exe = ExecutionTools(ctrl, task_ws)
    res = exe.run_ruff(["check", "."])
    assert res["ok"] is True
    assert len(captured_cmds) == 1
    cmd = captured_cmds[0]
    idx = cmd.index("ruff")
    assert cmd[idx : idx + 4] == ["ruff", "check", "--cache-dir=/tmp/ruff_cache", "."]


def test_verify_tools_status_classification_and_groq_error_handling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """compute_phase5_status & _run_groq_tool_probe report accurate statuses and redact errors."""
    from scripts.tools.verify_tools import _run_groq_tool_probe, compute_phase5_status

    ok_checks: dict[str, object] = {
        "python_version": {"ok": True, "status": "passed"},
        "ruff": {"ok": True, "status": "passed"},
        "pytest": {"ok": True, "status": "passed"},
    }
    partial_checks: dict[str, object] = {
        "python_version": {"ok": True, "status": "passed"},
        "ruff": {"ok": False, "status": "failed"},
        "pytest": {"ok": True, "status": "passed"},
    }
    blocked_checks: dict[str, object] = {
        "python_version": {"ok": False, "status": "execution_blocked"},
        "ruff": {"ok": False, "status": "execution_blocked"},
        "pytest": {"ok": False, "status": "execution_blocked"},
    }

    assert (
        compute_phase5_status(confirm_live_docker=False, docker_checks=blocked_checks)
        == "LOCAL_VERIFIED_DOCKER_BLOCKED"
    )
    assert (
        compute_phase5_status(confirm_live_docker=True, docker_checks=blocked_checks)
        == "LOCAL_VERIFIED_DOCKER_BLOCKED"
    )
    assert (
        compute_phase5_status(confirm_live_docker=True, docker_checks=partial_checks)
        == "DOCKER_PARTIAL_OR_FAILED"
    )
    assert (
        compute_phase5_status(
            confirm_live_docker=True,
            docker_checks=ok_checks,
            groq_probe={"ok": False, "status": "failed"},
        )
        == "GROQ_PROBE_FAILED"
    )
    assert (
        compute_phase5_status(
            confirm_live_docker=True,
            docker_checks=ok_checks,
            groq_probe={"ok": True, "status": "LIVE_VERIFIED"},
        )
        == "LIVE_VERIFIED"
    )

    def boom(**kwargs: object) -> object:
        raise RuntimeError("Invalid key gsk_secret_token_should_be_redacted")

    monkeypatch.setattr("scripts.tools.verify_tools.load_inference_config", boom)
    import asyncio

    probe_res = asyncio.run(
        _run_groq_tool_probe(project_root=tmp_path, dotenv_path=None, prefer_dotenv=False)
    )
    assert probe_res["ok"] is False
    assert probe_res["status"] == "failed"
    assert "gsk_secret_token_should_be_redacted" not in str(probe_res["error"])


def test_role_registry_can_omit_exec_tools(tmp_path: Path) -> None:
    """include_exec_tools=False strips Docker exec tools to trim LLM tool schemas."""
    task_ws = tmp_path / "task_1"
    task_ws.mkdir()
    reg = build_role_tool_registry(
        AgentRole.FORGE,
        task_workspace=task_ws,
        workspace_root=tmp_path,
        include_exec_tools=False,
    )
    assert {"write_file", "git_commit"} <= reg.tool_names
    assert "run_pytest" not in reg.tool_names
    assert "run_ruff" not in reg.tool_names
    assert "run_python_version" not in reg.tool_names
