"""Unit tests for Phase 8 SelfHealingLoop, regression checks, and crash recovery."""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

import pytest

from forgezero.agents.roles import AgentRole
from forgezero.inference.errors import BudgetExceededError
from forgezero.planning.models import TaskItem, TaskPlan, TaskStatus
from forgezero.planning.tracker import TaskTracker
from forgezero.repair import (
    RepairAttemptOutcome,
    RepairAttemptRecord,
    RepairRunState,
    RepairState,
    RepairStore,
    SelfHealingLoop,
)
from forgezero.sandbox import SandboxController, SandboxExecutionResult
from forgezero.sandbox_policy import SandboxPolicy
from forgezero.tools.git_ops import GitTools
from forgezero.tools.workspace import WorkspaceTools
from forgezero.verification import GeneratedAcceptanceSuite, SentinelVerifier
from forgezero.verification.models import DefectReport
from scripts.repair.verify_repair import run_repair_smoke


def _suite(task_id: str, filename: str, code: str) -> GeneratedAcceptanceSuite:
    return GeneratedAcceptanceSuite(
        task_id=task_id,
        test_filename=filename,
        test_code=code,
        criteria_covered=[f"{task_id} passes"],
        code_sha256=hashlib.sha256(code.encode("utf-8")).hexdigest(),
    )


def _setup_repo_and_task(
    tmp_path: Path,
) -> tuple[GitTools, WorkspaceTools, str, TaskItem, TaskTracker, RepairStore]:
    repo = tmp_path / "repo"
    repo.mkdir()
    git = GitTools(repo, workspace_root=tmp_path)
    ws = WorkspaceTools(repo, workspace_root=tmp_path)
    git.init_repo()
    ws.write_file("calc.py", "STATE = 'buggy'\n")
    sha_a = str(git.git_commit("Commit A buggy")["commit_sha"])

    task = TaskItem(
        task_id="T-001",
        title="Fix calc",
        description="Fix STATE and keep regression.",
        owner=AgentRole.FORGE,
        acceptance_criteria=["STATE == 'fixed'"],
        status=TaskStatus.SUBMITTED,
    )
    plan = TaskPlan(plan_id="p8-plan", goal="Repair calc", tasks=[task])
    tracker = TaskTracker(plan)
    store = RepairStore(workspace_root=tmp_path)
    return git, ws, sha_a, task, tracker, store


def _make_fake_verifier(git: GitTools, tmp_path: Path) -> SentinelVerifier:
    ctrl = SandboxController(tmp_path, policy=SandboxPolicy(allow_execution=True))

    def fake_run(
        task_workspace: str | Path,
        operation: str,
        args: tuple[str, ...] | list[str] = (),
        **kwargs: object,
    ) -> SandboxExecutionResult:
        code = (Path(task_workspace) / "calc.py").read_text(encoding="utf-8")
        arg_str = " ".join(args)
        if "test_reg.py" in arg_str and "REG_OK = False" in code:
            return SandboxExecutionResult(
                exit_code=1,
                stdout="FAILED .sentinel_tests/test_reg.py::test_reg\n",
                stderr="AssertionError: regression broken\n",
                truncated=False,
                timed_out=False,
                cleanup_ok=True,
                container_name="sbx-reg",
                command=("docker", "run"),
            )
        if "test_acc.py" in arg_str and "STATE = 'fixed'" not in code:
            return SandboxExecutionResult(
                exit_code=1,
                stdout=f"FAILED .sentinel_tests/test_acc.py::test_acc ({code.strip()})\n",
                stderr="AssertionError: not fixed\n",
                truncated=False,
                timed_out=False,
                cleanup_ok=True,
                container_name="sbx-acc",
                command=("docker", "run"),
            )
        return SandboxExecutionResult(
            exit_code=0,
            stdout="1 passed\n",
            stderr="",
            truncated=False,
            timed_out=False,
            cleanup_ok=True,
            container_name="sbx-ok",
            command=("docker", "run"),
        )

    ctrl.run = fake_run  # type: ignore[method-assign]
    return SentinelVerifier(git_tools=git, sandbox_controller=ctrl, run_ruff=False)


