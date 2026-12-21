"""Unit tests for Phase 4 roles, generic mandates, and default-deny permissions."""

import pytest

from forgezero.agents import (
    ROLE_MANDATES,
    ROLE_PERMISSIONS,
    AgentRole,
    HandoffType,
    PermissionDeniedError,
    default_team_specs,
    validate_agent_slug,
    validate_handoff_permission,
    validate_trigger_authorization,
)


def test_team_specs_slugs_and_uniqueness() -> None:
    """Role specs enforce safe slugs and distinct agent names across roles."""
    specs = default_team_specs()
    assert len({specs[r].agent_name for r in AgentRole}) == 3

    for bad in ("", "ab", "../evil", "bad name", "UPPERCASE", "a/b"):
        with pytest.raises(ValueError):
            validate_agent_slug(bad)

    with pytest.raises(ValueError, match="distinct"):
        default_team_specs(atlas_name="same_name", forge_name="same_name")


def test_mandates_are_distinct_generic_and_phase4_honest() -> None:
    """Each role has a unique mandate, SHA-256 fingerprint, and Phase 4 no-tools clause."""
    hashes = {ROLE_MANDATES[r].sha256 for r in AgentRole}
    assert len(hashes) == 3
    for role in AgentRole:
        m = ROLE_MANDATES[role]
        assert len(m.sha256) == 64
        assert "coordination_only=True" in m.system_prompt
        assert "untrusted data" in m.system_prompt
        assert "temperature converter" not in m.system_prompt.lower()


def test_permission_matrix_and_zero_tool_locks() -> None:
    """Default-deny permission matrix blocks forbidden emits/recipients and all tools."""
    for role in AgentRole:
        perms = ROLE_PERMISSIONS[role]
        assert perms.allowed_tool_names == frozenset()
        assert perms.can_read_workspace is False
        assert perms.can_modify_files is False
        assert perms.can_run_git is False
        assert perms.can_execute_code is False
        assert perms.can_access_docker is False

    # Allowed paths
    validate_handoff_permission(AgentRole.ATLAS, HandoffType.TASK_ASSIGNMENT, AgentRole.FORGE)
    validate_handoff_permission(
        AgentRole.FORGE, HandoffType.IMPLEMENTATION_SUBMISSION, AgentRole.SENTINEL
    )
    validate_handoff_permission(
        AgentRole.SENTINEL, HandoffType.VERIFICATION_APPROVED, AgentRole.ATLAS
    )
    validate_handoff_permission(AgentRole.ATLAS, HandoffType.HANDOVER_READY, None)

    # Forbidden paths
    with pytest.raises(PermissionDeniedError):
        validate_handoff_permission(
            AgentRole.FORGE, HandoffType.VERIFICATION_APPROVED, AgentRole.ATLAS
        )
    with pytest.raises(PermissionDeniedError):
        validate_handoff_permission(AgentRole.FORGE, HandoffType.HANDOVER_READY, None)
    with pytest.raises(PermissionDeniedError):
        validate_handoff_permission(
            AgentRole.SENTINEL, HandoffType.IMPLEMENTATION_SUBMISSION, AgentRole.ATLAS
        )
    with pytest.raises(PermissionDeniedError):
        validate_handoff_permission(
            AgentRole.ATLAS, HandoffType.VERIFICATION_APPROVED, AgentRole.FORGE
        )
    with pytest.raises(PermissionDeniedError):
        validate_handoff_permission(AgentRole.ATLAS, HandoffType.TASK_ASSIGNMENT, AgentRole.ATLAS)


def test_trigger_authorization_rejects_unknown_and_wildcard() -> None:
    """Only verified room peers or the explicit operator ID are authorized triggers."""
    roster = {"id-a": AgentRole.ATLAS, "id-f": AgentRole.FORGE, "id-s": AgentRole.SENTINEL}
    assert validate_trigger_authorization("id-a", peer_roster=roster) == AgentRole.ATLAS
    assert (
        validate_trigger_authorization("op-1", peer_roster=roster, operator_sender_id="op-1")
        == "OPERATOR"
    )
    for bad in ("", "*", "unknown-id"):
        with pytest.raises(PermissionDeniedError):
            validate_trigger_authorization(bad, peer_roster=roster, operator_sender_id="op-1")
