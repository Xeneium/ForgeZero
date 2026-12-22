"""Inbound BAND event validation, mention routing, and bounded deduplication."""

import re
import sqlite3
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from forgezero.band.errors import BandMessageError

_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)
_UUID_MENTION_TOKEN_RE = re.compile(r"@\[\[([0-9a-f-]{8,64})\]\]", re.IGNORECASE)


def is_uuid_anchored_mention(
    mentions: tuple[str, ...],
    content: str,
    *,
    self_agent_id: str,
    self_agent_name: str,
) -> bool:
    """Match self_agent_id strictly when explicit UUID mentions exist; reject other UUIDs."""
    explicit_uuids: set[str] = set()
    for m in mentions:
        if _UUID_RE.fullmatch(m):
            explicit_uuids.add(m.lower())
    for token_id in _UUID_MENTION_TOKEN_RE.findall(content):
        if _UUID_RE.fullmatch(token_id):
            explicit_uuids.add(token_id.lower())

    self_id_lower = self_agent_id.lower()
    if explicit_uuids:
        return self_id_lower in explicit_uuids

    if self_agent_id in mentions or f"@[[{self_agent_id}]]" in content:
        return True
    if self_agent_name in mentions:
        return True
    return bool(re.search(rf"@{re.escape(self_agent_name)}(?![A-Za-z0-9_-])", content))


@dataclass(frozen=True, slots=True)
class InboundBandMessage:
    """Validated inbound BAND chat message."""

    message_id: str
    room_id: str
    sender_id: str
    sender_name: str | None
    content: str
    mentions: tuple[str, ...]
    timestamp: str | None = None
    correlation_id: str | None = None


class BoundedDeduplicator:
    """Bounded message-ID deduplicator with optional workspace-local SQLite persistence."""

    def __init__(
        self,
        max_entries: int = 1024,
        *,
        store_path: str | Path | None = None,
    ) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be at least 1.")
        self._max_entries = max_entries
        self._order: deque[str] = deque()
        self._seen: set[str] = set()
        self._store_path = Path(store_path) if store_path is not None else None
        if self._store_path is not None:
            self._store_path.parent.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(self._store_path) as conn:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS seen_messages ("
                    "seq INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "message_id TEXT UNIQUE NOT NULL)"
                )
                rows = conn.execute(
                    "SELECT message_id FROM seen_messages ORDER BY seq ASC"
                ).fetchall()
                for (mid,) in rows[-self._max_entries :]:
                    self._order.append(mid)
                    self._seen.add(mid)

    def contains(self, message_id: str) -> bool:
        """Return True if *message_id* is currently recorded without mutating state."""
        return message_id in self._seen

    def seen_or_add(self, message_id: str) -> bool:
        """Return True if *message_id* was already seen; otherwise record it and return False."""
        if message_id in self._seen:
            return True
        if len(self._order) >= self._max_entries:
            oldest = self._order.popleft()
            self._seen.discard(oldest)
        self._order.append(message_id)
        self._seen.add(message_id)

        if self._store_path is not None:
            with sqlite3.connect(self._store_path) as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO seen_messages (message_id) VALUES (?)",
                    (message_id,),
                )
                conn.execute(
                    "DELETE FROM seen_messages WHERE seq NOT IN ("
                    "SELECT seq FROM seen_messages ORDER BY seq DESC LIMIT ?)",
                    (self._max_entries,),
                )
        return False

    def __len__(self) -> int:
        return len(self._seen)


def _get(obj: Any, key: str) -> Any:
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)


def summarize_event_schema(raw_event: Any) -> dict[str, str]:
    """Return a sanitized {field_name: type_name} schema summary without values."""
    payload = _get(raw_event, "message") or _get(raw_event, "data") or raw_event
    if isinstance(payload, dict):
        return {str(k): type(v).__name__ for k, v in payload.items()}
    fields = getattr(type(payload), "model_fields", None)
    if isinstance(fields, dict):
        return {k: type(getattr(payload, k, None)).__name__ for k in fields}
    return {"type": type(payload).__name__}


def parse_and_validate_event(
    raw_event: Any,
    *,
    max_message_bytes: int = 16384,
    default_room_id: str | None = None,
) -> InboundBandMessage:
    """Validate an incoming BAND message payload and return InboundBandMessage."""
    if raw_event is None:
        raise BandMessageError("Empty BAND event payload.")

    payload = _get(raw_event, "message") or _get(raw_event, "data") or raw_event
    message_id = _get(payload, "id") or _get(payload, "message_id")
    room_id = (
        _get(payload, "chat_id")
        or _get(payload, "room_id")
        or _get(payload, "chat_room_id")
        or default_room_id
    )
    sender_id = (
        _get(payload, "sender_id")
        or _get(_get(payload, "sender"), "id")
        or _get(payload, "user_id")
        or _get(payload, "agent_id")
    )
    sender_name = _get(payload, "sender_name") or _get(_get(payload, "sender"), "name")
    content = _get(payload, "content")

    if not isinstance(message_id, str) or not message_id:
        raise BandMessageError("BAND message missing id.")
    if not isinstance(room_id, str) or not room_id:
        raise BandMessageError("BAND message missing room_id/chat_id.")
    if not isinstance(sender_id, str) or not sender_id:
        raise BandMessageError("BAND message missing sender_id.")
    if not isinstance(content, str) or not content.strip():
        raise BandMessageError("BAND message missing non-empty string content.")
    if len(content.encode("utf-8")) > max_message_bytes:
        raise BandMessageError("BAND message content exceeds max_message_bytes.")

    raw_mentions = _get(payload, "mentions") or _get(_get(payload, "metadata"), "mentions") or ()
    mentions: list[str] = []
    if isinstance(raw_mentions, (list, tuple)):
        for item in raw_mentions:
            if isinstance(item, str):
                mentions.append(item)
            else:
                mid = _get(item, "id") or _get(item, "agent_id") or _get(item, "name")
                if isinstance(mid, str) and mid:
                    mentions.append(mid)

    ts = _get(payload, "inserted_at") or _get(payload, "timestamp")
    corr = _get(payload, "correlation_id") or _get(payload, "reply_to_id")
    return InboundBandMessage(
        message_id=message_id,
        room_id=room_id,
        sender_id=sender_id,
        sender_name=sender_name if isinstance(sender_name, str) else None,
        content=content,
        mentions=tuple(mentions),
        timestamp=ts if isinstance(ts, str) else None,
        correlation_id=corr if isinstance(corr, str) else None,
    )


def should_respond(
    msg: InboundBandMessage,
    *,
    responder_id: str,
    responder_name: str,
    allowed_room_id: str,
    allowed_sender_ids: frozenset[str],
    deduplicator: BoundedDeduplicator,
) -> tuple[bool, str]:
    """Enforce self-echo, room, sender, mention, and deduplication guards."""
    if msg.sender_id == responder_id:
        return False, "self_message"
    if msg.room_id != allowed_room_id:
        return False, "unauthorized_room"
    if msg.sender_id not in allowed_sender_ids:
        return False, "unauthorized_sender"

    is_mentioned = is_uuid_anchored_mention(
        msg.mentions,
        msg.content,
        self_agent_id=responder_id,
        self_agent_name=responder_name,
    )
    if not is_mentioned:
        return False, "not_mentioned"

    if deduplicator.seen_or_add(msg.message_id):
        return False, "duplicate_message"

    return True, "authorized"
