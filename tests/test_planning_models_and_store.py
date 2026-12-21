"""Unit tests for Phase 6 planning models, DAG validation, and TaskStore."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from forgezero.agents.roles import AgentRole
from forgezero.paths import WorkspaceBoundaryError
from forgezero.planning.models import TaskItem, TaskPlan, TaskPlanDraft, TaskStatus
from forgezero.planning.store import TaskStore, TaskStoreError


def _sample_tasks() -> list[TaskItem]:
    return [
        TaskItem(
            task_id="T-001",
            title="Design module contract",
            description="Define API surface and error handling.",
            owner=AgentRole.ATLAS,
            acceptance_criteria=["Contract documented"],
            depends_on=[],
        ),
        TaskItem(
            task_id="T-002",
            title="Implement module",
            description="Implement feature and unit tests.",
            owner=AgentRole.FORGE,
            acceptance_criteria=["Tests pass", "Lint clean"],
            depends_on=["T-001"],
        ),
    ]


def test_task_id_and_plan_id_validation() -> None:
    with pytest.raises(ValidationError):
        TaskItem(
            task_id="BAD-1",
            title="Invalid id",
            description="Should fail task_id regex.",
            owner=AgentRole.FORGE,
            acceptance_criteria=["Criterion"],
        )

    with pytest.raises(ValidationError):
        TaskPlan(
            plan_id="../escape",
            goal="Valid goal length",
            tasks=_sample_tasks(),
        )


def test_dag_rejects_duplicate_unknown_self_and_cycle_dependencies() -> None:
    t1, t2 = _sample_tasks()

    # Duplicate ID
    with pytest.raises(ValidationError, match="Duplicate task_id"):
        TaskPlan(plan_id="dup-plan", goal="Test duplicate task IDs", tasks=[t1, t1])

    # Unknown dependency
    bad_dep = TaskItem(
        task_id="T-003",
        title="Depends on missing",
        description="References T-999 which does not exist.",
        owner=AgentRole.SENTINEL,
        acceptance_criteria=["Done"],
        depends_on=["T-999"],
    )
    with pytest.raises(ValidationError, match="unknown task_id"):
        TaskPlan(plan_id="missing-dep", goal="Test unknown dependency", tasks=[t1, bad_dep])

    # Self dependency
    self_dep = TaskItem(
        task_id="T-001",
        title="Self loop",
        description="Depends on itself.",
        owner=AgentRole.ATLAS,
        acceptance_criteria=["Done"],
        depends_on=["T-001"],
    )
    with pytest.raises(ValidationError, match="cannot depend on itself"):
        TaskPlan(plan_id="self-dep", goal="Test self dependency", tasks=[self_dep])

    # Cycle: T-001 -> T-002 -> T-001
    c1 = t1.model_copy(update={"depends_on": ["T-002"]})
    with pytest.raises(ValidationError, match="Dependency cycle"):
        TaskPlan(plan_id="cycle-plan", goal="Test cycle detection", tasks=[c1, t2])

    # Duplicate entry inside a single task's depends_on list
    with pytest.raises(ValidationError, match="Duplicate dependency"):
        TaskItem(
            task_id="T-003",
            title="Duplicate dep",
            description="Repeats T-001 in depends_on.",
            owner=AgentRole.SENTINEL,
            acceptance_criteria=["Done"],
            depends_on=["T-001", "T-001"],
        )

    with pytest.raises(ValidationError, match="Duplicate dependency"):
        TaskPlanDraft.model_validate(
            {
                "summary": "Duplicate dep in draft.",
                "tasks": [
                    {
                        "task_id": "T-001",
                        "title": "Plan work",
                        "description": "Break down requirements.",
                        "owner": "ATLAS",
                        "acceptance_criteria": ["Plan ready"],
                        "depends_on": [],
                    },
                    {
                        "task_id": "T-002",
                        "title": "Build work",
                        "description": "Implement module.",
                        "owner": "FORGE",
                        "acceptance_criteria": ["Module built"],
                        "depends_on": ["T-001", "T-001"],
                    },
                ],
            }
        )


def test_draft_conversion_sets_pending_status() -> None:
    draft = TaskPlanDraft.model_validate(
        {
            "summary": "Build feature safely.",
            "tasks": [
                {
                    "task_id": "T-001",
                    "title": "Plan work",
                    "description": "Break down requirements.",
                    "owner": "ATLAS",
                    "acceptance_criteria": ["Plan ready"],
                    "depends_on": [],
                }
            ],
        }
    )
    plan = draft.to_task_plan(plan_id="draft-01", goal="Build a calculator")
    assert plan.tasks[0].status == TaskStatus.PENDING
    assert plan.tasks[0].owner == AgentRole.ATLAS


def test_task_store_atomic_roundtrip_and_boundary(tmp_path: Path) -> None:
    store = TaskStore(tmp_path)
    plan = TaskPlan(plan_id="demo-plan", goal="Build and verify module", tasks=_sample_tasks())
    saved_path = store.save(plan)

    assert saved_path.is_file()
    assert saved_path.parent == (tmp_path / ".forgezero" / "tasks").resolve()
    assert store.exists("demo-plan")
    assert store.list_plan_ids() == ["demo-plan"]

    loaded = store.load("demo-plan")
    assert loaded.plan_id == "demo-plan"
    assert [t.task_id for t in loaded.tasks] == ["T-001", "T-002"]

    assert store.delete("demo-plan") is True
    assert store.exists("demo-plan") is False

    with pytest.raises(TaskStoreError):
        store.save(plan.model_copy(update={"plan_id": "bad/../id"}))

    with pytest.raises(WorkspaceBoundaryError):
        TaskStore(tmp_path, relative_dir="../outside")
