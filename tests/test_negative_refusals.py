"""Negative refusal tests ensuring ATLAS and FORGE say no to invalid or unsafe requests."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from forgezero.agents.roles import AgentRole
from forgezero.planning.planner import AtlasPlanner, PlanningError
from forgezero.planning.tracker import TaskTracker, TaskTransitionError
from forgezero.sandbox_policy import SandboxPolicy
from forgezero.tools.git_ops import GitTools
from forgezero.tools.workspace import WorkspaceTools


def test_atlas_refuses_empty_or_too_short_specs() -> None:
    gateway = AsyncMock()
    planner = AtlasPlanner(gateway, max_tasks=3)
    for bad_spec in ("", "   ", "hi"):
        with pytest.raises(PlanningError):
            asyncio.run(planner.decompose_goal(plan_id="p-neg", goal=bad_spec))
    gateway.run.assert_not_called()


def test_atlas_refuses_invalid_max_tasks() -> None:
    gateway = AsyncMock()
    planner = AtlasPlanner(gateway)
    with pytest.raises(PlanningError, match="max_tasks"):
        asyncio.run(
            planner.decompose_goal(plan_id="p-neg2", goal="Build a clean ledger", max_tasks=0)
        )
    gateway.run.assert_not_called()


def test_forge_blocks_secret_env_and_windows_trap_access(tmp_path: Path) -> None:
    task_dir = tmp_path / "task"
    task_dir.mkdir()
    ws = WorkspaceTools(task_dir, workspace_root=tmp_path)
    (task_dir / ".env").write_text("SECRET=1\n", encoding="utf-8")
    for forbidden in (".env", ".ENV", ".env.local", "key.secret.json", "CON", "foo.py:ads"):
        read_res = ws.read_file(forbidden)
        assert read_res["ok"] is False
        write_res = ws.write_file(forbidden, "x")
        assert write_res["ok"] is False

    git = GitTools(task_dir, workspace_root=tmp_path)
    assert git.init_repo()["ok"] is True
    commit_res = git.git_commit("Try sneaking .env", paths=[".env"])
    assert commit_res["ok"] is False


def test_architecture_and_verification_locks_preserved() -> None:
    assert SandboxPolicy().allow_execution is False
    from forgezero.planning.models import TaskItem, TaskPlan, TaskStatus

    task = TaskItem(
        task_id="T-001",
        title="Refusal check",
        description="Verify only SENTINEL can record verification.",
        owner=AgentRole.FORGE,
        acceptance_criteria=["Refuses FORGE and ATLAS"],
        status=TaskStatus.SUBMITTED,
    )
    tracker = TaskTracker(TaskPlan(plan_id="refuse-plan", goal="Lock check", tasks=[task]))
    with pytest.raises(TaskTransitionError):
        tracker.record_verification("T-001", passed=True, verifier=AgentRole.FORGE)
    with pytest.raises(TaskTransitionError):
        tracker.record_verification("T-001", passed=True, verifier=AgentRole.ATLAS)