def test_self_healing_happy_path_regression_catch_and_handoffs(tmp_path: Path) -> None:
    git, ws, sha_a, task, tracker, store = _setup_repo_and_task(tmp_path)
    verifier = _make_fake_verifier(git, tmp_path)
    handoffs: list[tuple[str, str, str]] = []

    async def on_handoff(htype: str, payload: dict[str, object]) -> None:
        handoffs.append((htype, str(payload["from_role"]), str(payload["to_role"])))

    class _RegressThenFixRepairer:
        def __init__(self) -> None:
            self.attempt = 0

        async def attempt_repair(
            self,
            *,
            task: TaskItem,
            base_commit_sha: str,
            defect_report: DefectReport,
            attempt_number: int,
        ) -> RepairAttemptOutcome:
            self.attempt += 1
            if self.attempt == 1:
                # Passes acceptance but breaks regression!
                ws.write_file("calc.py", "STATE = 'fixed'\nREG_OK = False\n")
                sha = str(git.git_commit("Commit B breaks regression")["commit_sha"])
                return RepairAttemptOutcome(new_commit_sha=sha, summary="Fixed STATE")
            # Fixes both acceptance and regression!
            ws.write_file("calc.py", "STATE = 'fixed'\nREG_OK = True\n")
            sha = str(git.git_commit("Commit C fixes both")["commit_sha"])
            return RepairAttemptOutcome(new_commit_sha=sha, summary="Fixed both")

    loop = SelfHealingLoop(
        task=task,
        acceptance_suite=_suite("T-001", "test_acc.py", "def test_acc(): pass\n"),
        regression_suites=[_suite("T-000", "test_reg.py", "def test_reg(): pass\n")],
        verifier=verifier,
        repairer=_RegressThenFixRepairer(),
        git_tools=git,
        store=store,
        tracker=tracker,
        max_attempts=3,
        on_handoff=on_handoff,
    )
    res = asyncio.run(
        loop.run(run_id="run-reg-01", correlation_id="corr-1", initial_commit_sha=sha_a)
    )
    assert res.state == RepairState.REPAIRED_AND_VERIFIED
    assert res.attempts_used == 2
    assert res.attempts[0].regression_results == [
        {"task_id": "T-000", "status": "REJECTED", "ok": False}
    ]
    assert res.attempts[1].regression_results == [
        {"task_id": "T-000", "status": "APPROVED", "ok": True}
    ]
    assert task.status == TaskStatus.VERIFIED
    assert handoffs == [
        ("DEFECT_REPORT", "SENTINEL", "FORGE"),
        ("REPAIR_SUBMISSION", "FORGE", "SENTINEL"),
        ("DEFECT_REPORT", "SENTINEL", "FORGE"),
        ("REPAIR_SUBMISSION", "FORGE", "SENTINEL"),
        ("VERIFICATION_APPROVED", "SENTINEL", "ATLAS"),
    ]


