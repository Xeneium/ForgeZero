"""Independent conversation-history management for future ForgeZero agents."""

from collections.abc import Sequence
from dataclasses import dataclass, field

from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse


@dataclass(slots=True)
class ConversationSession:
    """Isolated conversation history for a single agent session.

    Preserves system instructions separately and never shares mutable message
    lists between sessions. When bounded trimming is needed, entire
    request/response turns are dropped from the oldest end so tool-call and
    tool-result message pairs are never split. If `pin_first_turn=True`, the
    initial request/response pair is preserved as an anchor while intermediate
    turns are trimmed.
    """

    session_id: str
    system_prompt: str = ""
    max_messages: int = 40
    pin_first_turn: bool = False
    _messages: list[ModelMessage] = field(default_factory=list, init=False, repr=False)

    def __post_init__(self) -> None:
        if not self.session_id or any(ch.isspace() for ch in self.session_id):
            raise ValueError("session_id must be a non-empty identifier without whitespace.")
        if self.max_messages < 4 if self.pin_first_turn else self.max_messages < 2:
            raise ValueError("max_messages is too small for the configured session.")

    def get_history(self) -> list[ModelMessage]:
        """Return a shallow copy of the session's message history."""
        return list(self._messages)

    def replace_history(self, messages: Sequence[ModelMessage]) -> None:
        """Replace history with a bounded copy, preserving complete turns and optional anchor."""
        copied = list(messages)
        if self.pin_first_turn and len(copied) > self.max_messages and len(copied) >= 4:
            anchor = copied[:2]
            rest = copied[2:]
            while len(anchor) + len(rest) > self.max_messages:
                if (
                    len(rest) >= 2
                    and isinstance(rest[0], ModelRequest)
                    and isinstance(rest[1], ModelResponse)
                ):
                    rest = rest[2:]
                elif rest:
                    rest = rest[1:]
                else:
                    break
            copied = anchor + rest
        else:
            while len(copied) > self.max_messages:
                if (
                    len(copied) >= 2
                    and isinstance(copied[0], ModelRequest)
                    and isinstance(copied[1], ModelResponse)
                ):
                    copied = copied[2:]
                else:
                    copied = copied[1:]
        self._messages = copied

    def clear(self) -> None:
        """Clear all accumulated messages while preserving system_prompt."""
        self._messages.clear()
