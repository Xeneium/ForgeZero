"""Unit tests for Phase 6 TaskTracker lifecycle and dependency enforcement."""

from __future__ import annotations

from pathlib import Path

import pytest

from forgezero.agents.roles import AgentRole
from forgezero.planning.models import TaskItem, TaskPlan, TaskStatus
from forgezero.planning.store import TaskStore
from forgezero.planning.tracker import TaskTracker, TaskTransitionError


def _three_step_plan() -> TaskPlan:
    return TaskPlan(
        plan_id="tracker-demo",
        goal="Implement and verify a module",
        tasks=[
            TaskItem(
                task_id="T-001",
                title="Specify interface",
                description="Define interface and edge cases.",
                owner=AgentRole.ATLAS,
                acceptance_criteria=["Spec written"],
                depends_on=[],
            ),
            TaskItem(
                task_id="T-002",
                title="Implement feature",
                description="Write code and unit tests.",
                owner=AgentRole.FORGE,
                acceptance_criteria=["Tests pass"],
                depends_on=["T-001"],
            ),
            TaskItem(
                task_id="T-003",
                title="Verify implementation",
                description="Run independent QA checks.",
                owner=AgentRole.SENTINEL,
                acceptance_criteria=["QA passed"],
                depends_on=["T-002"],
            ),
        ],
    )


def test_lifecycle_and_dependency_unlocking(tmp_path: Path) -> None:
    store = TaskStore(tmp_path)
    tracker = TaskTracker(_three_step_plan(), store=store)

    promoted = tracker.refresh_ready()
    assert promoted == ["T-001"]
    assert tracker.next_delegatable_task().task_id == "T-001"

    # T-002 cannot be assigned while T-001 is not VERIFIED (even if status were READY)
    with pytest.raises(TaskTransitionError, match="unverified dependencies"):
        tracker.assign_task("T-002", AgentRole.FORGE)

    # Non-ATLAS actor cannot assign tasks
    with pytest.raises(TaskTransitionError, match="expected ATLAS"):
        tracker.assign_task("T-001", AgentRole.ATLAS, actor=AgentRole.FORGE)

    # Complete T-001 (SENTINEL-only verification)
    tracker.assign_task("T-001", AgentRole.ATLAS)
    tracker.start_task("T-001", actor=AgentRole.ATLAS)
    tracker.submit_task("T-001", actor=AgentRole.ATLAS)
    with pytest.raises(TaskTransitionError, match="expected SENTINEL"):
        tracker.record_verification("T-001", passed=True, verifier=AgentRole.ATLAS)
    tracker.record_verification("T-001", passed=True, verifier=AgentRole.SENTINEL)

    # T-002 should now be READY
    assert [t.task_id for t in tracker.next_ready_tasks()] == ["T-002"]

    # Request changes on T-002 then re-submit and verify
    tracker.assign_task("T-002", AgentRole.FORGE)
    tracker.start_task("T-002", actor=AgentRole.FORGE)
    tracker.submit_task("T-002", commit_sha="abc1234", actor=AgentRole.FORGE)

    # FORGE cannot self-verify
    with pytest.raises(TaskTransitionError, match="not authorized to verify"):
        tracker.record_verification("T-002", passed=True, verifier=AgentRole.FORGE)

    tracker.record_verification(
        "T-002",
        passed=False,
        notes="Missing edge-case test",
        verifier=AgentRole.SENTINEL,
    )
    assert tracker.plan.get_task("T-002").status == TaskStatus.CHANGES_REQUESTED

    tracker.start_task("T-002", actor=AgentRole.FORGE)
    assert tracker.plan.get_task("T-002").attempt_count == 2
    tracker.submit_task("T-002", commit_sha="def5678", actor=AgentRole.FORGE)
    tracker.record_verification("T-002", passed=True, verifier=AgentRole.SENTINEL)

    # T-003 unlocked
    assert [t.task_id for t in tracker.next_ready_tasks()] == ["T-003"]
    tracker.assign_task("T-003", AgentRole.SENTINEL)
    tracker.start_task("T-003", actor=AgentRole.SENTINEL)
    tracker.submit_task("T-003", actor=AgentRole.SENTINEL)
    tracker.record_verification("T-003", passed=True, verifier=AgentRole.SENTINEL)

    assert tracker.is_plan_complete() is True
    progress = tracker.progress()
    assert progress.completed_count == 3
    assert progress.remaining_count == 0
    assert "3/3 verified" in tracker.format_progress_summary()

    reloaded = store.load("tracker-demo")
    assert reloaded.get_task("T-002").last_commit_sha == "def5678"


def test_role_mismatch_block_unblock_and_cancel() -> None:
    tracker = TaskTracker(_three_step_plan())
    tracker.refresh_ready()

    with pytest.raises(TaskTransitionError, match="owned by ATLAS"):
        tracker.assign_task("T-001", AgentRole.FORGE)

    tracker.block_task("T-002", "Waiting for dependency clarification")
    assert tracker.plan.get_task("T-002").status == TaskStatus.BLOCKED
    assert tracker.progress().blocked_count == 1

    tracker.unblock_task("T-002")
    assert tracker.plan.get_task("T-002").status == TaskStatus.PENDING

    tracker.cancel_task("T-003", reason="Scope reduced")
    assert tracker.plan.get_task("T-003").status == TaskStatus.CANCELLED
