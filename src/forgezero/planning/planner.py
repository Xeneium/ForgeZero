"""ATLAS autonomous task decomposition and BAND delegation helpers."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Protocol
from uuid import uuid4

from pydantic import BaseModel, ConfigDict

from forgezero.agents.handoffs import HandoffEnvelope, render_band_message
from forgezero.agents.permissions import HandoffType
from forgezero.agents.roles import AgentRole
from forgezero.band.errors import sanitize_band_error
from forgezero.inference.budget import RunBudgetTracker
from forgezero.inference.errors import sanitize_error_message
from forgezero.inference.gateway import InferenceGateway, InferenceResult
from forgezero.inference.history import ConversationSession
from forgezero.planning.models import TaskItem, TaskPlan, TaskPlanDraft
from forgezero.planning.tracker import TaskTracker

ATLAS_PLANNING_SYSTEM_PROMPT = (
    "You are ATLAS, the Architect and Engineering Lead for ForgeZero. "
    "Decompose the user's software specification into an ordered, acyclic set of concrete tasks. "
    "Use sequential task IDs like T-001, T-002, T-003. "
    "Assign each task an explicit owner from ATLAS, FORGE, or SENTINEL: "
    "FORGE MUST own ALL coding, file-creation, implementation, and repair tasks "
    "(never assign implementation tasks to ATLAS or SENTINEL); "
    "ATLAS handles only architecture/specification/coordination; "
    "and SENTINEL handles independent verification/testing. "
    "For any software implementation goal, include at least one FORGE implementation task. "
    "Provide clear, measurable acceptance_criteria for every task and accurate depends_on edges "
    "with zero cycles. Return only the structured plan matching the schema."
)


class PlanningError(RuntimeError):
    """Raised when ATLAS planning or delegation fails safely."""


class BandMessageSender(Protocol):
    """Minimal structural protocol satisfied by BandAgentTransport."""

    async def send_message(
        self,
        room_id: str,
        content: str,
        *,
        mention_ids: tuple[str, ...] = (),
    ) -> str: ...


class DelegationReceipt(BaseModel):
    """Structured record of a task delegation sent through BAND."""

    model_config = ConfigDict(extra="forbid")

    plan_id: str
    task_id: str
    owner: AgentRole
    handoff_id: str
    correlation_id: str
    room_id: str
    message_id: str


class AtlasPlanner:
    """Decomposes generic software specifications into validated TaskPlans via Groq."""

    def __init__(
        self,
        gateway: InferenceGateway,
        *,
        max_output_tokens: int = 2048,
        max_tasks: int | None = None,
        session_id: str = "atlas-planner",
        budgets: Sequence[RunBudgetTracker] = (),
    ) -> None:
        self._gateway = gateway
        self._max_output_tokens = max_output_tokens
        self._max_tasks = max_tasks
        self._budgets = tuple(budgets)
        self._session = ConversationSession(
            session_id=session_id,
            system_prompt=ATLAS_PLANNING_SYSTEM_PROMPT,
            pin_first_turn=True,
        )

    @property
    def session(self) -> ConversationSession:
        """Expose the planner's isolated ConversationSession."""
        return self._session

    async def decompose_goal(
        self,
        *,
        plan_id: str,
        goal: str,
        max_tasks: int | None = None,
        extra_secrets: Iterable[str] = (),
    ) -> tuple[TaskPlan, InferenceResult[TaskPlanDraft]]:
        """Generate and validate a TaskPlan for the given software specification."""
        cleaned_goal = goal.strip()
        if len(cleaned_goal) < 5:
            raise PlanningError("Specification goal must be at least 5 characters.")

        effective_max = self._max_tasks if max_tasks is None else max_tasks
        if effective_max is not None and effective_max < 1:
            raise PlanningError("max_tasks must be >= 1.")

        limit_line = (
            f"Create between 1 and {effective_max} tasks (do NOT exceed {effective_max} tasks).\n"
            if effective_max is not None
            else ""
        )
        prompt = (
            "Create a dependency-ordered engineering plan for the following software "
            f"specification. Keep tasks concise, actionable, and verifiable.\n{limit_line}\n"
            f"Specification:\n{cleaned_goal}"
        )
        secrets_tuple = tuple(extra_secrets)
        try:
            result = await self._gateway.run(
                prompt,
                session=self._session,
                output_type=TaskPlanDraft,
                max_output_tokens=self._max_output_tokens,
                extra_secrets=secrets_tuple,
                budgets=self._budgets,
            )
            plan = result.output.to_task_plan(plan_id=plan_id, goal=cleaned_goal)
            if effective_max is not None and len(plan.tasks) > effective_max:
                raise PlanningError(
                    f"Plan contains {len(plan.tasks)} tasks, exceeding max_tasks={effective_max}."
                )
        except PlanningError:
            raise
        except Exception as exc:
            safe_msg = sanitize_error_message(str(exc), secrets=secrets_tuple)
            raise PlanningError(f"ATLAS failed to decompose goal: {safe_msg}") from exc
        return plan, result


