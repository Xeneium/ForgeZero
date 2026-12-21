"""Phase 8 proof script: bounded self-healing repair + regression + checkpoint recovery."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import uuid
from pathlib import Path
from typing import Any

from forgezero.agents.roles import AgentRole
from forgezero.inference.config import GroqInferenceConfig, load_inference_config
from forgezero.inference.gateway import InferenceGateway
from forgezero.paths import resolve_workspace_path
from forgezero.planning.models import TaskItem, TaskPlan, TaskStatus
from forgezero.planning.tracker import TaskTracker
from forgezero.repair import (
    ForgeRepairer,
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
from forgezero.tools.registry import build_role_tool_registry
from forgezero.tools.workspace import WorkspaceTools
from forgezero.verification import GeneratedAcceptanceSuite, SentinelVerifier
from forgezero.verification.models import DefectReport

_ACCEPTANCE_CODE = '''"""Acceptance tests for c_to_f."""

import pytest

from calc import c_to_f


def test_c_to_f_conversion_and_bounds() -> None:
    assert c_to_f(0.0) == pytest.approx(32.0)
    assert c_to_f(100.0) == pytest.approx(212.0)
    with pytest.raises(ValueError):
        c_to_f(-273.16)
'''

_REGRESSION_CODE = '''"""Regression tests for existing add(a, b) behavior."""

from calc import add


def test_add_regression() -> None:
    assert add(2, 3) == 5
    assert add(-4, 4) == 0
'''


def _suite(task_id: str, filename: str, code: str, criterion: str) -> GeneratedAcceptanceSuite:
    return GeneratedAcceptanceSuite(
        task_id=task_id,
        test_filename=filename,
        test_code=code,
        criteria_covered=[criterion],
        code_sha256=hashlib.sha256(code.encode("utf-8")).hexdigest(),
    )


class _ScriptedDemoRepairer:
    """Explicit deterministic demo repairer for offline/Docker loop verification."""

    def __init__(self, ws: WorkspaceTools, git: GitTools) -> None:
        self._ws = ws
        self._git = git
        self.calls = 0

    async def attempt_repair(
        self,
        *,
        task: TaskItem,
        base_commit_sha: str,
        defect_report: DefectReport,
        attempt_number: int,
    ) -> RepairAttemptOutcome:
        self.calls += 1
        self._ws.write_file(
            "calc.py",
            (
                '"""Calculator and temperature helpers."""\n\n\n'
                "def add(a: int, b: int) -> int:\n"
                "    return a + b\n\n\n"
                "def c_to_f(celsius: float) -> float:\n"
                "    if celsius < -273.15:\n"
                '        raise ValueError("Below absolute zero")\n'
                "    return (celsius * 9.0 / 5.0) + 32.0\n"
            ),
        )
        res = self._git.git_commit("Commit B: fix c_to_f bounds and formula")
        return RepairAttemptOutcome(
            new_commit_sha=str(res["commit_sha"]),
            summary="Fixed c_to_f formula and added absolute-zero ValueError check.",
            root_cause="c_to_f lacked -273.15 check and returned wrong scale.",
        )


def _run_offline_recovery_smoke(project_root: Path, base_dir: Path) -> dict[str, Any]:
    """UNIT/LOCAL_SMOKE_ONLY: verify atomic checkpoint + resume from REPAIR_COMMITTED."""
    repo_dir = base_dir / "recovery_repo"
    repairs_dir = base_dir / "recovery_repairs"
    repo_dir.mkdir(parents=True, exist_ok=True)

    git = GitTools(repo_dir, workspace_root=project_root)
    ws = WorkspaceTools(repo_dir, workspace_root=project_root)
    git.init_repo()
    ws.write_file("calc.py", "def add(a: int, b: int) -> int:\n    return a + b\n")
    sha_a = str(git.git_commit("Commit A")["commit_sha"])
    ws.write_file(
        "calc.py",
        "def add(a: int, b: int) -> int:\n    return a + b\n\n"
        "def c_to_f(c: float) -> float:\n    return (c * 9.0 / 5.0) + 32.0\n",
    )
    sha_b = str(git.git_commit("Commit B")["commit_sha"])

    store = RepairStore(repairs_dir, workspace_root=project_root)
    run_id = "smoke-resume-01"
    saved = RepairRunState(
        run_id=run_id,
        task_id="T-001",
        correlation_id="corr-resume",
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
                forge_summary="Committed fix",
            )
        ],
    )
    store.save(saved)

    ctrl = SandboxController(project_root, policy=SandboxPolicy(allow_execution=True))
    ctrl.run = lambda *a, **kw: SandboxExecutionResult(  # type: ignore[method-assign]
        exit_code=0,
        stdout="1 passed\n",
        stderr="",
        truncated=False,
        timed_out=False,
        cleanup_ok=True,
        container_name="mock-sbx",
        command=("docker", "run"),
    )
    verifier = SentinelVerifier(git_tools=git, sandbox_controller=ctrl, run_ruff=False)
    repairer = _ScriptedDemoRepairer(ws, git)
    task = TaskItem(
        task_id="T-001",
        title="Implement c_to_f",
        description="Convert C to F.",
        owner=AgentRole.FORGE,
        acceptance_criteria=["c_to_f(0) == 32"],
        status=TaskStatus.SUBMITTED,
    )
    loop = SelfHealingLoop(
        task=task,
        acceptance_suite=_suite("T-001", "test_c_to_f.py", _ACCEPTANCE_CODE, "c_to_f"),
        regression_suites=[_suite("T-000", "test_reg_add.py", _REGRESSION_CODE, "add")],
        verifier=verifier,
        repairer=repairer,
        git_tools=git,
        store=store,
    )
    resumed = asyncio.run(loop.resume(run_id))
    return {
        "mode": "UNIT/LOCAL_SMOKE_ONLY",
        "resumed_state": resumed.state.value,
        "repairer_calls_on_resume": repairer.calls,
        "attempts_used": resumed.attempts_used,
        "final_verified_commit_sha": resumed.final_verified_commit_sha,
    }


def run_repair_smoke(
    *,
    project_root: Path,
    confirm_live_docker: bool = False,
    check_groq_repair: bool = False,
    dotenv_rel: str = ".env",
    keep: bool = False,
) -> dict[str, Any]:
    """Run Phase 8 bounded self-healing verification."""
    base_dir = resolve_workspace_path(
        f".forgezero/tmp/phase8_smoke_{uuid.uuid4().hex[:8]}",
        project_root,
    )
    repo_dir = base_dir / "repo"
    repairs_dir = base_dir / "repairs"
    repo_dir.mkdir(parents=True, exist_ok=True)

    try:
        git = GitTools(repo_dir, workspace_root=project_root)
        ws = WorkspaceTools(repo_dir, workspace_root=project_root)
        assert git.init_repo()["ok"] is True

        # Commit A: add() works, c_to_f() is buggy (wrong formula & missing ValueError)
        ws.write_file(
            "calc.py",
            (
                '"""Calculator and temperature helpers."""\n\n\n'
                "def add(a: int, b: int) -> int:\n"
                "    return a + b\n\n\n"
                "def c_to_f(celsius: float) -> float:\n"
                "    return celsius + 32.0\n"
            ),
        )
        sha_a = str(git.git_commit("Commit A: buggy c_to_f")["commit_sha"])

        task = TaskItem(
            task_id="T-001",
            title="Fix c_to_f conversion",
            description=(
                "Fix c_to_f(celsius: float) -> float in calc.py to compute (celsius * 9/5) + 32 "
                "and raise ValueError when celsius < -273.15, while preserving add(a, b)."
            ),
            owner=AgentRole.FORGE,
            acceptance_criteria=[
                "c_to_f(0.0) == 32.0 and c_to_f(100.0) == 212.0",
                "c_to_f(-273.16) raises ValueError",
                "add(a, b) regression tests continue to pass",
            ],
            status=TaskStatus.SUBMITTED,
        )
        plan = TaskPlan(plan_id="phase8-smoke", goal="Repair c_to_f.", tasks=[task])
        tracker = TaskTracker(plan)
        store = RepairStore(repairs_dir, workspace_root=project_root)

        acc_suite = _suite("T-001", "test_c_to_f.py", _ACCEPTANCE_CODE, "c_to_f works")
        reg_suite = _suite("T-000", "test_regression_add.py", _REGRESSION_CODE, "add works")

        policy = (
            SandboxPolicy(allow_execution=True, timeout_seconds=20.0)
            if confirm_live_docker
            else SandboxPolicy()
        )
        ctrl = SandboxController(project_root, policy=policy)
        verifier = SentinelVerifier(git_tools=git, sandbox_controller=ctrl, run_ruff=True)

        gateway: InferenceGateway | None = None
        if check_groq_repair:
            dotenv_path = resolve_workspace_path(dotenv_rel, project_root)
            base_cfg = load_inference_config(
                os.environ,
                dotenv_path=dotenv_path if dotenv_path.is_file() else None,
                workspace_root=project_root,
                prefer_dotenv=True,
            )
            cfg = GroqInferenceConfig(
                api_key=base_cfg.api_key,
                provider=base_cfg.provider,
                model=base_cfg.model,
                api_base_url=base_cfg.api_base_url,
                max_requests_per_run=10,
                max_tokens_per_run=20000,
                max_output_tokens=1024,
                max_run_seconds=180.0,
                max_tool_calls_per_request=10,
            )
            gateway = InferenceGateway(cfg)
            forge_tools = build_role_tool_registry(
                AgentRole.FORGE,
                task_workspace=repo_dir,
                workspace_root=project_root,
                controller=ctrl,
                max_calls_per_run=10,
                include_exec_tools=False,
            )
            repairer: Any = ForgeRepairer(
                gateway=gateway,
                git_tools=git,
                forge_tools=forge_tools,
            )
            repair_mode = "groq_autonomous"
        else:
            repairer = _ScriptedDemoRepairer(ws, git)
            repair_mode = "scripted_demo"

        async def _execute() -> RepairRunState:
            try:
                loop = SelfHealingLoop(
                    task=task,
                    acceptance_suite=acc_suite,
                    regression_suites=[reg_suite],
                    verifier=verifier,
                    repairer=repairer,
                    git_tools=git,
                    store=store,
                    tracker=tracker,
                    max_attempts=2,
                )
                return await loop.run(
                    run_id="phase8-smoke-01",
                    correlation_id="corr-phase8",
                    initial_commit_sha=sha_a,
                )
            finally:
                if gateway is not None:
                    await gateway.aclose()

        run_state = asyncio.run(_execute())
        recovery_info = _run_offline_recovery_smoke(project_root, base_dir)

        overall_status = (
            "LIVE_VERIFIED"
            if confirm_live_docker and run_state.state == RepairState.REPAIRED_AND_VERIFIED
            else run_state.state.value
        )

        report: dict[str, Any] = {
            "phase": "PHASE_8",
            "default_allow_execution": SandboxPolicy().allow_execution,
            "confirm_live_docker": confirm_live_docker,
            "repair_mode": repair_mode,
            "state": run_state.state.value,
            "initial_commit_sha": sha_a,
            "final_verified_commit_sha": run_state.final_verified_commit_sha,
            "attempts_used": run_state.attempts_used,
            "task_status": task.status.value,
            "handoff_count": len(run_state.handoff_log),
            "attempts": [a.model_dump(mode="json") for a in run_state.attempts],
            "offline_recovery_smoke": recovery_info,
            "status": overall_status,
        }
        if gateway is not None:
            snap = gateway.budget.snapshot()
            report["groq_usage"] = {
                "requests_succeeded": snap.requests_succeeded,
                "total_tokens": snap.total_tokens,
                "elapsed_seconds": round(snap.elapsed_seconds, 3),
            }
        return report
    finally:
        if not keep:
            shutil.rmtree(base_dir, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify ForgeZero Phase 8 self-healing loop.")
    parser.add_argument("--confirm-live-docker", action="store_true")
    parser.add_argument("--check-groq-repair", action="store_true")
    parser.add_argument("--dotenv", default=".env")
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--write-report", default=None)
    args = parser.parse_args()

    root = Path.cwd().resolve()
    report = run_repair_smoke(
        project_root=root,
        confirm_live_docker=args.confirm_live_docker,
        check_groq_repair=args.check_groq_repair,
        dotenv_rel=args.dotenv,
        keep=args.keep,
    )

    if args.write_report:
        out_path = resolve_workspace_path(Path(args.write_report), root)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
