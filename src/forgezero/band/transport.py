"""Asynchronous BAND REST and WebSocket transport lifecycle management."""

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from enum import StrEnum
from typing import Any

from band.client.rest import AsyncRestClient, aclose_rest_client
from band.client.streaming import WebSocketClient
from band_rest.types.chat_message_request import ChatMessageRequest
from band_rest.types.chat_message_request_mentions_item import ChatMessageRequestMentionsItem

from forgezero.band.config import BandConfig, validate_band_config
from forgezero.band.credentials import AgentCredentialRecord
from forgezero.band.errors import (
    BandAuthenticationError,
    BandConnectionError,
    BandMessageError,
    sanitize_band_error,
)

logger = logging.getLogger("forgezero.band.transport")


class ConnectionState(StrEnum):
    """Explicit WebSocket lifecycle states for BAND transport."""

    DISCONNECTED = "DISCONNECTED"
    CONNECTING = "CONNECTING"
    CONNECTED = "CONNECTED"
    RECONNECTING = "RECONNECTING"
    STOPPING = "STOPPING"
    STOPPED = "STOPPED"
    FAILED = "FAILED"


class BandAgentTransport:
    """Manages an authenticated BAND agent's REST and WebSocket connections."""

    def __init__(
        self,
        config: BandConfig,
        credential: AgentCredentialRecord,
        *,
        rest_factory: Callable[[str, str], AsyncRestClient] | None = None,
        ws_factory: Callable[..., WebSocketClient] | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        validate_band_config(config, require_user_key=False)
        self.config = config
        self.credential = credential
        self.state = ConnectionState.DISCONNECTED
        self.reconnect_attempts = 0
        self._rest_factory = rest_factory or (
            lambda api_key, base_url: AsyncRestClient(api_key=api_key, base_url=base_url)
        )
        self._ws_factory = ws_factory or (lambda **kwargs: WebSocketClient(**kwargs))
        self._sleep = sleep_fn
        self._rest: AsyncRestClient | None = None
        self._ws: WebSocketClient | None = None
        self._ws_task: asyncio.Task[None] | None = None
        self._joined_rooms: dict[str, Callable[[Any], Awaitable[None]] | None] = {}

    def _sanitize(self, text: str) -> str:
        return sanitize_band_error(text, secrets=(self.credential.api_key.get_secret_value(),))

    def _get_rest(self) -> AsyncRestClient:
        if self._rest is None:
            self._rest = self._rest_factory(
                self.credential.api_key.get_secret_value(),
                self.config.rest_url,
            )
        return self._rest

    async def verify_identity(self) -> str:
        """Verify agent identity via REST before connecting WebSocket."""
        rest = self._get_rest()
        try:
            me = await asyncio.wait_for(
                rest.agent_api_identity.get_agent_me(),
                timeout=self.config.request_timeout_seconds,
            )
            data = getattr(me, "data", None) or me
            agent_id = getattr(data, "id", None) or (
                data.get("id") if isinstance(data, dict) else None
            )
            if agent_id != self.credential.agent_id:
                raise BandAuthenticationError(
                    f"Identity mismatch: expected {self.credential.agent_id}, got {agent_id}."
                )
            return str(agent_id)
        except BandAuthenticationError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise BandAuthenticationError(
                self._sanitize(f"BAND agent authentication failed: {exc}")
            ) from exc

    async def connect_and_join_room(
        self,
        room_id: str,
        *,
        on_message: Callable[[Any], Awaitable[None]] | None = None,
    ) -> None:
        """Connect WebSocket with bounded retries and join the designated diagnostic room."""
        self.state = ConnectionState.CONNECTING
        last_exc: Exception | None = None

        for attempt in range(self.config.max_reconnect_attempts + 1):
            if attempt > 0:
                self.state = ConnectionState.RECONNECTING
                self.reconnect_attempts += 1
                delay = min(0.5 * (2 ** (attempt - 1)), 8.0) + random.uniform(0.0, 0.25)  # noqa: S311
                await self._sleep(delay)

            ws = self._ws_factory(
                ws_url=self.config.ws_url,
                api_key=self.credential.api_key.get_secret_value(),
                agent_id=self.credential.agent_id,
                connect_timeout=self.config.connect_timeout_seconds,
            )
            self._ws = ws

            async def _noop_room_cb(_: Any) -> None:
                return None

            async def _noop_msg_cb(_: Any) -> None:
                return None

            msg_cb = on_message or _noop_msg_cb
            try:
                if hasattr(ws, "__aenter__"):
                    await asyncio.wait_for(
                        ws.__aenter__(),
                        timeout=self.config.connect_timeout_seconds,
                    )
                try:
                    self._ws_task = asyncio.create_task(
                        ws.run_forever(install_signal_handlers=False)
                    )
                except TypeError:
                    self._ws_task = asyncio.create_task(ws.run_forever())
                await asyncio.wait_for(
                    ws.join_agent_rooms_channel(
                        self.credential.agent_id,
                        _noop_room_cb,
                        _noop_room_cb,
                    ),
                    timeout=self.config.connect_timeout_seconds,
                )
                ready_ev = asyncio.Event()

                def _on_ready(_: Any = None, _ev: asyncio.Event = ready_ev) -> None:
                    _ev.set()

                if hasattr(ws, "is_chat_room_ready"):
                    await asyncio.wait_for(
                        ws.join_chat_room_channel(room_id, msg_cb, on_ready=_on_ready),
                        timeout=self.config.connect_timeout_seconds,
                    )
                    if not ws.is_chat_room_ready(room_id):
                        await asyncio.wait_for(
                            ready_ev.wait(),
                            timeout=self.config.connect_timeout_seconds,
                        )
                else:
                    await asyncio.wait_for(
                        ws.join_chat_room_channel(room_id, msg_cb),
                        timeout=self.config.connect_timeout_seconds,
                    )
                self._joined_rooms[room_id] = msg_cb
                self.state = ConnectionState.CONNECTED
                return
            except asyncio.CancelledError:
                await self.close()
                raise
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                await self._cleanup_ws()

        self.state = ConnectionState.FAILED
        raise BandConnectionError(
            self._sanitize(
                f"Failed to connect BAND WebSocket after {self.config.max_reconnect_attempts + 1} "
                f"attempts: {last_exc}"
            )
        ) from last_exc

    async def rejoin_rooms(self) -> int:
        """Re-join all previously subscribed rooms on the active WebSocket without duplicates."""
        if self._ws is None or self.state != ConnectionState.CONNECTED:
            raise BandConnectionError("Cannot rejoin rooms while WebSocket is not connected.")

        async def _noop_msg_cb(_: Any) -> None:
            return None

        rejoined = 0
        for room_id, callback in list(self._joined_rooms.items()):
            await asyncio.wait_for(
                self._ws.join_chat_room_channel(room_id, callback or _noop_msg_cb),
                timeout=self.config.connect_timeout_seconds,
            )
            rejoined += 1
        return rejoined

    async def send_message(
        self,
        room_id: str,
        content: str,
        *,
        mention_ids: tuple[str, ...] = (),
    ) -> str:
        """Send a bounded message to *room_id* via the official REST client."""
        if len(content.encode("utf-8")) > self.config.max_message_bytes:
            raise BandMessageError("Outbound message exceeds max_message_bytes.")

        mentions = [
            ChatMessageRequestMentionsItem(id=mid, kind="mention") for mid in mention_ids if mid
        ]
        req = ChatMessageRequest(content=content, mentions=mentions)
        rest = self._get_rest()
        try:
            resp = await asyncio.wait_for(
                rest.agent_api_messages.create_agent_chat_message(room_id, message=req),
                timeout=self.config.request_timeout_seconds,
            )
            data = getattr(resp, "data", None) or resp
            msg_id = getattr(data, "id", None) or (
                data.get("id") if isinstance(data, dict) else None
            )
            if not isinstance(msg_id, str) or not msg_id:
                raise BandMessageError("BAND did not return a message ID. Delivery is unknown.")
            return msg_id
        except Exception as exc:  # noqa: BLE001
            raise BandMessageError(
                self._sanitize(f"Failed to send BAND message to room '{room_id}': {exc}")
            ) from exc

    async def list_messages(self, room_id: str, *, limit: int = 20) -> list[Any]:
        """Fetch recent messages in *room_id* via REST."""
        rest = self._get_rest()
        try:
            resp = await asyncio.wait_for(
                rest.agent_api_messages.list_agent_messages(room_id, limit=limit),
                timeout=self.config.request_timeout_seconds,
            )
            data = getattr(resp, "data", None)
            if isinstance(data, list):
                return data
            return []
        except Exception as exc:  # noqa: BLE001
            raise BandMessageError(
                self._sanitize(f"Failed to list BAND messages in room '{room_id}': {exc}")
            ) from exc

    async def _cleanup_ws(self) -> None:
        ws = self._ws
        self._ws = None
        if ws is not None:
            try:
                await ws.end_session()
            except Exception as exc:  # noqa: BLE001
                logger.debug("ws.end_session cleanup error: %s", type(exc).__name__)
        if self._ws_task is not None:
            if not self._ws_task.done():
                self._ws_task.cancel()
                try:
                    await self._ws_task
                except (asyncio.CancelledError, Exception) as exc:  # noqa: BLE001
                    logger.debug("ws task cancel cleanup: %s", type(exc).__name__)
            self._ws_task = None
        if ws is not None and hasattr(ws, "__aexit__"):
            try:
                await ws.__aexit__(None, None, None)
            except Exception as exc:  # noqa: BLE001
                logger.debug("ws.__aexit__ cleanup error: %s", type(exc).__name__)

    async def close(self) -> None:
        """Gracefully close WebSocket and REST clients without leaving orphaned tasks."""
        self.state = ConnectionState.STOPPING
        await self._cleanup_ws()
        if self._rest is not None:
            if hasattr(self._rest, "_client_wrapper"):
                await aclose_rest_client(self._rest)
            elif hasattr(self._rest, "aclose"):
                await self._rest.aclose()
            self._rest = None
        self.state = ConnectionState.STOPPED