def test_exhausted_stall_and_execution_blocked(tmp_path: Path) -> None:
    git, ws, sha_a, task, tracker, store = _setup_repo_and_task(tmp_path)

    # 1. Execution blocked spends 0 attempts and leaves SUBMITTED
    blocked_verifier = SentinelVerifier(
        git_tools=git,
        sandbox_controller=SandboxController(tmp_path, policy=SandboxPolicy()),
    )

    class _NoopRepairer:
        async def attempt_repair(self, **kwargs: object) -> RepairAttemptOutcome:
            raise AssertionError("Repairer should not be called when execution is blocked")

    loop_blocked = SelfHealingLoop(
        task=task,
        acceptance_suite=_suite("T-001", "test_acc.py", "def test_acc(): pass\n"),
        verifier=blocked_verifier,
        repairer=_NoopRepairer(),
        git_tools=git,
        store=store,
        tracker=tracker,
    )
    res_blocked = asyncio.run(
        loop_blocked.run(run_id="run-blk-01", correlation_id="corr-b", initial_commit_sha=sha_a)
    )
    assert res_blocked.state == RepairState.EXECUTION_BLOCKED
    assert res_blocked.attempts_used == 0
    assert task.status == TaskStatus.SUBMITTED

    # 2. Unchanged SHA -> STALLED_NO_CHANGE
    verifier = _make_fake_verifier(git, tmp_path)

    class _SameShaRepairer:
        async def attempt_repair(self, **kwargs: object) -> RepairAttemptOutcome:
            return RepairAttemptOutcome(no_change=True, summary="No change")

    loop_stall = SelfHealingLoop(
        task=task,
        acceptance_suite=_suite("T-001", "test_acc.py", "def test_acc(): pass\n"),
        verifier=verifier,
        repairer=_SameShaRepairer(),
        git_tools=git,
        store=store,
        tracker=tracker,
    )
    res_stall = asyncio.run(
        loop_stall.run(run_id="run-stall-01", correlation_id="corr-s", initial_commit_sha=sha_a)
    )
    assert res_stall.state == RepairState.STALLED_NO_CHANGE

    # 3. Max attempts exhausted with distinct failing commits
    class _DistinctFailRepairer:
        def __init__(self) -> None:
            self.n = 0

        async def attempt_repair(self, **kwargs: object) -> RepairAttemptOutcome:
            self.n += 1
            ws.write_file("calc.py", f"STATE = 'still_bad_{self.n}'\n")
            sha = str(git.git_commit(f"Attempt {self.n}")["commit_sha"])
            return RepairAttemptOutcome(new_commit_sha=sha, summary=f"Try {self.n}")

    task.status = TaskStatus.SUBMITTED
    loop_exh = SelfHealingLoop(
        task=task,
        acceptance_suite=_suite("T-001", "test_acc.py", "def test_acc(): pass\n"),
        verifier=verifier,
        repairer=_DistinctFailRepairer(),
        git_tools=git,
        store=store,
        tracker=tracker,
        max_attempts=2,
        stop_on_repeated_defect=False,
    )
    res_exh = asyncio.run(
        loop_exh.run(run_id="run-exh-01", correlation_id="corr-e", initial_commit_sha=sha_a)
    )
    assert res_exh.state == RepairState.REPAIR_EXHAUSTED
    assert res_exh.attempts_used == 2


def test_crash_recovery_budget_and_interrupted_resume(tmp_path: Path) -> None:
    git, ws, sha_a, task, tracker, store = _setup_repo_and_task(tmp_path)
    ws.write_file("calc.py", "STATE = 'fixed'\n")
    sha_b = str(git.git_commit("Commit B fixed")["commit_sha"])
    verifier = _make_fake_verifier(git, tmp_path)

    # 1. Resume from REPAIR_COMMITTED skips repairer completely
    store.save(
        RepairRunState(
            run_id="run-rec-01",
            task_id="T-001",
            correlation_id="corr-r1",
            state=RepairState.REPAIR_COMMITTED,
            max_attempts=2,
            attempts_used=1,
            initial_commit_sha=sha_a,
            current_commit_sha=sha_b,
            attempts=[
                RepairAttemptRecord(
                    attempt_number=1,
                    base_commit_sha=sha_a,
                    candidate_commit_sha=sha_b,
                )
            ],
        )
    )

    class _FailIfCalledRepairer:
        async def attempt_repair(self, **kwargs: object) -> RepairAttemptOutcome:
            raise AssertionError("Should skip repairer when resuming REPAIR_COMMITTED")

    loop = SelfHealingLoop(
        task=task,
        acceptance_suite=_suite("T-001", "test_acc.py", "def test_acc(): pass\n"),
        verifier=verifier,
        repairer=_FailIfCalledRepairer(),
        git_tools=git,
        store=store,
        tracker=tracker,
    )
    resumed = asyncio.run(loop.resume("run-rec-01"))
    assert resumed.state == RepairState.REPAIRED_AND_VERIFIED
    assert resumed.attempts_used == 1
    # Terminal resume is idempotent
    assert asyncio.run(loop.resume("run-rec-01")).state == RepairState.REPAIRED_AND_VERIFIED

    # 2. BudgetExceededError and CancelledError checkpoint cleanly
    class _BudgetRepairer:
        async def attempt_repair(self, **kwargs: object) -> RepairAttemptOutcome:
            raise BudgetExceededError("Token limit hit")

    task2 = task.model_copy(update={"status": TaskStatus.SUBMITTED})
    loop_b = SelfHealingLoop(
        task=task2,
        acceptance_suite=_suite("T-001", "test_acc.py", "def test_acc(): pass\n"),
        verifier=verifier,
        repairer=_BudgetRepairer(),
        git_tools=git,
        store=store,
    )
    res_b = asyncio.run(
        loop_b.run(run_id="run-bgt-01", correlation_id="corr-bgt", initial_commit_sha=sha_a)
    )
    assert res_b.state == RepairState.BUDGET_EXCEEDED

    class _CancelRepairer:
        async def attempt_repair(self, **kwargs: object) -> RepairAttemptOutcome:
            raise asyncio.CancelledError()

    loop_c = SelfHealingLoop(
        task=task2,
        acceptance_suite=_suite("T-001", "test_acc.py", "def test_acc(): pass\n"),
        verifier=verifier,
        repairer=_CancelRepairer(),
        git_tools=git,
        store=store,
    )
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            loop_c.run(run_id="run-can-01", correlation_id="corr-can", initial_commit_sha=sha_a)
        )
    assert store.load("run-can-01").state == RepairState.INTERRUPTED


