"""Domain models and DAG validation for ForgeZero Phase 6 planning."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from forgezero.agents.roles import AgentRole

TASK_ID_PATTERN = re.compile(r"^T-\d{3,}$")
PLAN_ID_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{1,63}$")


def utc_now() -> datetime:
    """Return a timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class TaskStatus(StrEnum):
    """Enforced lifecycle states for a planned ForgeZero task."""

    PENDING = "PENDING"
    READY = "READY"
    ASSIGNED = "ASSIGNED"
    IN_PROGRESS = "IN_PROGRESS"
    SUBMITTED = "SUBMITTED"
    VERIFIED = "VERIFIED"
    CHANGES_REQUESTED = "CHANGES_REQUESTED"
    BLOCKED = "BLOCKED"
    CANCELLED = "CANCELLED"


TERMINAL_STATUSES: frozenset[TaskStatus] = frozenset({TaskStatus.VERIFIED, TaskStatus.CANCELLED})


def _validate_task_id(value: str) -> str:
    cleaned = value.strip()
    if not TASK_ID_PATTERN.fullmatch(cleaned):
        raise ValueError(f"Invalid task_id {value!r}; expected format like 'T-001'.")
    return cleaned


def _validate_plan_id(value: str) -> str:
    cleaned = value.strip()
    if not PLAN_ID_PATTERN.fullmatch(cleaned):
        raise ValueError(
            f"Invalid plan_id {value!r}; expected 2-64 chars of [a-zA-Z0-9_-] "
            "starting alphanumeric."
        )
    return cleaned


def _validate_dag(tasks: list[TaskItem] | list[TaskDraftItem]) -> None:
    """Ensure task IDs are unique, dependencies exist, and the graph is acyclic."""
    by_id: dict[str, TaskItem | TaskDraftItem] = {}
    for task in tasks:
        if task.task_id in by_id:
            raise ValueError(f"Duplicate task_id {task.task_id!r} in plan.")
        by_id[task.task_id] = task

    for task in tasks:
        for dep_id in task.depends_on:
            if dep_id == task.task_id:
                raise ValueError(f"Task {task.task_id!r} cannot depend on itself.")
            if dep_id not in by_id:
                raise ValueError(f"Task {task.task_id!r} depends on unknown task_id {dep_id!r}.")

    # 0 = unvisited, 1 = visiting, 2 = visited
    state: dict[str, int] = {task_id: 0 for task_id in by_id}

    def dfs(node_id: str) -> None:
        state[node_id] = 1
        for dep_id in by_id[node_id].depends_on:
            dep_state = state[dep_id]
            if dep_state == 1:
                raise ValueError(f"Dependency cycle detected involving {node_id!r} and {dep_id!r}.")
            if dep_state == 0:
                dfs(dep_id)
        state[node_id] = 2

    for task_id in by_id:
        if state[task_id] == 0:
            dfs(task_id)


class TaskItem(BaseModel):
    """A single tracked unit of work inside a TaskPlan."""

    model_config = ConfigDict(extra="forbid")

    task_id: str
    title: str = Field(min_length=3, max_length=200)
    description: str = Field(min_length=5, max_length=4000)
    owner: AgentRole
    acceptance_criteria: list[str] = Field(min_length=1, max_length=20)
    depends_on: list[str] = Field(default_factory=list)
    status: TaskStatus = TaskStatus.PENDING
    assigned_to: AgentRole | None = None
    attempt_count: int = Field(default=0, ge=0)
    last_commit_sha: str | None = Field(default=None, max_length=64)
    verification_notes: str | None = Field(default=None, max_length=2000)
    blocked_reason: str | None = Field(default=None, max_length=1000)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @field_validator("task_id")
    @classmethod
    def _check_task_id(cls, value: str) -> str:
        return _validate_task_id(value)

    @field_validator("depends_on")
    @classmethod
    def _check_depends_on(cls, values: list[str]) -> list[str]:
        seen: set[str] = set()
        normalized: list[str] = []
        for item in values:
            tid = _validate_task_id(item)
            if tid in seen:
                raise ValueError(f"Duplicate dependency {tid!r} in depends_on.")
            seen.add(tid)
            normalized.append(tid)
        return normalized

    @field_validator("acceptance_criteria")
    @classmethod
    def _check_criteria(cls, values: list[str]) -> list[str]:
        cleaned = [item.strip() for item in values if item and item.strip()]
        if not cleaned:
            raise ValueError("acceptance_criteria must contain at least one non-empty item.")
        return cleaned


