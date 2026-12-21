"""Phase 7 proof script: SENTINEL rejects buggy commit A and approves fixed commit B."""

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
from forgezero.sandbox import SandboxController
from forgezero.sandbox_policy import SandboxPolicy
from forgezero.tools.git_ops import GitTools
from forgezero.tools.workspace import WorkspaceTools
from forgezero.verification import (
    GeneratedAcceptanceSuite,
    SentinelTestGenerator,
    SentinelVerifier,
    VerificationStatus,
    build_verification_handoff,
)

_OFFLINE_ACCEPTANCE_CODE = '''"""Independent acceptance tests for temperature converter."""

import pytest

from temp_conv import c_to_f, f_to_c


def test_freezing_and_boiling_points() -> None:
    assert c_to_f(0.0) == pytest.approx(32.0)
    assert c_to_f(100.0) == pytest.approx(212.0)
    assert f_to_c(32.0) == pytest.approx(0.0)
    assert f_to_c(212.0) == pytest.approx(100.0)


def test_below_absolute_zero_raises_value_error() -> None:
    with pytest.raises(ValueError):
        c_to_f(-273.16)
    with pytest.raises(ValueError):
        f_to_c(-459.68)
'''


def _build_demo_task() -> TaskItem:
    return TaskItem(
        task_id="T-001",
        title="Implement temperature converter",
        description=(
            "Implement c_to_f(celsius: float) -> float and f_to_c(fahrenheit: float) -> float "
            "in temp_conv.py, raising ValueError below absolute zero (-273.15 C / -459.67 F)."
        ),
        owner=AgentRole.FORGE,
        acceptance_criteria=[
            "c_to_f converts 0 C to 32 F and 100 C to 212 F",
            "f_to_c converts 32 F to 0 C and 212 F to 100 C",
            "Inputs below absolute zero raise ValueError",
        ],
        status=TaskStatus.SUBMITTED,
    )


async def _generate_groq_suite(
    *,
    project_root: Path,
    dotenv_rel: str,
    task: TaskItem,
) -> tuple[GeneratedAcceptanceSuite, dict[str, Any]]:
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
        max_requests_per_run=2,
        max_tokens_per_run=4000,
        max_output_tokens=2048,
        max_run_seconds=60.0,
    )
    gateway = InferenceGateway(cfg)
    try:
        gen = SentinelTestGenerator(gateway)
        suite, res = await gen.generate_for_task(
            task=task,
            public_interface=(
                "Module `temp_conv.py` exposing `c_to_f(celsius: float) -> float` "
                "and `f_to_c(fahrenheit: float) -> float`."
            ),
        )
        return suite, {
            "status": "LIVE_VERIFIED",
            "model": res.model,
            "test_filename": suite.test_filename,
            "test_code_sha256": suite.code_sha256,
            "total_tokens": res.total_tokens,
            "duration_seconds": round(res.duration_seconds, 3),
        }
    finally:
        await gateway.aclose()


