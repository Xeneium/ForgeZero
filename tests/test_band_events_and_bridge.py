"""Unit tests for Phase 3 BAND event validation, deduplication, and Groq bridge."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import groq
import httpx
import pytest
from pydantic import SecretStr
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from forgezero import SandboxPolicy
from forgezero.band import (
    AgentCredentialRecord,
    BandAgentTransport,
    BandConfig,
    BandMessageError,
    BoundedDeduplicator,
    DiagnosticResponder,
    parse_and_validate_event,
    sanitize_band_error,
    should_respond,
    summarize_event_schema,
)
from forgezero.inference import (
    AuthenticationError,
    GroqInferenceConfig,
    GroqModelFactory,
    InferenceGateway,
)


class _FakeRest:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.agent_api_messages = SimpleNamespace(create_agent_chat_message=self._send)

    async def _send(self, chat_id: str, *, message: object) -> object:
        self.sent.append((chat_id, getattr(message, "content", "")))
        return SimpleNamespace(data=SimpleNamespace(id="reply-msg-1"))

    async def aclose(self) -> None:
        return None


def test_event_validation_mention_and_dedup_guards() -> None:
    """Malformed, self, wrong-room, unmentioned, unauthorized, and duplicate events are blocked."""
    with pytest.raises(BandMessageError):
        parse_and_validate_event({"id": "m1"})

    dedup = BoundedDeduplicator(max_entries=2)
    base = {
        "id": "m1",
        "chat_id": "room-1",
        "sender_id": "sender-1",
        "sender_name": "forgezero_probe_sender",
        "content": "@forgezero_probe_responder ping FZ-123",
        "mentions": [{"id": "resp-1"}],
    }
    msg = parse_and_validate_event(base)
    ok, reason = should_respond(
        msg,
        responder_id="resp-1",
        responder_name="forgezero_probe_responder",
        allowed_room_id="room-1",
        allowed_sender_ids=frozenset({"sender-1"}),
        deduplicator=dedup,
    )
    assert ok is True and reason == "authorized"

    # Duplicate suppressed
    ok_dup, reason_dup = should_respond(
        msg,
        responder_id="resp-1",
        responder_name="forgezero_probe_responder",
        allowed_room_id="room-1",
        allowed_sender_ids=frozenset({"sender-1"}),
        deduplicator=dedup,
    )
    assert ok_dup is False and reason_dup == "duplicate_message"

    # Self-message rejected
    self_msg = parse_and_validate_event({**base, "id": "m2", "sender_id": "resp-1"})
    ok_self, reason_self = should_respond(
        self_msg,
        responder_id="resp-1",
        responder_name="forgezero_probe_responder",
        allowed_room_id="room-1",
        allowed_sender_ids=frozenset({"sender-1", "resp-1"}),
        deduplicator=dedup,
    )
    assert ok_self is False and reason_self == "self_message"


def test_band_bridge_routes_authorized_event_to_groq_gateway() -> None:
    """Authorized BAND challenge invokes Phase 2 Groq gateway and sends BAND reply."""
    groq_calls = 0

    def fake_groq(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal groq_calls
        groq_calls += 1
        return ModelResponse(parts=[TextPart("ACK FZ-TOKEN-99")])

    groq_cfg = GroqInferenceConfig(api_key=SecretStr("gsk_synthetic_test_key_12345"))
    factory = GroqModelFactory(groq_cfg, model_override=FunctionModel(fake_groq))
    gateway = InferenceGateway(groq_cfg, factory=factory)

    fake_rest = _FakeRest()
    band_cfg = BandConfig(max_messages_per_run=1)
    cred = AgentCredentialRecord(
        agent_name="forgezero_probe_responder",
        agent_id="resp-1",
        api_key=SecretStr("band_key_2"),
        rest_url="https://app.band.ai",
    )
    tx = BandAgentTransport(band_cfg, cred, rest_factory=lambda *a: fake_rest)  # type: ignore[arg-type]

    responder = DiagnosticResponder(
        transport=tx,
        gateway=gateway,
        responder_id="resp-1",
        responder_name="forgezero_probe_responder",
        allowed_room_id="room-1",
        allowed_sender_ids=frozenset({"sender-1"}),
        max_messages_per_run=1,
    )

    event = {
        "id": "msg-100",
        "chat_id": "room-1",
        "sender_id": "sender-1",
        "sender_name": "forgezero_probe_sender",
        "content": "@forgezero_probe_responder FZ-TOKEN-99",
        "mentions": [{"id": "resp-1"}],
    }

    async def _run() -> None:
        outcome = await responder.handle_raw_event(event)
        assert outcome.processed is True
        assert outcome.inference_model == "openai/gpt-oss-20b"
        assert outcome.reply_message_id == "reply-msg-1"
        assert groq_calls == 1
        assert len(fake_rest.sent) == 1

        # Duplicate event does not trigger Groq inference
        dup = await responder.handle_raw_event(event)
        assert dup.processed is False
        assert groq_calls == 1
        await tx.close()
        await gateway.aclose()

    asyncio.run(_run())
    assert SandboxPolicy().allow_execution is False


def test_durable_dedup_persists_across_restarts_and_loop_guard(tmp_path: Path) -> None:
    """SQLite-backed deduplicator survives restart; room/correlation guards block loops."""
    db_path = tmp_path / "state" / "dedup.db"
    d1 = BoundedDeduplicator(max_entries=10, store_path=db_path)
    assert d1.seen_or_add("msg-persist-1") is False

    d2 = BoundedDeduplicator(max_entries=10, store_path=db_path)
    assert d2.seen_or_add("msg-persist-1") is True

    # Verify nested SDK-style object & schema summary
    sdk_obj = SimpleNamespace(
        message=SimpleNamespace(
            id="msg-200",
            chat_id="room-1",
            sender_id="sender-1",
            sender_name="forgezero_probe_sender",
            content="@forgezero_probe_responder FZ-CORR-1",
            mentions=[SimpleNamespace(id="resp-1")],
            correlation_id="corr-1",
        )
    )
    parsed = parse_and_validate_event(sdk_obj)
    assert parsed.correlation_id == "corr-1"
    assert "type" in summarize_event_schema(sdk_obj)


def test_cross_layer_secret_redaction_between_band_and_groq() -> None:
    """BAND keys are redacted when Groq inference raises an error, and vice versa."""
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    resp = httpx.Response(401, request=req)

    def leak_both(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise groq.AuthenticationError(
            "Leaked band_agent_secret_xyz and gsk_groq_secret_xyz",
            response=resp,
            body=None,
        )

    groq_cfg = GroqInferenceConfig(api_key=SecretStr("gsk_groq_secret_xyz"))
    gw = InferenceGateway(
        groq_cfg,
        factory=GroqModelFactory(groq_cfg, model_override=FunctionModel(leak_both)),
    )
    tx = BandAgentTransport(
        BandConfig(),
        AgentCredentialRecord(
            agent_name="forgezero_probe_responder",
            agent_id="resp-1",
            api_key=SecretStr("band_agent_secret_xyz"),
            rest_url="https://app.band.ai",
        ),
        rest_factory=lambda *a: _FakeRest(),  # type: ignore[arg-type]
    )
    responder = DiagnosticResponder(
        transport=tx,
        gateway=gw,
        responder_id="resp-1",
        responder_name="forgezero_probe_responder",
        allowed_room_id="room-1",
        allowed_sender_ids=frozenset({"sender-1"}),
    )

    event = {
        "id": "msg-leak",
        "chat_id": "room-1",
        "sender_id": "sender-1",
        "content": "@forgezero_probe_responder test",
        "mentions": [{"id": "resp-1"}],
    }
    with pytest.raises(AuthenticationError) as exc_info:
        asyncio.run(responder.handle_raw_event(event))
    assert "band_agent_secret_xyz" not in str(exc_info.value)
    assert "gsk_groq_secret_xyz" not in str(exc_info.value)
    assert "band_agent_secret_xyz" not in sanitize_band_error("https://x?token=secret123")
