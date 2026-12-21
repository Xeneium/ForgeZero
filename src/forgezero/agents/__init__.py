"""Phase 4 three-agent production team (ATLAS, FORGE, SENTINEL)."""

from forgezero.agents.handoffs import (
    AgentDecision,
    HandoffEnvelope,
    HandoffValidationError,
    parse_band_message,
    render_band_message,
    validate_incoming_handoff,
)
from forgezero.agents.mandates import ROLE_MANDATES, RoleMandate, get_role_mandate
from forgezero.agents.permissions import (
    ROLE_PERMISSIONS,
    TERMINAL_HANDOFF_TYPES,
    HandoffType,
    PermissionDeniedError,
    RolePermissions,
    validate_handoff_permission,
    validate_trigger_authorization,
)
from forgezero.agents.roles import (
    AgentIdentitySpec,
    AgentRole,
    default_team_specs,
    validate_agent_slug,
)
from forgezero.agents.runtime import (
    AgentTransport,
    HandoffTraceItem,
    ProductionAgentRuntime,
    TeamRunState,
)
from forgezero.agents.team import (
    FactoryTeamCoordinator,
    TeamProvisioner,
    TeamRunResult,
    summarize_provisioning,
)

__all__ = [
    "AgentDecision",
    "AgentIdentitySpec",
    "AgentRole",
    "AgentTransport",
    "FactoryTeamCoordinator",
    "HandoffEnvelope",
    "HandoffTraceItem",
    "HandoffType",
    "HandoffValidationError",
    "PermissionDeniedError",
    "ProductionAgentRuntime",
    "ROLE_MANDATES",
    "ROLE_PERMISSIONS",
    "RoleMandate",
    "RolePermissions",
    "TERMINAL_HANDOFF_TYPES",
    "TeamProvisioner",
    "TeamRunResult",
    "TeamRunState",
    "default_team_specs",
    "get_role_mandate",
    "parse_band_message",
    "render_band_message",
    "summarize_provisioning",
    "validate_agent_slug",
    "validate_handoff_permission",
    "validate_incoming_handoff",
    "validate_trigger_authorization",
]
