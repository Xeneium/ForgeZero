"""Lifecycle state machine and progress tracking for ForgeZero TaskPlans."""

from __future__ import annotations

from forgezero.agents.roles import AgentRole
from forgezero.planning.models import (
    TERMINAL_STATUSES,
    PlanProgress,
    TaskItem,
    TaskPlan,
    TaskStatus,
    utc_now,
)
from forgezero.planning.store import TaskStore


class TaskTransitionError(ValueError):
    """Raised when a task lifecycle transition violates dependency or role rules."""


class TaskTracker:
    """Enforces task lifecycle transitions, dependency readiness, and progress reporting."""

    def __init__(self, plan: TaskPlan, *, store: TaskStore | None = None) -> None:
        self.plan = plan
        self.store = store

    def _persist(self) -> None:
        self.plan.updated_at = utc_now()
        if self.store is not None:
            self.store.save(self.plan)

    def _get(self, task_id: str) -> TaskItem:
        try:
            return self.plan.get_task(task_id)
        except KeyError as exc:
            raise TaskTransitionError(str(exc)) from exc

    def _all_dependencies_verified(self, task: TaskItem) -> bool:
        tasks_by_id = self.plan.task_map()
        return all(tasks_by_id[dep_id].status == TaskStatus.VERIFIED for dep_id in task.depends_on)

    def refresh_ready(self) -> list[str]:
        """Promote PENDING tasks with all dependencies VERIFIED to READY."""
        promoted: list[str] = []
        changed = False
        now = utc_now()
        for task in self.plan.tasks:
            if task.status == TaskStatus.PENDING and self._all_dependencies_verified(task):
                task.status = TaskStatus.READY
                task.updated_at = now
                promoted.append(task.task_id)
                changed = True
        if changed:
            self._persist()
        return promoted

    def next_ready_tasks(self, *, owner: AgentRole | None = None) -> list[TaskItem]:
        """Refresh readiness and return all READY tasks (optionally filtered by owner)."""
        self.refresh_ready()
        ready = [task for task in self.plan.tasks if task.status == TaskStatus.READY]
        if owner is not None:
            ready = [task for task in ready if task.owner == owner]
        return ready

    def next_delegatable_task(self, *, owner: AgentRole | None = None) -> TaskItem | None:
        """Return the next READY task in plan order, or None if none are ready."""
        ready = self.next_ready_tasks(owner=owner)
        return ready[0] if ready else None

    def assign_task(
        self,
        task_id: str,
        assignee: AgentRole,
        *,
        actor: AgentRole = AgentRole.ATLAS,
    ) -> TaskItem:
        """Assign a READY or CHANGES_REQUESTED task to its designated owner."""
        if actor != AgentRole.ATLAS:
            raise TaskTransitionError(
                f"Role {actor.value} is not authorized to assign tasks; expected ATLAS."
            )
        self.refresh_ready()
        task = self._get(task_id)
        if not self._all_dependencies_verified(task):
            raise TaskTransitionError(
                f"Task {task_id!r} has unverified dependencies: {task.depends_on}."
            )
        if task.status not in {TaskStatus.READY, TaskStatus.CHANGES_REQUESTED}:
            raise TaskTransitionError(
                f"Cannot assign task {task_id!r} in status {task.status.value}; "
                "expected READY or CHANGES_REQUESTED."
            )
        if assignee != task.owner:
            raise TaskTransitionError(
                f"Task {task_id!r} is owned by {task.owner.value}, "
                f"cannot assign to {assignee.value}."
            )
        task.status = TaskStatus.ASSIGNED
        task.assigned_to = assignee
        task.blocked_reason = None
        task.updated_at = utc_now()
        self._persist()
        return task

    def start_task(self, task_id: str, *, actor: AgentRole | None = None) -> TaskItem:
        """Move an ASSIGNED or CHANGES_REQUESTED task into IN_PROGRESS."""
        task = self._get(task_id)
        if task.status not in {TaskStatus.ASSIGNED, TaskStatus.CHANGES_REQUESTED}:
            raise TaskTransitionError(
                f"Cannot start task {task_id!r} in status {task.status.value}; "
                "expected ASSIGNED or CHANGES_REQUESTED."
            )
        if actor is not None and actor != task.owner:
            raise TaskTransitionError(
                f"Actor {actor.value} cannot start task {task_id!r} owned by {task.owner.value}."
            )
        task.status = TaskStatus.IN_PROGRESS
        task.assigned_to = task.owner
        task.attempt_count += 1
        task.updated_at = utc_now()
        self._persist()
        return task

    def submit_task(
        self,
        task_id: str,
        *,
        commit_sha: str | None = None,
        notes: str | None = None,
        actor: AgentRole | None = None,
    ) -> TaskItem:
        """Mark an IN_PROGRESS task as SUBMITTED for verification."""
        task = self._get(task_id)
        if task.status != TaskStatus.IN_PROGRESS:
            raise TaskTransitionError(
                f"Cannot submit task {task_id!r} in status {task.status.value}; "
                "expected IN_PROGRESS."
            )
        if actor is not None and actor != task.owner:
            raise TaskTransitionError(
                f"Actor {actor.value} cannot submit task {task_id!r} owned by {task.owner.value}."
            )
        task.status = TaskStatus.SUBMITTED
        if commit_sha is not None:
            task.last_commit_sha = commit_sha.strip() or None
        if notes is not None:
            task.verification_notes = notes.strip() or None
        task.updated_at = utc_now()
        self._persist()
        return task

    def record_verification(
        self,
        task_id: str,
        *,
        passed: bool,
        notes: str = "",
        verifier: AgentRole = AgentRole.SENTINEL,
    ) -> TaskItem:
        """Record SENTINEL-only verification outcome for a SUBMITTED task."""
        if verifier != AgentRole.SENTINEL:
            raise TaskTransitionError(
                f"Role {verifier.value} is not authorized to verify tasks; expected SENTINEL."
            )
        task = self._get(task_id)
        if task.status != TaskStatus.SUBMITTED:
            raise TaskTransitionError(
                f"Cannot verify task {task_id!r} in status {task.status.value}; expected SUBMITTED."
            )
        task.status = TaskStatus.VERIFIED if passed else TaskStatus.CHANGES_REQUESTED
        if notes.strip():
            task.verification_notes = notes.strip()
        task.updated_at = utc_now()
        self._persist()
        if passed:
            self.refresh_ready()
        return task

    def block_task(self, task_id: str, reason: str) -> TaskItem:
        """Mark a non-terminal task as BLOCKED with a reason."""
        task = self._get(task_id)
        if task.status in TERMINAL_STATUSES:
            raise TaskTransitionError(
                f"Cannot block terminal task {task_id!r} in status {task.status.value}."
            )
        cleaned = reason.strip()
        if not cleaned:
            raise TaskTransitionError("Blocking a task requires a non-empty reason.")
        task.status = TaskStatus.BLOCKED
        task.blocked_reason = cleaned
        task.updated_at = utc_now()
        self._persist()
        return task

    def unblock_task(self, task_id: str) -> TaskItem:
        """Return a BLOCKED task to PENDING (and promote to READY if deps are satisfied)."""
        task = self._get(task_id)
        if task.status != TaskStatus.BLOCKED:
            raise TaskTransitionError(
                f"Cannot unblock task {task_id!r} in status {task.status.value}; expected BLOCKED."
            )
        task.status = TaskStatus.PENDING
        task.blocked_reason = None
        task.updated_at = utc_now()
        self._persist()
        self.refresh_ready()
        return task

    def cancel_task(self, task_id: str, reason: str | None = None) -> TaskItem:
        """Cancel a non-terminal task."""
        task = self._get(task_id)
        if task.status in TERMINAL_STATUSES:
            raise TaskTransitionError(
                f"Cannot cancel terminal task {task_id!r} in status {task.status.value}."
            )
        task.status = TaskStatus.CANCELLED
        if reason is not None and reason.strip():
            task.blocked_reason = reason.strip()
        task.updated_at = utc_now()
        self._persist()
        return task

    def is_plan_complete(self) -> bool:
        """Return True when every task is in a terminal state (VERIFIED or CANCELLED)."""
        return all(task.status in TERMINAL_STATUSES for task in self.plan.tasks)

    def progress(self) -> PlanProgress:
        """Compute current counts and readiness snapshot without mutating state."""
        counts: dict[str, int] = {status.value: 0 for status in TaskStatus}
        ready_ids: list[str] = []
        completed = 0
        remaining = 0
        blocked = 0

        for task in self.plan.tasks:
            counts[task.status.value] += 1
            if task.status == TaskStatus.VERIFIED:
                completed += 1
            if task.status not in TERMINAL_STATUSES:
                remaining += 1
            if task.status == TaskStatus.BLOCKED:
                blocked += 1
            if task.status == TaskStatus.READY:
                ready_ids.append(task.task_id)

        return PlanProgress(
            plan_id=self.plan.plan_id,
            total=len(self.plan.tasks),
            counts_by_status=counts,
            completed_count=completed,
            remaining_count=remaining,
            blocked_count=blocked,
            ready_task_ids=ready_ids,
            is_complete=self.is_plan_complete(),
        )

    def format_progress_summary(self) -> str:
        """Render a concise multi-line progress report for the current plan."""
        snap = self.progress()
        lines = [
            f"Plan {snap.plan_id}: {snap.completed_count}/{snap.total} verified, "
            f"{snap.remaining_count} remaining, {snap.blocked_count} blocked, "
            f"complete={snap.is_complete}",
            f"Ready tasks: {', '.join(snap.ready_task_ids) if snap.ready_task_ids else 'none'}",
        ]
        for task in self.plan.tasks:
            deps = ",".join(task.depends_on) if task.depends_on else "-"
            lines.append(
                f"  - {task.task_id} [{task.status.value}] owner={task.owner.value} "
                f"deps={deps} :: {task.title}"
            )
        return "\n".join(lines)
