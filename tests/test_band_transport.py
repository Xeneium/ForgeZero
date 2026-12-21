"""Unit tests for Phase 3 BAND WebSocket and REST transport lifecycle."""

import asyncio
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from forgezero.band import (
    AgentCredentialRecord,
    BandAgentTransport,
    BandConfig,
    BandConnectionError,
    BandMessageError,
    ConnectionState,
)


class _FakeWS:
    def __init__(self, *, fail_times: int = 0) -> None:
        self.fail_times = fail_times
        self.ended = False
        self.calls = 0

    async def run_forever(self) -> None:
        await asyncio.sleep(10)

    async def join_agent_rooms_channel(
        self, agent_id: str, on_room_added: object, on_room_removed: object
    ) -> None:
        self.calls += 1
        if self.calls <= self.fail_times:
            raise OSError("ws handshake failed")

    async def join_chat_room_channel(self, room_id: str, on_message_created: object = None) -> None:
        return None

    async def end_session(self) -> None:
        self.ended = True


class _FakeRest:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.agent_api_messages = SimpleNamespace(create_agent_chat_message=self._send)

    async def _send(self, chat_id: str, *, message: object) -> object:
        self.sent.append((chat_id, getattr(message, "content", "")))
        return SimpleNamespace(data=SimpleNamespace(id="msg-123"))

    async def aclose(self) -> None:
        return None


def _cred() -> AgentCredentialRecord:
    return AgentCredentialRecord(
        agent_name="forgezero_probe_sender",
        agent_id="agent-1",
        api_key=SecretStr("band_agent_secret_1"),
        rest_url="https://app.band.ai",
    )


def test_transport_connects_sends_and_closes_cleanly() -> None:
    """Transport connects, sends message via REST, and cleans up WS task on close."""
    fake_ws = _FakeWS()
    fake_rest = _FakeRest()
    cfg = BandConfig(max_reconnect_attempts=1)
    tx = BandAgentTransport(
        cfg,
        _cred(),
        rest_factory=lambda *a: fake_rest,  # type: ignore[arg-type]
        ws_factory=lambda **kw: fake_ws,  # type: ignore[arg-type]
    )

    async def _run() -> None:
        await tx.connect_and_join_room("room-1")
        assert tx.state == ConnectionState.CONNECTED
        msg_id = await tx.send_message("room-1", "hello", mention_ids=("agent-2",))
        assert msg_id == "msg-123"
        # Empty mention_ids must serialize as [] (not None) for ChatMessageRequest.
        msg_id_empty = await tx.send_message("room-1", "broadcast", mention_ids=())
        assert msg_id_empty == "msg-123"
        assert fake_rest.sent == [("room-1", "hello"), ("room-1", "broadcast")]
        await tx.close()
        assert tx.state == ConnectionState.STOPPED
        assert fake_ws.ended is True

    asyncio.run(_run())


def test_missing_message_id_is_ambiguous_and_is_not_replayed() -> None:
    fake_rest = _FakeRest()

    async def missing_id(chat_id, *, message):
        await fake_rest._send(chat_id, message=message)
        return SimpleNamespace(data=SimpleNamespace())

    fake_rest.agent_api_messages.create_agent_chat_message = missing_id
    tx = BandAgentTransport(BandConfig(), _cred(), rest_factory=lambda *_: fake_rest)

    async def run() -> None:
        try:
            with pytest.raises(BandMessageError, match="Delivery is unknown"):
                await tx.send_message("room-1", "hello")
            assert fake_rest.sent == [("room-1", "hello")]
        finally:
            await tx.close()

    asyncio.run(run())


def test_transport_bounded_reconnection_and_exhaustion() -> None:
    """Transport retries up to max_reconnect_attempts and fails closed when exhausted."""
    attempts = 0

    def ws_factory(**kw: object) -> _FakeWS:
        nonlocal attempts
        attempts += 1
        return _FakeWS(fail_times=1)

    async def no_sleep(_: float) -> None:
        return None

    cfg = BandConfig(max_reconnect_attempts=1)
    tx = BandAgentTransport(
        cfg,
        _cred(),
        rest_factory=lambda *a: _FakeRest(),  # type: ignore[arg-type]
        ws_factory=ws_factory,  # type: ignore[arg-type]
        sleep_fn=no_sleep,
    )

    with pytest.raises(BandConnectionError, match="Failed to connect BAND WebSocket"):
        asyncio.run(tx.connect_and_join_room("room-1"))
    assert attempts == 2
    assert tx.state == ConnectionState.FAILED


def test_transport_rejoin_rooms_restores_subscriptions_without_duplication() -> None:
    """rejoin_rooms re-subscribes to previously joined rooms cleanly."""
    joined: list[str] = []

    class _TrackingWS(_FakeWS):
        async def join_chat_room_channel(
            self, room_id: str, on_message_created: object = None
        ) -> None:
            joined.append(room_id)

    cfg = BandConfig(max_reconnect_attempts=0)
    tx = BandAgentTransport(
        cfg,
        _cred(),
        rest_factory=lambda *a: _FakeRest(),  # type: ignore[arg-type]
        ws_factory=lambda **kw: _TrackingWS(),  # type: ignore[arg-type]
    )

    async def _run() -> None:
        await tx.connect_and_join_room("room-alpha")
        count = await tx.rejoin_rooms()
        assert count == 1
        assert joined == ["room-alpha", "room-alpha"]
        await tx.close()

    asyncio.run(_run())
