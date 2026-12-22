"""Typed, spoof-resistant BAND handoff envelopes and parser/renderer."""

import json
import re
from typing import Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

from forgezero.agents.permissions import HandoffType, validate_handoff_permission
from forgezero.agents.roles import AgentRole
from forgezero.band.events import InboundBandMessage, is_uuid_anchored_mention

_HANDOFF_BLOCK_RE = re.compile(
    r"```forgezero-handoff\s*(\{.*?\})\s*```",
    re.DOTALL,
)
_CTRL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_FAKE_EXECUTION_REF_RE = re.compile(
    r"(?:pytest\s+passed|commit\s+[0-9a-f]{7,40}\s+verified|docker\s+verified)",
    re.IGNORECASE,
)


class HandoffValidationError(ValueError):
    """Raised when a handoff envelope fails schema, size, or anti-spoofing checks."""


class HandoffEnvelope(BaseModel):
    """Strict Pydantic v2 handoff envelope exchanged over BAND."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    protocol_version: Literal["1.0"] = "1.0"
    handoff_id: str = Field(min_length=3, max_length=64)
    correlation_id: str = Field(min_length=3, max_length=64)
    hop_count: int = Field(ge=1, le=50)
    handoff_type: HandoffType
    from_role: AgentRole
    to_role: AgentRole | None = None
    coordination_only: bool = True
    summary: str = Field(min_length=1, max_length=1200)
    details: dict[str, str | int | bool | list[str]] = Field(default_factory=dict)
    evidence_refs: list[str] = Field(default_factory=list, max_length=10)

    @field_validator("summary")
    @classmethod
    def _clean_summary(cls, val: str) -> str:
        cleaned = _CTRL_CHARS_RE.sub("", val).strip()
        if not cleaned:
            raise ValueError("summary must not be empty.")
        return cleaned

    @model_validator(mode="after")
    def _require_coordination_only_unless_verified(self, info: ValidationInfo) -> Self:
        allow_verified = bool(info.context and info.context.get("allow_verified_execution"))
        if not self.coordination_only:
            if not allow_verified:
                raise ValueError("Phase 4 requires coordination_only=True (no execution evidence).")
            has_commit_ref = any(
                re.fullmatch(r"commit:[0-9a-fA-F]{7,40}", ref) for ref in self.evidence_refs
            )
            if not has_commit_ref:
                raise ValueError(
                    "coordination_only=False requires a real 'commit:<sha>' in evidence_refs."
                )
            if self.handoff_type == HandoffType.VERIFICATION_APPROVED:
                has_tests_ref = any(
                    re.fullmatch(r"tests:[0-9a-fA-F]{8,64}", ref) for ref in self.evidence_refs
                )
                has_pytest_passed = "pytest:passed" in self.evidence_refs
                if not (has_tests_ref and has_pytest_passed):
                    raise ValueError(
                        "Verified VERIFICATION_APPROVED requires 'tests:<sha256-prefix>' "
                        "and 'pytest:passed' in evidence_refs."
                    )
        return self

    @field_validator("evidence_refs")
    @classmethod
    def _check_evidence_refs(cls, refs: list[str]) -> list[str]:
        for ref in refs:
            if _FAKE_EXECUTION_REF_RE.search(ref):
                raise ValueError(
                    "Fabricated commit/execution verification references are forbidden."
                )
        return refs

    @field_validator("details")
    @classmethod
    def _check_details_bounded(
        cls, details: dict[str, str | int | bool | list[str]]
    ) -> dict[str, str | int | bool | list[str]]:
        if len(details) > 16:
            raise ValueError("details may contain at most 16 keys.")
        for k, v in details.items():
            if len(k) > 64:
                raise ValueError("details key too long.")
            if isinstance(v, str) and len(v) > 800:
                raise ValueError("details string value too long.")
            if isinstance(v, list) and (len(v) > 20 or any(len(item) > 200 for item in v)):
                raise ValueError("details list value exceeds bounds.")
        return details


class AgentDecision(BaseModel):
    """Structured output schema returned by Groq openai/gpt-oss-20b for each agent turn."""

    model_config = ConfigDict(extra="forbid")

    handoff_type: HandoffType
    to_role: AgentRole | None = None
    summary: str = Field(min_length=1, max_length=1200)
    details: dict[str, str | int | bool | list[str]] = Field(default_factory=dict)
    rationale: str = Field(min_length=1, max_length=600)

    @field_validator("details", mode="before")
    @classmethod
    def _normalize_details(cls, raw: Any) -> dict[str, str | int | bool | list[str]]:
        if not isinstance(raw, dict):
            return {}
        normalized: dict[str, str | int | bool | list[str]] = {}
        for k, v in list(raw.items())[:16]:
            key = str(k)[:64]
            if isinstance(v, (bool, int)):
                normalized[key] = v
            elif isinstance(v, str):
                normalized[key] = v[:800]
            elif isinstance(v, list):
                normalized[key] = [str(item)[:200] for item in v[:20]]
            else:
                normalized[key] = json.dumps(v, ensure_ascii=False)[:800]
        return normalized


def render_band_message(
    envelope: HandoffEnvelope,
    *,
    recipient_agent_name: str | None = None,
    recipient_agent_id: str | None = None,
    max_message_bytes: int = 16384,
) -> str:
    """Render a human-readable BAND message with UUID @[[id]] anchor and fenced JSON block."""
    if recipient_agent_id and recipient_agent_name:
        mention_prefix = f"@[[{recipient_agent_id}]] @{recipient_agent_name} "
    elif recipient_agent_id:
        mention_prefix = f"@[[{recipient_agent_id}]] "
    elif recipient_agent_name:
        mention_prefix = f"@{recipient_agent_name} "
    else:
        mention_prefix = ""
    to_label = envelope.to_role.value if envelope.to_role else "OPERATOR"
    header = (
        f"[{envelope.from_role.value} -> {to_label} | {envelope.handoff_type.value} | "
        f"hop={envelope.hop_count} | corr={envelope.correlation_id}]"
    )
    json_block = envelope.model_dump_json(indent=2)
    rendered = (
        f"{mention_prefix}{header}\n{envelope.summary}\n\n```forgezero-handoff\n{json_block}\n```"
    )
    if len(rendered.encode("utf-8")) > max_message_bytes:
        raise HandoffValidationError("Rendered BAND message exceeds max_message_bytes.")
    return rendered


def parse_band_message(
    content: str,
    *,
    max_message_bytes: int = 16384,
    allow_verified_execution: bool = False,
) -> HandoffEnvelope:
    """Extract and strictly validate HandoffEnvelope from a BAND message string."""
    if len(content.encode("utf-8")) > max_message_bytes:
        raise HandoffValidationError("Inbound BAND message exceeds max_message_bytes.")
    match = _HANDOFF_BLOCK_RE.search(content)
    if not match:
        raise HandoffValidationError("Missing ```forgezero-handoff``` JSON block.")
    try:
        return HandoffEnvelope.model_validate_json(
            match.group(1),
            context={"allow_verified_execution": allow_verified_execution},
        )
    except ValidationError as exc:
        raise HandoffValidationError(f"Invalid handoff envelope: {exc}") from exc


def validate_incoming_handoff(
    event: InboundBandMessage,
    *,
    self_agent_id: str,
    self_agent_name: str,
    self_role: AgentRole,
    peer_roster: dict[str, AgentRole],
    max_hops: int = 6,
    max_message_bytes: int = 16384,
    allow_verified_execution: bool = False,
) -> HandoffEnvelope:
    """Validate sender identity, anti-spoofing, mention routing, permissions, and hop bounds."""
    if event.sender_id == self_agent_id:
        raise HandoffValidationError("Self-echo message rejected.")

    if event.sender_id not in peer_roster:
        raise HandoffValidationError(f"Unauthorized sender '{event.sender_id}' not in room roster.")
    authenticated_sender_role = peer_roster[event.sender_id]

    envelope = parse_band_message(
        event.content,
        max_message_bytes=max_message_bytes,
        allow_verified_execution=allow_verified_execution,
    )

    if envelope.from_role != authenticated_sender_role:
        raise HandoffValidationError(
            f"Spoofed from_role '{envelope.from_role.value}' from authenticated sender "
            f"'{authenticated_sender_role.value}'."
        )

    if envelope.to_role != self_role:
        raise HandoffValidationError(
            f"Handoff addressed to '{envelope.to_role}', not '{self_role.value}'."
        )

    is_mentioned = is_uuid_anchored_mention(
        event.mentions,
        event.content,
        self_agent_id=self_agent_id,
        self_agent_name=self_agent_name,
    )
    if not is_mentioned:
        raise HandoffValidationError(f"Agent '{self_agent_name}' was not explicitly @mentioned.")

    validate_handoff_permission(envelope.from_role, envelope.handoff_type, envelope.to_role)

    if envelope.hop_count > max_hops:
        raise HandoffValidationError(
            f"Handoff hop_count {envelope.hop_count} exceeds max_hops {max_hops}."
        )

    return envelope
