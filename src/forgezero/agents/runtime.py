"""Independent production agent runtime for ATLAS, FORGE, and SENTINEL."""

import uuid
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from forgezero.agents.handoffs import (
    AgentDecision,
    HandoffEnvelope,
    HandoffValidationError,
    render_band_message,
    validate_incoming_handoff,
)
from forgezero.agents.mandates import RoleMandate, get_role_mandate
from forgezero.agents.permissions import (
    ROLE_PERMISSIONS,
    HandoffType,
    PermissionDeniedError,
    RolePermissions,
    validate_handoff_permission,
)
from forgezero.agents.roles import AgentIdentitySpec, AgentRole
from forgezero.band.errors import sanitize_band_error
from forgezero.band.events import (
    BoundedDeduplicator,
    InboundBandMessage,
    is_uuid_anchored_mention,
    parse_and_validate_event,
)
from forgezero.band.transport import ConnectionState
from forgezero.inference.budget import RunBudgetTracker
from forgezero.inference.errors import BudgetExceededError
from forgezero.inference.gateway import InferenceGateway
from forgezero.inference.history import ConversationSession


class AgentTransport(Protocol):
    """Transport protocol satisfied by BandAgentTransport (and test doubles in tests/)."""

    @property
    def state(self) -> ConnectionState: ...

    async def verify_identity(self) -> str: ...

    async def connect_and_join_room(
        self,
        room_id: str,
        *,
        on_message: Callable[[Any], Awaitable[None]] | None = None,
    ) -> None: ...

    async def send_message(
        self,
        room_id: str,
        content: str,
        *,
        mention_ids: tuple[str, ...] = (),
    ) -> str: ...

    async def close(self) -> None: ...


class TeamRunState(StrEnum):
    """Terminal and active states for a coordinated 3-agent run."""

    RUNNING = "RUNNING"
    HANDOVER_READY = "HANDOVER_READY"
    ESCALATION_BLOCKED = "ESCALATION_BLOCKED"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
    MAX_HOPS_EXCEEDED = "MAX_HOPS_EXCEEDED"
    TIMED_OUT = "TIMED_OUT"
    POLICY_VIOLATION = "POLICY_VIOLATION"
    FAILED = "FAILED"
    STOPPED = "STOPPED"


@dataclass(frozen=True, slots=True)
class HandoffTraceItem:
    """Sanitized record of an outbound or terminal handoff."""

    handoff_id: str
    correlation_id: str
    from_role: str
    to_role: str | None
    handoff_type: str
    hop_count: int
    coordination_only: bool
    message_id: str | None