class TaskPlan(BaseModel):
    """A dependency-ordered, persisted plan for a ForgeZero goal."""

    model_config = ConfigDict(extra="forbid")

    plan_id: str
    goal: str = Field(min_length=5, max_length=4000)
    summary: str = Field(default="", max_length=2000)
    tasks: list[TaskItem] = Field(min_length=1, max_length=100)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @field_validator("plan_id")
    @classmethod
    def _check_plan_id(cls, value: str) -> str:
        return _validate_plan_id(value)

    @model_validator(mode="after")
    def _validate_plan_graph(self) -> Self:
        _validate_dag(self.tasks)
        return self

    def task_map(self) -> dict[str, TaskItem]:
        """Return a lookup mapping of task_id to TaskItem."""
        return {task.task_id: task for task in self.tasks}

    def get_task(self, task_id: str) -> TaskItem:
        """Return a task by ID or raise KeyError if not found."""
        for task in self.tasks:
            if task.task_id == task_id:
                return task
        raise KeyError(f"Task {task_id!r} not found in plan {self.plan_id!r}.")


class TaskDraftItem(BaseModel):
    """Structured LLM output schema for a single planned task."""

    model_config = ConfigDict(extra="forbid")

    task_id: str
    title: str = Field(min_length=3, max_length=200)
    description: str = Field(min_length=5, max_length=4000)
    owner: AgentRole
    acceptance_criteria: list[str] = Field(min_length=1, max_length=20)
    depends_on: list[str] = Field(default_factory=list)

    @field_validator("task_id")
    @classmethod
    def _check_task_id(cls, value: str) -> str:
        return _validate_task_id(value)

    @field_validator("depends_on")
    @classmethod
    def _check_depends_on(cls, values: list[str]) -> list[str]:
        seen: set[str] = set()
        normalized: list[str] = []
        for item in values:
            tid = _validate_task_id(item)
            if tid in seen:
                raise ValueError(f"Duplicate dependency {tid!r} in depends_on.")
            seen.add(tid)
            normalized.append(tid)
        return normalized

    @field_validator("acceptance_criteria")
    @classmethod
    def _check_criteria(cls, values: list[str]) -> list[str]:
        cleaned = [item.strip() for item in values if item and item.strip()]
        if not cleaned:
            raise ValueError("acceptance_criteria must contain at least one non-empty item.")
        return cleaned


class TaskPlanDraft(BaseModel):
    """Structured LLM output schema returned by AtlasPlanner."""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=5, max_length=2000)
    tasks: list[TaskDraftItem] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def _validate_draft_graph(self) -> Self:
        _validate_dag(self.tasks)
        return self

    def to_task_plan(self, *, plan_id: str, goal: str) -> TaskPlan:
        """Convert this validated draft into a persisted TaskPlan."""
        now = utc_now()
        items = [
            TaskItem(
                task_id=item.task_id,
                title=item.title.strip(),
                description=item.description.strip(),
                owner=item.owner,
                acceptance_criteria=item.acceptance_criteria,
                depends_on=item.depends_on,
                status=TaskStatus.PENDING,
                created_at=now,
                updated_at=now,
            )
            for item in self.tasks
        ]
        return TaskPlan(
            plan_id=plan_id,
            goal=goal.strip(),
            summary=self.summary.strip(),
            tasks=items,
            created_at=now,
            updated_at=now,
        )


class PlanProgress(BaseModel):
    """Aggregated progress snapshot for a TaskPlan."""

    model_config = ConfigDict(extra="forbid")

    plan_id: str
    total: int
    counts_by_status: dict[str, int]
    completed_count: int
    remaining_count: int
    blocked_count: int
    ready_task_ids: list[str]
    is_complete: bool
