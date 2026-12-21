"""Default-deny role permission matrix and capability locks for Phase 4."""

from dataclasses import dataclass
from enum import StrEnum

from forgezero.agents.roles import AgentRole


class HandoffType(StrEnum):
    """Allowlisted inter-agent handoff message types."""

    TASK_ASSIGNMENT = "TASK_ASSIGNMENT"
    CLARIFICATION_REQUEST = "CLARIFICATION_REQUEST"
    IMPLEMENTATION_SUBMISSION = "IMPLEMENTATION_SUBMISSION"
    VERIFICATION_REQUEST = "VERIFICATION_REQUEST"
    VERIFICATION_APPROVED = "VERIFICATION_APPROVED"
    DEFECT_REPORT = "DEFECT_REPORT"
    REPAIR_SUBMISSION = "REPAIR_SUBMISSION"
    STATUS_UPDATE = "STATUS_UPDATE"
    HANDOVER_READY = "HANDOVER_READY"
    ESCALATION_BLOCKED = "ESCALATION_BLOCKED"


TERMINAL_HANDOFF_TYPES = frozenset({HandoffType.HANDOVER_READY, HandoffType.ESCALATION_BLOCKED})


@dataclass(frozen=True, slots=True)
class RolePermissions:
    """Default-deny permissions and hard Phase 4 tool locks for one role."""

    role: AgentRole
    allowed_emit_types: frozenset[HandoffType]
    allowed_recipients: frozenset[AgentRole]
    can_final_handover: bool
    can_approve_verification: bool
    allowed_tool_names: frozenset[str] = frozenset()
    can_read_workspace: bool = False
    can_modify_files: bool = False
    can_run_git: bool = False
    can_execute_code: bool = False
    can_access_docker: bool = False


ROLE_PERMISSIONS: dict[AgentRole, RolePermissions] = {
    AgentRole.ATLAS: RolePermissions(
        role=AgentRole.ATLAS,
        allowed_emit_types=frozenset(
            {
                HandoffType.TASK_ASSIGNMENT,
                HandoffType.CLARIFICATION_REQUEST,
                HandoffType.VERIFICATION_REQUEST,
                HandoffType.STATUS_UPDATE,
                HandoffType.HANDOVER_READY,
                HandoffType.ESCALATION_BLOCKED,
            }
        ),
        allowed_recipients=frozenset({AgentRole.FORGE, AgentRole.SENTINEL}),
        can_final_handover=True,
        can_approve_verification=False,
    ),
    AgentRole.FORGE: RolePermissions(
        role=AgentRole.FORGE,
        allowed_emit_types=frozenset(
            {
                HandoffType.IMPLEMENTATION_SUBMISSION,
                HandoffType.REPAIR_SUBMISSION,
                HandoffType.CLARIFICATION_REQUEST,
                HandoffType.STATUS_UPDATE,
                HandoffType.ESCALATION_BLOCKED,
            }
        ),
        allowed_recipients=frozenset({AgentRole.ATLAS, AgentRole.SENTINEL}),
        can_final_handover=False,
        can_approve_verification=False,
    ),
    AgentRole.SENTINEL: RolePermissions(
        role=AgentRole.SENTINEL,
        allowed_emit_types=frozenset(
            {
                HandoffType.VERIFICATION_APPROVED,
                HandoffType.DEFECT_REPORT,
                HandoffType.CLARIFICATION_REQUEST,
                HandoffType.STATUS_UPDATE,
                HandoffType.ESCALATION_BLOCKED,
            }
        ),
        allowed_recipients=frozenset({AgentRole.ATLAS, AgentRole.FORGE}),
        can_final_handover=False,
        can_approve_verification=True,
    ),
}


class PermissionDeniedError(ValueError):
    """Raised when an agent attempts a forbidden handoff type, recipient, or trigger."""


def validate_handoff_permission(
    from_role: AgentRole,
    handoff_type: HandoffType,
    to_role: AgentRole | None,
) -> None:
    """Fail closed if *(from_role, handoff_type, to_role)* violates the permission matrix."""
    perms = ROLE_PERMISSIONS[from_role]
    if handoff_type not in perms.allowed_emit_types:
        raise PermissionDeniedError(
            f"Role {from_role.value} is forbidden from emitting {handoff_type.value}."
        )

    if to_role is None:
        if handoff_type not in TERMINAL_HANDOFF_TYPES:
            raise PermissionDeniedError(
                f"Non-terminal handoff {handoff_type.value} requires an explicit recipient."
            )
        return

    if to_role == from_role:
        raise PermissionDeniedError(f"Role {from_role.value} cannot send a handoff to itself.")

    if to_role not in perms.allowed_recipients:
        raise PermissionDeniedError(
            f"Role {from_role.value} is not permitted to address {to_role.value}."
        )


def validate_trigger_authorization(
    sender_id: str,
    *,
    peer_roster: dict[str, AgentRole],
    operator_sender_id: str | None = None,
) -> AgentRole | str:
    """Verify *sender_id* is a known peer agent in the room or the explicit operator."""
    if not sender_id or sender_id == "*":
        raise PermissionDeniedError("Invalid or wildcard sender_id.")
    if sender_id in peer_roster:
        return peer_roster[sender_id]
    if operator_sender_id is not None and sender_id == operator_sender_id:
        return "OPERATOR"
    raise PermissionDeniedError(f"Unauthorized sender '{sender_id}' is not in room roster.")