def build_delegation_envelope(
    task: TaskItem,
    *,
    plan_id: str,
    correlation_id: str,
    handoff_id: str | None = None,
    hop_count: int = 1,
) -> HandoffEnvelope:
    """Build a Phase 4-compatible TASK_ASSIGNMENT HandoffEnvelope from ATLAS."""
    resolved_handoff_id = handoff_id or f"task-{plan_id}-{task.task_id}-{uuid4().hex[:8]}"
    return HandoffEnvelope(
        handoff_id=resolved_handoff_id,
        correlation_id=correlation_id,
        hop_count=hop_count,
        handoff_type=HandoffType.TASK_ASSIGNMENT,
        from_role=AgentRole.ATLAS,
        to_role=task.owner,
        coordination_only=True,
        summary=f"[{plan_id}] {task.task_id}: {task.title}",
        details={
            "plan_id": plan_id,
            "task_id": task.task_id,
            "title": task.title,
            "description": task.description,
            "acceptance_criteria": list(task.acceptance_criteria),
            "depends_on": list(task.depends_on),
            "attempt_count": task.attempt_count,
            "status": task.status.value,
        },
    )


def build_delegation_message(
    task: TaskItem,
    *,
    plan_id: str,
    correlation_id: str,
    recipient_agent_name: str | None = None,
    handoff_id: str | None = None,
    hop_count: int = 1,
    max_message_bytes: int = 16384,
) -> tuple[HandoffEnvelope, str]:
    """Build both the HandoffEnvelope and rendered BAND message for a task."""
    envelope = build_delegation_envelope(
        task,
        plan_id=plan_id,
        correlation_id=correlation_id,
        handoff_id=handoff_id,
        hop_count=hop_count,
    )
    rendered = render_band_message(
        envelope,
        recipient_agent_name=recipient_agent_name,
        max_message_bytes=max_message_bytes,
    )
    return envelope, rendered


async def delegate_task_via_band(
    *,
    tracker: TaskTracker,
    task_id: str,
    transport: BandMessageSender,
    room_id: str,
    correlation_id: str,
    recipient_agent_name: str | None = None,
    mention_ids: tuple[str, ...] = (),
    handoff_id: str | None = None,
    hop_count: int = 1,
    extra_secrets: Iterable[str] = (),
) -> DelegationReceipt:
    """Assign a ready task and send its TASK_ASSIGNMENT handoff over BAND.

    Rolls back the task's assignment state if BAND delivery fails.
    """
    task_before = tracker.plan.get_task(task_id)
    prev_status = task_before.status
    prev_assigned_to = task_before.assigned_to
    prev_blocked_reason = task_before.blocked_reason
    prev_updated_at = task_before.updated_at

    assigned_task = tracker.assign_task(task_id, task_before.owner)
    envelope, rendered = build_delegation_message(
        assigned_task,
        plan_id=tracker.plan.plan_id,
        correlation_id=correlation_id,
        recipient_agent_name=recipient_agent_name,
        handoff_id=handoff_id,
        hop_count=hop_count,
    )

    secrets_tuple = tuple(extra_secrets)
    try:
        message_id = await transport.send_message(
            room_id,
            rendered,
            mention_ids=mention_ids,
        )
    except Exception as exc:
        assigned_task.status = prev_status
        assigned_task.assigned_to = prev_assigned_to
        assigned_task.blocked_reason = prev_blocked_reason
        assigned_task.updated_at = prev_updated_at
        if tracker.store is not None:
            tracker.store.save(tracker.plan)
        safe_msg = sanitize_band_error(str(exc), secrets=secrets_tuple)
        raise PlanningError(f"BAND delegation failed for {task_id!r}: {safe_msg}") from exc

    return DelegationReceipt(
        plan_id=tracker.plan.plan_id,
        task_id=assigned_task.task_id,
        owner=assigned_task.owner,
        handoff_id=envelope.handoff_id,
        correlation_id=envelope.correlation_id,
        room_id=room_id,
        message_id=message_id,
    )
