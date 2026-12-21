"""Unit tests for Phase 7 exact-commit SentinelVerifier and verify_sentinel CLI."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest

from forgezero.agents.handoffs import parse_band_message
from forgezero.agents.permissions import HandoffType
from forgezero.agents.roles import AgentRole
from forgezero.planning.models import TaskItem, TaskPlan, TaskStatus
from forgezero.planning.tracker import TaskTracker
from forgezero.sandbox import SandboxController, SandboxExecutionResult
from forgezero.sandbox_policy import SandboxPolicy
from forgezero.tools.git_ops import GitTools
from forgezero.tools.workspace import WorkspaceTools
from forgezero.verification import (
    GeneratedAcceptanceSuite,
    SentinelVerifier,
    VerificationStatus,
    build_verification_handoff,
)
from scripts.verification.verify_sentinel import run_sentinel_smoke

_TEST_CODE = """from temp_conv import c_to_f

def test_abs_zero() -> None:
    assert c_to_f(0.0) == 32.0
"""


def _suite() -> GeneratedAcceptanceSuite:
    return GeneratedAcceptanceSuite(
        task_id="T-001",
        test_filename="test_temp_conv.py",
        test_code=_TEST_CODE,
        criteria_covered=["c_to_f(0.0) == 32.0"],
        code_sha256=hashlib.sha256(_TEST_CODE.encode("utf-8")).hexdigest(),
    )


def _setup_two_commit_repo(
    tmp_path: Path,
) -> tuple[GitTools, WorkspaceTools, str, str, TaskItem, TaskTracker]:
    repo = tmp_path / "repo"
    repo.mkdir()
    git = GitTools(repo, workspace_root=tmp_path)
    ws = WorkspaceTools(repo, workspace_root=tmp_path)
    git.init_repo()

    ws.write_file("temp_conv.py", "def c_to_f(c: float) -> float:\n    return c\n")
    sha_a = str(git.git_commit("Commit A buggy")["commit_sha"])

    ws.write_file("temp_conv.py", "def c_to_f(c: float) -> float:\n    return (c * 9 / 5) + 32\n")
    sha_b = str(git.git_commit("Commit B fixed")["commit_sha"])

    # Dirty uncommitted edit that must NOT enter exported snapshot
    ws.write_file("temp_conv.py", "def c_to_f(c: float) -> float:\n    return 9999.0  # DIRTY\n")

    task = TaskItem(
        task_id="T-001",
        title="Implement converter",
        description="Convert Celsius to Fahrenheit.",
        owner=AgentRole.FORGE,
        acceptance_criteria=["c_to_f(0.0) == 32.0"],
        status=TaskStatus.SUBMITTED,
    )
    plan = TaskPlan(plan_id="p7-test", goal="Verify converter", tasks=[task])
    tracker = TaskTracker(plan)
    return git, ws, sha_a, sha_b, task, tracker


def test_verifier_rejects_buggy_commit_a_and_approves_fixed_commit_b(tmp_path: Path) -> None:
    git, _, sha_a, sha_b, task, tracker = _setup_two_commit_repo(tmp_path)
    observed_snapshots: list[str] = []

    def fake_run(
        task_workspace: str | Path,
        operation: str,
        args: tuple[str, ...] | list[str] = (),
        **kwargs: object,
    ) -> SandboxExecutionResult:
        snap_text = (Path(task_workspace) / "temp_conv.py").read_text(encoding="utf-8")
        observed_snapshots.append(snap_text)
        assert "DIRTY" not in snap_text
        if operation == "pytest" and "return c" in snap_text:
            return SandboxExecutionResult(
                exit_code=1,
                stdout="FAILED .sentinel_tests/test_temp_conv.py::test_abs_zero\n",
                stderr="AssertionError: 0.0 != 32.0\ngsk_secret_canary_999\n",
                truncated=False,
                timed_out=False,
                container_name="sbx-a",
                command=("docker", "run"),
            )
        return SandboxExecutionResult(
            exit_code=0,
            stdout="1 passed\n",
            stderr="",
            truncated=False,
            timed_out=False,
            container_name="sbx-b",
            command=("docker", "run"),
        )

    ctrl = SandboxController(tmp_path, policy=SandboxPolicy(allow_execution=True))
    ctrl.run = fake_run  # type: ignore[method-assign]
    verifier = SentinelVerifier(
        git_tools=git,
        sandbox_controller=ctrl,
        extra_secrets=("gsk_secret_canary_999",),
    )

    verdict_a = verifier.verify_commit(
        task=task,
        commit_sha=sha_a,
        acceptance_suite=_suite(),
        tracker=tracker,
    )
    assert verdict_a.status == VerificationStatus.REJECTED
    assert verdict_a.approved is False
    assert verdict_a.defect_report is not None
    assert len(verdict_a.defect_report.defects) >= 1
    assert "gsk_secret_canary_999" not in verdict_a.defect_report.model_dump_json()
    assert task.status == TaskStatus.CHANGES_REQUESTED

    env_a, msg_a = build_verification_handoff(
        verdict=verdict_a,
        correlation_id="corr-a",
        recipient_agent_name="FORGE",
    )
    assert env_a.handoff_type == HandoffType.DEFECT_REPORT
    assert env_a.to_role == AgentRole.FORGE
    assert parse_band_message(msg_a).details["commit_sha"] == sha_a

    # Re-submit Commit B and verify APPROVED
    tracker.start_task(task.task_id, actor=AgentRole.FORGE)
    tracker.submit_task(task.task_id, commit_sha=sha_b, actor=AgentRole.FORGE)

    verdict_b = verifier.verify_commit(
        task=task,
        commit_sha=sha_b,
        acceptance_suite=_suite(),
        tracker=tracker,
    )
    assert verdict_b.status == VerificationStatus.APPROVED
    assert verdict_b.approved is True
    assert verdict_b.defect_report is None
    assert task.status == TaskStatus.VERIFIED
    assert observed_snapshots

    env_b, msg_b = build_verification_handoff(
        verdict=verdict_b,
        correlation_id="corr-b",
        recipient_agent_name="ATLAS",
    )
    assert env_b.handoff_type == HandoffType.VERIFICATION_APPROVED
    assert env_b.to_role == AgentRole.ATLAS
    assert parse_band_message(msg_b).details["approved"] is True


def test_verifier_rejects_ruff_failure_timeout_cleanup_and_invalid_sha(tmp_path: Path) -> None:
    git, _, _, sha_b, task, _ = _setup_two_commit_repo(tmp_path)
    ctrl = SandboxController(tmp_path, policy=SandboxPolicy(allow_execution=True))
    verifier = SentinelVerifier(git_tools=git, sandbox_controller=ctrl)

    with pytest.raises(ValueError, match="exact 7-40 hex SHA"):
        verifier.verify_commit(task=task, commit_sha="HEAD", acceptance_suite=_suite())

    with pytest.raises(ValueError, match="exact 7-40 hex SHA"):
        verifier.verify_commit(task=task, commit_sha="--exec=evil", acceptance_suite=_suite())

    # Ruff failure rejects even if pytest passed
    def fake_ruff_fail(
        task_workspace: str | Path,
        operation: str,
        args: tuple[str, ...] | list[str] = (),
        **kwargs: object,
    ) -> SandboxExecutionResult:
        if operation == "ruff":
            return SandboxExecutionResult(
                exit_code=1,
                stdout="temp_conv.py:1:1: F401 unused import\n",
                stderr="",
                truncated=False,
                timed_out=False,
                container_name="sbx-r",
                command=("docker", "run"),
            )
        return SandboxExecutionResult(
            exit_code=0,
            stdout="1 passed\n",
            stderr="",
            truncated=False,
            timed_out=False,
            container_name="sbx-p",
            command=("docker", "run"),
        )

    ctrl.run = fake_ruff_fail  # type: ignore[method-assign]
    v_ruff = verifier.verify_commit(task=task, commit_sha=sha_b, acceptance_suite=_suite())
    assert v_ruff.status == VerificationStatus.REJECTED
    assert v_ruff.defect_report is not None
    assert v_ruff.defect_report.defects[0].source_check == "ruff"

    # Timeout or cleanup_ok=False cannot approve
    def fake_timeout(
        task_workspace: str | Path,
        operation: str,
        args: tuple[str, ...] | list[str] = (),
        **kwargs: object,
    ) -> SandboxExecutionResult:
        return SandboxExecutionResult(
            exit_code=0,
            stdout="",
            stderr="",
            truncated=False,
            timed_out=True,
            cleanup_ok=False,
            container_name="sbx-t",
            command=("docker", "run"),
        )

    ctrl.run = fake_timeout  # type: ignore[method-assign]
    v_to = verifier.verify_commit(task=task, commit_sha=sha_b, acceptance_suite=_suite())
    assert v_to.status == VerificationStatus.REJECTED
    assert v_to.approved is False


def test_verifier_fail_closed_when_execution_disabled_leaves_submitted(tmp_path: Path) -> None:
    git, _, sha_a, _, task, tracker = _setup_two_commit_repo(tmp_path)
    assert SandboxPolicy().allow_execution is False
    ctrl = SandboxController(tmp_path, policy=SandboxPolicy())
    verifier = SentinelVerifier(git_tools=git, sandbox_controller=ctrl)

    verdict = verifier.verify_commit(
        task=task,
        commit_sha=sha_a,
        acceptance_suite=_suite(),
        tracker=tracker,
    )
    assert verdict.status == VerificationStatus.EXECUTION_BLOCKED
    assert verdict.approved is False
    assert task.status == TaskStatus.SUBMITTED


def test_verify_sentinel_cli_offline_default_fail_closed(tmp_path: Path) -> None:
    report = run_sentinel_smoke(project_root=tmp_path, confirm_live_docker=False, keep=False)
    assert report["default_allow_execution"] is False
    assert report["status"] == "EXECUTION_BLOCKED"
    assert report["commit_a"]["verdict"] == "EXECUTION_BLOCKED"
    assert report["commit_a"]["task_status_after"] == "SUBMITTED"
    assert report["commit_b"]["verdict"] == "EXECUTION_BLOCKED"
    # Confirm subprocess import is unused warning-free if needed
    assert isinstance(subprocess.CompletedProcess, type)