def run_sentinel_smoke(
    *,
    project_root: Path,
    confirm_live_docker: bool = False,
    check_groq_tests: bool = False,
    dotenv_rel: str = ".env",
    keep: bool = False,
) -> dict[str, Any]:
    """Run SENTINEL verification across Commit A (buggy) and Commit B (fixed)."""
    base_dir = resolve_workspace_path(
        f".forgezero/tmp/phase7_smoke_{uuid.uuid4().hex[:8]}",
        project_root,
    )
    repo_dir = base_dir / "repo"
    repo_dir.mkdir(parents=True, exist_ok=True)

    try:
        task = _build_demo_task()
        plan = TaskPlan(
            plan_id="phase7-smoke",
            goal="Verify temperature converter commits.",
            tasks=[task],
        )
        tracker = TaskTracker(plan)

        git = GitTools(repo_dir, workspace_root=project_root)
        ws = WorkspaceTools(repo_dir, workspace_root=project_root)
        assert git.init_repo()["ok"] is True

        # Commit A: buggy implementation (missing absolute-zero check)
        ws.write_file(
            "temp_conv.py",
            (
                '"""Temperature conversion helpers."""\n\n\n'
                "def c_to_f(celsius: float) -> float:\n"
                "    return (celsius * 9.0 / 5.0) + 32.0\n\n\n"
                "def f_to_c(fahrenheit: float) -> float:\n"
                "    return (fahrenheit - 32.0) * 5.0 / 9.0\n"
            ),
        )
        c_a = git.git_commit("Commit A: initial converter without bounds check")
        assert c_a["ok"] is True
        sha_a = str(c_a["commit_sha"])

        # Commit B: fixed implementation
        ws.write_file(
            "temp_conv.py",
            (
                '"""Temperature conversion helpers."""\n\n\n'
                "def c_to_f(celsius: float) -> float:\n"
                "    if celsius < -273.15:\n"
                '        raise ValueError("Below absolute zero")\n'
                "    return (celsius * 9.0 / 5.0) + 32.0\n\n\n"
                "def f_to_c(fahrenheit: float) -> float:\n"
                "    if fahrenheit < -459.67:\n"
                '        raise ValueError("Below absolute zero")\n'
                "    return (fahrenheit - 32.0) * 5.0 / 9.0\n"
            ),
        )
        c_b = git.git_commit("Commit B: add absolute zero validation")
        assert c_b["ok"] is True
        sha_b = str(c_b["commit_sha"])

        # Dirty uncommitted edit after Commit B (must be ignored by exact-commit snapshot)
        ws.write_file("temp_conv.py", "def c_to_f(celsius: float) -> float:\n    return 9999.0\n")

        groq_info: dict[str, Any] | None = None
        if check_groq_tests:
            suite, groq_info = asyncio.run(
                _generate_groq_suite(
                    project_root=project_root,
                    dotenv_rel=dotenv_rel,
                    task=task,
                )
            )
        else:
            suite = GeneratedAcceptanceSuite(
                task_id=task.task_id,
                test_filename="test_temp_conv_acceptance.py",
                test_code=_OFFLINE_ACCEPTANCE_CODE,
                criteria_covered=list(task.acceptance_criteria),
                code_sha256=hashlib.sha256(_OFFLINE_ACCEPTANCE_CODE.encode("utf-8")).hexdigest(),
            )

        policy = (
            SandboxPolicy(allow_execution=True, timeout_seconds=20.0)
            if confirm_live_docker
            else SandboxPolicy()
        )
        ctrl = SandboxController(project_root, policy=policy)
        verifier = SentinelVerifier(
            git_tools=git,
            sandbox_controller=ctrl,
            run_ruff=True,
        )

        verdict_a = verifier.verify_commit(
            task=task,
            commit_sha=sha_a,
            acceptance_suite=suite,
            tracker=tracker,
        )
        status_after_a = task.status.value

        # Re-submit task for Commit B if Commit A moved it to CHANGES_REQUESTED
        if task.status == TaskStatus.CHANGES_REQUESTED:
            tracker.start_task(task.task_id, actor=AgentRole.FORGE)
            tracker.submit_task(task.task_id, commit_sha=sha_b, actor=AgentRole.FORGE)

        verdict_b = verifier.verify_commit(
            task=task,
            commit_sha=sha_b,
            acceptance_suite=suite,
            tracker=tracker,
        )
        status_after_b = task.status.value

        _, handoff_a = build_verification_handoff(verdict=verdict_a, correlation_id="corr-p7-a")
        _, handoff_b = build_verification_handoff(verdict=verdict_b, correlation_id="corr-p7-b")

        if confirm_live_docker and (
            verdict_a.status == VerificationStatus.APPROVED
            and verdict_b.status == VerificationStatus.APPROVED
        ):
            overall_status = "UNEXPECTED_APPROVAL_ON_BUGGY_COMMIT"
        elif (
            confirm_live_docker
            and verdict_a.status == VerificationStatus.REJECTED
            and verdict_b.status == VerificationStatus.APPROVED
        ):
            overall_status = "LIVE_VERIFIED"
        elif verdict_a.status == VerificationStatus.EXECUTION_BLOCKED:
            overall_status = "EXECUTION_BLOCKED"
        else:
            overall_status = f"PARTIAL_{verdict_a.status.value}_{verdict_b.status.value}"

        report: dict[str, Any] = {
            "phase": "PHASE_7",
            "default_allow_execution": SandboxPolicy().allow_execution,
            "confirm_live_docker": confirm_live_docker,
            "test_suite_source": "groq" if check_groq_tests else "offline_deterministic",
            "test_file": suite.test_filename,
            "test_code_sha256": suite.code_sha256,
            "commit_a": {
                "sha": sha_a,
                "verdict": verdict_a.status.value,
                "approved": verdict_a.approved,
                "task_status_after": status_after_a,
                "defect_count": (
                    len(verdict_a.defect_report.defects) if verdict_a.defect_report else 0
                ),
                "handoff_bytes": len(handoff_a.encode("utf-8")),
            },
            "commit_b": {
                "sha": sha_b,
                "verdict": verdict_b.status.value,
                "approved": verdict_b.approved,
                "task_status_after": status_after_b,
                "defect_count": (
                    len(verdict_b.defect_report.defects) if verdict_b.defect_report else 0
                ),
                "handoff_bytes": len(handoff_b.encode("utf-8")),
            },
            "status": overall_status,
        }
        if groq_info is not None:
            report["groq_test_generation"] = groq_info
        return report
    finally:
        if not keep:
            shutil.rmtree(base_dir, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify ForgeZero Phase 7 SENTINEL engine.")
    parser.add_argument("--confirm-live-docker", action="store_true")
    parser.add_argument("--check-groq-tests", action="store_true")
    parser.add_argument("--dotenv", default=".env")
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--write-report", default=None)
    args = parser.parse_args()

    root = Path.cwd().resolve()
    report = run_sentinel_smoke(
        project_root=root,
        confirm_live_docker=args.confirm_live_docker,
        check_groq_tests=args.check_groq_tests,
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