class ProductionAgentRuntime:
    """Single isolated agent runtime (own session, budget, dedup, transport, mandate)."""

    def __init__(
        self,
        *,
        spec: AgentIdentitySpec,
        agent_id: str,
        transport: AgentTransport,
        gateway: InferenceGateway,
        room_budget: RunBudgetTracker,
        room_id: str,
        peer_roster: dict[str, AgentRole],
        role_to_agent_id: dict[AgentRole, str],
        role_to_agent_name: dict[AgentRole, str],
        operator_sender_id: str | None = None,
        max_hops: int = 6,
        max_message_bytes: int = 16384,
        dedup_store_path: str | Path | None = None,
        extra_secrets: Iterable[str] = (),
        on_sentinel_approved: Callable[[str, str], None] | None = None,
        has_sentinel_approval: Callable[[str], bool] | None = None,
        on_terminal: Callable[[TeamRunState, HandoffEnvelope | None, str], None] | None = None,
        on_trace: Callable[[HandoffTraceItem], None] | None = None,
    ) -> None:
        self.spec = spec
        self.agent_id = agent_id
        self.transport = transport
        self.gateway = gateway
        self.room_budget = room_budget
        self.room_id = room_id
        self.peer_roster = dict(peer_roster)
        self.role_to_agent_id = dict(role_to_agent_id)
        self.role_to_agent_name = dict(role_to_agent_name)
        self.operator_sender_id = operator_sender_id
        self.max_hops = max_hops
        self.max_message_bytes = max_message_bytes
        self.mandate: RoleMandate = get_role_mandate(spec.role)
        self.permissions: RolePermissions = ROLE_PERMISSIONS[spec.role]
        self.session = ConversationSession(
            session_id=f"prod-{spec.agent_name}",
            system_prompt=self.mandate.system_prompt,
            max_messages=24,
            pin_first_turn=True,
        )
        self.budget = RunBudgetTracker(gateway.config)
        self.dedup = BoundedDeduplicator(max_entries=1024, store_path=dedup_store_path)
        self._extra_secrets = tuple(extra_secrets)
        self._on_sentinel_approved = on_sentinel_approved
        self._has_sentinel_approval = has_sentinel_approval
        self._on_terminal = on_terminal
        self._on_trace = on_trace

    async def start(self) -> None:
        """Verify agent identity and connect to the shared production BAND room."""
        verified_id = await self.transport.verify_identity()
        if verified_id != self.agent_id:
            raise PermissionDeniedError(
                f"Identity mismatch for {self.spec.agent_name}: "
                f"expected {self.agent_id}, got {verified_id}."
            )
        await self.transport.connect_and_join_room(
            self.room_id,
            on_message=self.handle_raw_event,
        )

    async def stop(self) -> None:
        """Gracefully close this agent's transport."""
        await self.transport.close()

    def _is_mentioned(self, event: InboundBandMessage) -> bool:
        return is_uuid_anchored_mention(
            event.mentions,
            event.content,
            self_agent_id=self.agent_id,
            self_agent_name=self.spec.agent_name,
        )

    async def handle_raw_event(self, raw_event: Any) -> HandoffEnvelope | None:
        """Process one inbound BAND room event under full security and budget guards."""
        try:
            event = parse_and_validate_event(
                raw_event,
                max_message_bytes=self.max_message_bytes,
                default_room_id=self.room_id,
            )
        except Exception:  # noqa: BLE001
            return None

        if event.sender_id == self.agent_id:
            return None
        if event.room_id != self.room_id:
            return None

        # Check if this is an authenticated SENTINEL approval observed in the room
        # (even if addressed to ATLAS, coordinator hook records it only from SENTINEL).
        if (
            self.spec.role == AgentRole.ATLAS
            and self.peer_roster.get(event.sender_id) == AgentRole.SENTINEL
        ):
            pass  # handled below via validated envelope

        if not self._is_mentioned(event):
            return None

        if self.dedup.seen_or_add(event.message_id):
            return None

        is_operator = (
            self.operator_sender_id is not None
            and event.sender_id == self.operator_sender_id
            and self.spec.role == AgentRole.ATLAS
        )

        allowed_types_str = ", ".join(sorted(t.value for t in self.permissions.allowed_emit_types))
        if is_operator:
            correlation_id = f"corr-{uuid.uuid4().hex[:8]}"
            next_hop = 1
            prompt = (
                f"New coordination-only operator request (correlation_id={correlation_id}, "
                f"hop=1, no tools attached, coordination_only=True). "
                f"Allowed outbound handoff_types for {self.spec.role.value}: "
                f"[{allowed_types_str}]. "
                f"Decompose the task and assign it to FORGE using TASK_ASSIGNMENT:\n\n"
                f"{event.content}"
            )
        else:
            try:
                incoming = validate_incoming_handoff(
                    event,
                    self_agent_id=self.agent_id,
                    self_agent_name=self.spec.agent_name,
                    self_role=self.spec.role,
                    peer_roster=self.peer_roster,
                    max_hops=self.max_hops,
                    max_message_bytes=self.max_message_bytes,
                )
            except HandoffValidationError as exc:
                if self._on_terminal is not None and "exceeds max_hops" in str(exc):
                    self._on_terminal(TeamRunState.MAX_HOPS_EXCEEDED, None, str(exc))
                return None
            except PermissionDeniedError:
                return None

            if (
                incoming.from_role == AgentRole.SENTINEL
                and incoming.handoff_type == HandoffType.VERIFICATION_APPROVED
                and self._on_sentinel_approved is not None
            ):
                self._on_sentinel_approved(incoming.correlation_id, incoming.handoff_id)

            correlation_id = incoming.correlation_id
            next_hop = incoming.hop_count + 1
            if next_hop > self.max_hops:
                if self._on_terminal is not None:
                    self._on_terminal(
                        TeamRunState.MAX_HOPS_EXCEEDED,
                        None,
                        f"Hop limit {self.max_hops} reached at {self.spec.role.value}.",
                    )
                return None

            prompt = (
                f"Incoming validated handoff from {incoming.from_role.value} "
                f"(type={incoming.handoff_type.value}, correlation_id={correlation_id}, "
                f"next_hop={next_hop}, coordination_only=True). "
                f"ONLY emit a handoff_type from [{allowed_types_str}].\n"
                f"{incoming.model_dump_json(indent=2)}"
            )

        try:
            inf_result = await self.gateway.run(
                prompt,
                session=self.session,
                output_type=AgentDecision,
                max_output_tokens=min(
                    self.spec.default_max_output_tokens,
                    self.gateway.config.max_output_tokens_ceiling,
                ),
                extra_secrets=self._extra_secrets,
                budgets=(self.budget, self.room_budget),
            )
        except BudgetExceededError as exc:
            if self._on_terminal is not None:
                self._on_terminal(TeamRunState.BUDGET_EXCEEDED, None, str(exc))
            return None
        except Exception as exc:  # noqa: BLE001
            sanitized = sanitize_band_error(str(exc), secrets=self._extra_secrets)
            if self._on_terminal is not None:
                self._on_terminal(TeamRunState.FAILED, None, sanitized)
            raise

        decision = inf_result.output
        if not isinstance(decision, AgentDecision):
            raise TypeError(f"Expected AgentDecision output, got {type(decision).__name__}.")

        if decision.to_role is None:
            _default_recipients: dict[tuple[AgentRole, HandoffType], AgentRole] = {
                (AgentRole.ATLAS, HandoffType.TASK_ASSIGNMENT): AgentRole.FORGE,
                (AgentRole.ATLAS, HandoffType.VERIFICATION_REQUEST): AgentRole.SENTINEL,
                (AgentRole.ATLAS, HandoffType.STATUS_UPDATE): AgentRole.FORGE,
                (AgentRole.FORGE, HandoffType.IMPLEMENTATION_SUBMISSION): AgentRole.ATLAS,
                (AgentRole.FORGE, HandoffType.REPAIR_SUBMISSION): AgentRole.ATLAS,
                (AgentRole.FORGE, HandoffType.STATUS_UPDATE): AgentRole.ATLAS,
                (AgentRole.FORGE, HandoffType.CLARIFICATION_REQUEST): AgentRole.ATLAS,
                (AgentRole.SENTINEL, HandoffType.VERIFICATION_APPROVED): AgentRole.ATLAS,
                (AgentRole.SENTINEL, HandoffType.DEFECT_REPORT): AgentRole.FORGE,
                (AgentRole.SENTINEL, HandoffType.STATUS_UPDATE): AgentRole.ATLAS,
                (AgentRole.SENTINEL, HandoffType.CLARIFICATION_REQUEST): AgentRole.FORGE,
            }
            inferred = _default_recipients.get((self.spec.role, decision.handoff_type))
            if inferred is not None:
                decision = decision.model_copy(update={"to_role": inferred})

        # Outbound permission & ATLAS invariant enforcement
        try:
            validate_handoff_permission(self.spec.role, decision.handoff_type, decision.to_role)
            if (
                self.spec.role == AgentRole.ATLAS
                and decision.handoff_type == HandoffType.HANDOVER_READY
                and (
                    self._has_sentinel_approval is None
                    or not self._has_sentinel_approval(correlation_id)
                )
            ):
                raise PermissionDeniedError(
                    "ATLAS cannot emit HANDOVER_READY without prior SENTINEL "
                    f"VERIFICATION_APPROVED for correlation_id '{correlation_id}'."
                )
        except PermissionDeniedError as exc:
            if self._on_terminal is not None:
                self._on_terminal(TeamRunState.POLICY_VIOLATION, None, str(exc))
            return None

        outbound = HandoffEnvelope(
            handoff_id=f"hoff-{uuid.uuid4().hex[:10]}",
            correlation_id=correlation_id,
            hop_count=next_hop,
            handoff_type=decision.handoff_type,
            from_role=self.spec.role,
            to_role=decision.to_role,
            coordination_only=True,
            summary=decision.summary,
            details=decision.details,
        )

        recipient_name = self.role_to_agent_name.get(outbound.to_role) if outbound.to_role else None
        mention_ids = (
            (self.role_to_agent_id[outbound.to_role],)
            if outbound.to_role and outbound.to_role in self.role_to_agent_id
            else ()
        )
        rendered = render_band_message(
            outbound,
            recipient_agent_name=recipient_name,
            recipient_agent_id=mention_ids[0] if mention_ids else None,
            max_message_bytes=self.max_message_bytes,
        )
        sent_msg_id = await self.transport.send_message(
            self.room_id,
            rendered,
            mention_ids=mention_ids,
        )

        if self._on_trace is not None:
            self._on_trace(
                HandoffTraceItem(
                    handoff_id=outbound.handoff_id,
                    correlation_id=outbound.correlation_id,
                    from_role=outbound.from_role.value,
                    to_role=outbound.to_role.value if outbound.to_role else None,
                    handoff_type=outbound.handoff_type.value,
                    hop_count=outbound.hop_count,
                    coordination_only=outbound.coordination_only,
                    message_id=sent_msg_id,
                )
            )

        if outbound.handoff_type == HandoffType.HANDOVER_READY and self._on_terminal is not None:
            self._on_terminal(TeamRunState.HANDOVER_READY, outbound, outbound.summary)
        elif (
            outbound.handoff_type == HandoffType.ESCALATION_BLOCKED
            and self._on_terminal is not None
        ):
            self._on_terminal(TeamRunState.ESCALATION_BLOCKED, outbound, outbound.summary)

        return outbound
