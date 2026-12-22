"""Unit tests for Phase B unambiguous UUID @[[agent_id]] mention routing."""

from __future__ import annotations

import pytest

from forgezero.agents.handoffs import (
    HandoffEnvelope,
    HandoffValidationError,
    render_band_message,
    validate_incoming_handoff,
)
from forgezero.agents.permissions import HandoffType
from forgezero.agents.roles import AgentRole
from forgezero.band.events import (
    BoundedDeduplicator,
    InboundBandMessage,
    is_uuid_anchored_mention,
    should_respond,
)

KEEP_ATLAS_ID = "058108d8-1835-4069-90f9-f7a70c25d429"
KEEP_FORGE_ID = "a23366c9-1134-4fef-a2e9-34601e17f681"
LEGACY_ATLAS_ID = "ab83d48a-5db6-4a34-8161-b29c0e42d01f"


def _atlas_env() -> HandoffEnvelope:
    return HandoffEnvelope(
        handoff_id="h-uuid-01",
        correlation_id="corr-uuid-01",
        hop_count=1,
        handoff_type=HandoffType.IMPLEMENTATION_SUBMISSION,
        from_role=AgentRole.FORGE,
        to_role=AgentRole.ATLAS,
        coordination_only=True,
        summary="Ready for review",
    )


def test_render_band_message_emits_uuid_anchor() -> None:
    rendered = render_band_message(
        _atlas_env(),
        recipient_agent_name="forgezero_atlas",
        recipient_agent_id=KEEP_ATLAS_ID,
    )
    assert rendered.startswith(f"@[[{KEEP_ATLAS_ID}]] @forgezero_atlas ")
    assert "```forgezero-handoff" in rendered


def test_uuid_mention_rejects_legacy_duplicate_uuid_even_with_matching_name() -> None:
    # Message text mentions @forgezero_atlas, but explicit UUID targets LEGACY ATLAS!
    assert (
        is_uuid_anchored_mention(
            (LEGACY_ATLAS_ID,),
            "@forgezero_atlas hello",
            self_agent_id=KEEP_ATLAS_ID,
            self_agent_name="forgezero_atlas",
        )
        is False
    )
    assert (
        is_uuid_anchored_mention(
            (),
            f"@[[{LEGACY_ATLAS_ID}]] @forgezero_atlas hello",
            self_agent_id=KEEP_ATLAS_ID,
            self_agent_name="forgezero_atlas",
        )
        is False
    )
    # Matching own UUID passes even when handle differs (hyphen vs underscore)
    assert (
        is_uuid_anchored_mention(
            (KEEP_ATLAS_ID,),
            "@forgezero-atlas hello",
            self_agent_id=KEEP_ATLAS_ID,
            self_agent_name="forgezero_atlas",
        )
        is True
    )
    # Word-boundary guard prevents @forgezero_atlas matching @forgezero_atlas_2
    assert (
        is_uuid_anchored_mention(
            (),
            "@forgezero_atlas_2 hello",
            self_agent_id=KEEP_ATLAS_ID,
            self_agent_name="forgezero_atlas",
        )
        is False
    )
    # Plain-text operator trigger compatibility preserved when no UUID is present
    assert (
        is_uuid_anchored_mention(
            (),
            "@forgezero_atlas build ledger.py",
            self_agent_id=KEEP_ATLAS_ID,
            self_agent_name="forgezero_atlas",
        )
        is True
    )


def test_should_respond_and_validate_handoff_drop_legacy_uuid() -> None:
    dedup = BoundedDeduplicator(max_entries=16)
    legacy_msg = InboundBandMessage(
        message_id="m-legacy",
        room_id="room-1",
        sender_id=KEEP_FORGE_ID,
        sender_name="forgezero_forge",
        content=render_band_message(
            _atlas_env(),
            recipient_agent_name="forgezero_atlas",
            recipient_agent_id=LEGACY_ATLAS_ID,
        ),
        mentions=(LEGACY_ATLAS_ID,),
    )
    ok, reason = should_respond(
        legacy_msg,
        responder_id=KEEP_ATLAS_ID,
        responder_name="forgezero_atlas",
        allowed_room_id="room-1",
        allowed_sender_ids=frozenset({KEEP_FORGE_ID}),
        deduplicator=dedup,
    )
    assert ok is False
    assert reason == "not_mentioned"

    with pytest.raises(HandoffValidationError, match="not explicitly @mentioned"):
        validate_incoming_handoff(
            legacy_msg,
            self_agent_id=KEEP_ATLAS_ID,
            self_agent_name="forgezero_atlas",
            self_role=AgentRole.ATLAS,
            peer_roster={KEEP_FORGE_ID: AgentRole.FORGE},
        )


def test_matches_expected_content_allows_only_recipient_uuid_prefix() -> None:
    from forgezero.rehearsal.orchestrator import _matches_expected_content

    sent = "@forgezero_atlas Build ledger.py"
    echoed = f"@[[{KEEP_ATLAS_ID}]] @forgezero_atlas Build ledger.py"
    assert _matches_expected_content(sent, sent, KEEP_ATLAS_ID) is True
    assert _matches_expected_content(echoed, sent, KEEP_ATLAS_ID) is True
    assert _matches_expected_content(sent, echoed, KEEP_ATLAS_ID) is True
    assert _matches_expected_content(f"@[[{LEGACY_ATLAS_ID}]] {sent}", sent, KEEP_ATLAS_ID) is False
    assert _matches_expected_content(f"@[[{KEEP_ATLAS_ID}]] tampered", sent, KEEP_ATLAS_ID) is False
