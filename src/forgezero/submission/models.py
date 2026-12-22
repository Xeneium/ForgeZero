"""Strict Pydantic v2 schemas for Phase 11 submission auditing and staging."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

STAGE_NAME_RE = re.compile(r"^stage-[1-9][0-9]*$")


def utc_now_iso() -> str:
    """Return current UTC time in ISO-8601 format."""
    return datetime.now(UTC).isoformat()


class RequirementStatus(StrEnum):
    """Explicit readiness states for submission deliverables and gates."""

    READY = "READY"
    MISSING = "MISSING"
    INVALID = "INVALID"
    UNVERIFIED = "UNVERIFIED"
    MANUAL_REQUIRED = "MANUAL_REQUIRED"
    AWAITING_AUTHORIZATION = "AWAITING_AUTHORIZATION"


class MandateAuditResult(BaseModel):
    """Fair-play and header verification result for a single staged agent mandate."""

    model_config = ConfigDict(extra="forbid")

    role: str
    filename: str
    sha256: str
    has_harness_header: bool
    has_model_header: bool
    leaked_terms_found: list[str] = Field(default_factory=list)
    passed: bool


class SecretAndPiiFinding(BaseModel):
    """Redacted finding emitted by secret, forbidden-file, or local-path scanning."""

    model_config = ConfigDict(extra="forbid")

    file_relpath: str
    line_number: int = Field(ge=0)
    category: Literal["secret_pattern", "local_path", "username", "forbidden_file", "escape_link"]
    redacted_hint: str


class RoomExportCheck(BaseModel):
    """Verification outcome for a supplied BAND Desktop room.json export."""

    model_config = ConfigDict(extra="forbid")

    present: bool
    source_declared: str | None = None
    is_verified_desktop_export: bool = False
    message_count: int | None = None
    distinct_senders: int | None = None
    contains_forbidden_agent_ids: list[str] = Field(default_factory=list)
    status: RequirementStatus
    notes: list[str] = Field(default_factory=list)


class RunUsageEntry(BaseModel):
    """Per-run usage entry sourced strictly from verified local JSON reports."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    requests: int = Field(ge=0)
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    usage_complete: bool = False
    elapsed_seconds: float = Field(ge=0.0)
    estimated_cost_usd: float | None = None
    by_agent: dict[str, dict[str, object]] = Field(default_factory=dict)


class UsageExport(BaseModel):
    """Public usage.json export schema preserving incomplete/null honesty."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = "1.0"
    run_type: Literal["rehearsal", "official_challenge"]
    provider: Literal["groq"] = "groq"
    model: Literal["openai/gpt-oss-20b"] = "openai/gpt-oss-20b"
    runs: list[RunUsageEntry] = Field(default_factory=list)
    total_requests: int = Field(ge=0)
    total_tokens: int | None = None
    measured_tokens_lower_bound: int | None = None
    usage_complete: bool = False
    total_elapsed_seconds: float = Field(ge=0.0)
    estimated_cost_usd: float | None = None
    estimated_list_price_usd: float | None = None
    actual_billed_usd: float | None = None
    pricing_source: str | None = None
    pricing_note: str


class StageArtifactStatus(BaseModel):
    """Status of one official stage output directory (stage-1/, stage-2/, ...)."""

    model_config = ConfigDict(extra="forbid")

    stage_name: str
    present: bool
    file_count: int = Field(ge=0)
    has_git_clean_snapshot: bool
    harness_report_present: bool
    status: RequirementStatus

    @field_validator("stage_name")
    @classmethod
    def _validate_stage_name(cls, value: str) -> str:
        if not STAGE_NAME_RE.fullmatch(value):
            raise ValueError(f"Invalid stage_name {value!r}; expected '^stage-[1-9][0-9]*$'.")
        return value


class SubmissionCopySpec(BaseModel):
    """Length-constrained title and summary copy for the submission form."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=3, max_length=80)
    summary: str = Field(min_length=10, max_length=280)


class FreshCloneAuditResult(BaseModel):
    """Outcome of copying a staged submission bundle into a clean temp dir and verifying it."""

    model_config = ConfigDict(extra="forbid")

    passed: bool
    checked_dir_temp: bool
    files_verified: int = Field(ge=0)
    security_findings_count: int = Field(ge=0)
    harness_check_status: Literal["PASSED", "FAILED", "SKIPPED_NO_HARNESS"]
    notes: list[str] = Field(default_factory=list)


class SubmissionReadinessReport(BaseModel):
    """Machine-readable submission audit report enforcing fail-closed readiness."""

    model_config = ConfigDict(extra="forbid")

    generated_at: str = Field(default_factory=utc_now_iso)
    deadline_utc: str = "2026-12-22T17:00:00Z"
    deadline_note: str = "Provisional 1-day extension — confirm exact cutoff on event hub"
    mode: str
    overall_ready_to_submit: bool
    checks: dict[str, RequirementStatus]
    mandates: list[MandateAuditResult]
    room_export: RoomExportCheck
    stages: list[StageArtifactStatus]
    security_findings: list[SecretAndPiiFinding] = Field(default_factory=list)
    fresh_clone_audit: FreshCloneAuditResult | None = None
    cover_image_staged: bool = False
    unresolved_eligibility_questions: list[str] = Field(default_factory=list)
    manual_actions_remaining: list[str] = Field(default_factory=list)
    copy_spec: SubmissionCopySpec
    allow_execution_default_false: bool

    @model_validator(mode="after")
    def _enforce_ready_invariant(self) -> Self:
        if self.overall_ready_to_submit:
            if not all(status == RequirementStatus.READY for status in self.checks.values()):
                raise ValueError("overall_ready_to_submit=True requires every check to be READY.")
            if not self.room_export.is_verified_desktop_export:
                raise ValueError(
                    "overall_ready_to_submit=True requires verified BAND Desktop room.json."
                )
            if not any(
                s.stage_name == "stage-1" and s.status == RequirementStatus.READY
                for s in self.stages
            ):
                raise ValueError("overall_ready_to_submit=True requires READY stage-1/ artifacts.")
            if self.security_findings:
                raise ValueError("overall_ready_to_submit=True requires zero security findings.")
            if len(self.mandates) != 3 or not all(m.passed for m in self.mandates):
                raise ValueError("overall_ready_to_submit=True requires 3 passing mandates.")
            if self.unresolved_eligibility_questions or self.manual_actions_remaining:
                raise ValueError(
                    "overall_ready_to_submit=True requires zero unresolved questions/actions."
                )
            if not self.allow_execution_default_false:
                raise ValueError(
                    "overall_ready_to_submit=True requires allow_execution_default_false=True."
                )
        return self