def test_verify_repair_cli_offline_smoke(tmp_path: Path) -> None:
    report = run_repair_smoke(project_root=tmp_path, confirm_live_docker=False, keep=False)
    assert report["default_allow_execution"] is False
    assert report["status"] == "EXECUTION_BLOCKED"
    assert report["task_status"] == "SUBMITTED"
    assert report["offline_recovery_smoke"]["resumed_state"] == "REPAIRED_AND_VERIFIED"
    assert report["offline_recovery_smoke"]["repairer_calls_on_resume"] == 0


def test_interrupted_opt_in_dirty_tree_repeated_defect_and_secret_redaction(
    tmp_path: Path,
) -> None:
    git, ws, sha_a, task, tracker, store = _setup_repo_and_task(tmp_path)
    verifier = _make_fake_verifier(git, tmp_path)

    # 1. INTERRUPTED requires explicit retry_interrupted=True
    store.save(
        RepairRunState(
            run_id="run-int-01",
            task_id="T-001",
            correlation_id="corr-int",
            state=RepairState.INTERRUPTED,
            max_attempts=2,
            attempts_used=1,
            initial_commit_sha=sha_a,
            current_commit_sha=sha_a,
            latest_defect_report={
                "report_id": "rep-int",
                "task_id": "T-001",
                "commit_sha": sha_a,
                "summary": "bug",
                "defects": [
                    {
                        "defect_id": "D-001",
                        "severity": "HIGH",
                        "source_check": "pytest",
                        "criterion_ref": "pytest",
                        "summary": "STATE mismatch",
                        "evidence_excerpt": "AssertionError",
                    }
                ],
                "reproduction_command": "pytest -q",
            },
        )
    )

    class _FixNowRepairer:
        async def attempt_repair(self, **kwargs: object) -> RepairAttemptOutcome:
            ws.write_file("calc.py", "STATE = 'fixed'\n")
            sha = str(git.git_commit("Fixed on resume")["commit_sha"])
            return RepairAttemptOutcome(new_commit_sha=sha, summary="Fixed")

    loop_int = SelfHealingLoop(
        task=task,
        acceptance_suite=_suite("T-001", "test_acc.py", "def test_acc(): pass\n"),
        verifier=verifier,
        repairer=_FixNowRepairer(),
        git_tools=git,
        store=store,
        tracker=tracker,
    )
    still_int = asyncio.run(loop_int.resume("run-int-01", retry_interrupted=False))
    assert still_int.state == RepairState.INTERRUPTED
    resumed_ok = asyncio.run(loop_int.resume("run-int-01", retry_interrupted=True))
    assert resumed_ok.state == RepairState.REPAIRED_AND_VERIFIED

    # 2. Repeated identical defect signature stops early with STALLED_NO_CHANGE
    const_ctrl = SandboxController(tmp_path, policy=SandboxPolicy(allow_execution=True))
    const_ctrl.run = lambda *a, **kw: SandboxExecutionResult(  # type: ignore[method-assign]
        exit_code=1,
        stdout="FAILED .sentinel_tests/test_acc.py::test_acc\n",
        stderr="AssertionError: constant bug\n",
        truncated=False,
        timed_out=False,
        cleanup_ok=True,
        container_name="sbx-const",
        command=("docker", "run"),
    )
    const_verifier = SentinelVerifier(git_tools=git, sandbox_controller=const_ctrl, run_ruff=False)

    class _RepeatBugRepairer:
        def __init__(self) -> None:
            self.n = 0

        async def attempt_repair(self, **kwargs: object) -> RepairAttemptOutcome:
            self.n += 1
            ws.write_file("calc.py", f"STATE = 'bad_{self.n}'\n")
            sha = str(git.git_commit(f"Still bad {self.n}")["commit_sha"])
            return RepairAttemptOutcome(new_commit_sha=sha, summary="Tried")

    task2 = task.model_copy(update={"status": TaskStatus.SUBMITTED})
    loop_rep = SelfHealingLoop(
        task=task2,
        acceptance_suite=_suite("T-001", "test_acc.py", "def test_acc(): pass\n"),
        verifier=const_verifier,
        repairer=_RepeatBugRepairer(),
        git_tools=git,
        store=store,
        max_attempts=3,
        stop_on_repeated_defect=True,
    )
    rep_res = asyncio.run(
        loop_rep.run(run_id="run-rep-01", correlation_id="corr-rep", initial_commit_sha=sha_a)
    )
    assert rep_res.state == RepairState.STALLED_NO_CHANGE
    assert "Repeated identical defect signature" in (rep_res.failure_reason or "")

    # 3. Uncommitted edit during stall records dirty_working_tree=True without deleting edit
    class _DirtyNoCommitRepairer:
        async def attempt_repair(self, **kwargs: object) -> RepairAttemptOutcome:
            ws.write_file("calc.py", "STATE = 'uncommitted_edit'\n")
            return RepairAttemptOutcome(no_change=True, summary="Forgot to commit")

    canary = "gsk_" + "syntheticRepairSecretCanary999"
    loop_dirty = SelfHealingLoop(
        task=task2,
        acceptance_suite=_suite("T-001", "test_acc.py", "def test_acc(): pass\n"),
        verifier=verifier,
        repairer=_DirtyNoCommitRepairer(),
        git_tools=git,
        store=store,
        extra_secrets=(canary,),
    )
    dirty_res = asyncio.run(
        loop_dirty.run(run_id="run-dirty-01", correlation_id="corr-d", initial_commit_sha=sha_a)
    )
    assert dirty_res.state == RepairState.STALLED_NO_CHANGE
    assert dirty_res.attempts[0].dirty_working_tree is True
    assert "uncommitted_edit" in ws.read_file("calc.py")["content"]  # type: ignore[operator]

    # 4. Secret canary redacted when repairer raises an error
    class _SecretErrorRepairer:
        async def attempt_repair(self, **kwargs: object) -> RepairAttemptOutcome:
            raise RuntimeError(f"API error containing {canary}")

    loop_sec = SelfHealingLoop(
        task=task2,
        acceptance_suite=_suite("T-001", "test_acc.py", "def test_acc(): pass\n"),
        verifier=verifier,
        repairer=_SecretErrorRepairer(),
        git_tools=git,
        store=store,
        extra_secrets=(canary,),
    )
    sec_res = asyncio.run(
        loop_sec.run(run_id="run-sec-01", correlation_id="corr-sec", initial_commit_sha=sha_a)
    )
    assert sec_res.state == RepairState.REPAIR_ERROR
    assert canary not in (sec_res.failure_reason or "")
