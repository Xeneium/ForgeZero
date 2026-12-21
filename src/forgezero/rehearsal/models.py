"""Strict Pydantic v2 data models and fail-closed invariants for Phase 9 rehearsal."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

RUN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{3,47}$")
COMMIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
IMAGE_REF_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._/:@-]{1,127}$")


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp string."""
    return datetime.now(UTC).isoformat()


class RehearsalState(StrEnum):
    """Explicit lifecycle and terminal states for a Phase 9 end-to-end rehearsal."""

    PREFLIGHT = "PREFLIGHT"
    SPEC_DISPATCHED = "SPEC_DISPATCHED"
    PLANNING = "PLANNING"
    EXECUTING = "EXECUTING"
    VERIFYING = "VERIFYING"
    REPAIRING = "REPAIRING"
    AUDITING = "AUDITING"
    HANDOVER_READY = "HANDOVER_READY"
    PARTIAL_OR_FAILED = "PARTIAL_OR_FAILED"
    REPAIR_EXHAUSTED = "REPAIR_EXHAUSTED"
    STALLED_NO_CHANGE = "STALLED_NO_CHANGE"
    EXECUTION_BLOCKED = "EXECUTION_BLOCKED"
    EXECUTION_UNAVAILABLE = "EXECUTION_UNAVAILABLE"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
    MAX_HOPS_EXCEEDED = "MAX_HOPS_EXCEEDED"
    TIMED_OUT = "TIMED_OUT"
    POLICY_VIOLATION = "POLICY_VIOLATION"
    INTERRUPTED = "INTERRUPTED"
    FAILED = "FAILED"


TERMINAL_REHEARSAL_STATES: frozenset[RehearsalState] = frozenset(
    {
        RehearsalState.HANDOVER_READY,
        RehearsalState.PARTIAL_OR_FAILED,
        RehearsalState.REPAIR_EXHAUSTED,
        RehearsalState.STALLED_NO_CHANGE,
        RehearsalState.EXECUTION_BLOCKED,
        RehearsalState.EXECUTION_UNAVAILABLE,
        RehearsalState.BUDGET_EXCEEDED,
        RehearsalState.MAX_HOPS_EXCEEDED,
        RehearsalState.TIMED_OUT,
        RehearsalState.POLICY_VIOLATION,
        RehearsalState.INTERRUPTED,
        RehearsalState.FAILED,
    }
)


class RehearsalConfig(BaseModel):
    """Validated bounds and isolation settings for a Phase 9 rehearsal run."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    spec_text: str = Field(min_length=20, max_length=16_000)
    room_name: str = Field(default="ForgeZero Rehearsal", min_length=3, max_length=80)
    use_fresh_room: bool = True
    max_tasks: int = Field(default=3, ge=1, le=5)
    max_repair_attempts: int = Field(default=2, ge=1, le=3)
    max_hops_per_task: int = Field(default=12, ge=4, le=20)
    max_total_groq_requests: int = Field(default=30, ge=5, le=60)
    max_total_tokens: int = Field(default=80_000, ge=4_000, le=500_000)
    max_run_seconds: float = Field(default=480.0, ge=30.0, le=1800.0)
    max_reconnects_per_agent: int = Field(default=2, ge=0, le=5)
    docker_image: str = "forgezero-sandbox:phase1"
    run_ruff: bool = True
    fresh_memory: bool = True

    @field_validator("run_id")
    @classmethod
    def _validate_run_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not RUN_ID_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid run_id {value!r}; expected '^[a-z0-9][a-z0-9_-]{{3,47}}$'.")
        return cleaned

    @field_validator("docker_image")
    @classmethod
    def _validate_image(cls, value: str) -> str:
        cleaned = value.strip()
        if not IMAGE_REF_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid docker_image reference {value!r}.")
        return cleaned


class InterventionRecord(BaseModel):
    """Tamper-evident record of any human, script, or recovery intervention."""

    model_config = ConfigDict(extra="forbid")

    timestamp: str = Field(default_factory=utc_now_iso)
    actor: Literal["human", "operator_script", "harness_recovery"]
    kind: str = Field(min_length=2, max_length=64)
    reason: str = Field(min_length=3, max_length=500)


class TaskOutcomeRecord(BaseModel):
    """Per-task summary captured inside the Phase 9 rehearsal report."""

    model_config = ConfigDict(extra="forbid")

    task_id: str
    owner: str
    title: str
    final_status: str
    attempts_used: int = Field(ge=0)
    initial_commit_sha: str | None = None
    final_commit_sha: str | None = None
    test_file: str | None = None
    test_code_sha256: str | None = None
    defects_found: int = Field(default=0, ge=0)
    regression_checks_run: int = Field(default=0, ge=0)
    regression_all_passed: bool = True


class TranscriptEntry(BaseModel):
    """Single sanitized message captured from the BAND rehearsal room."""

    model_config = ConfigDict(extra="forbid")

    seq: int = Field(ge=1)
    timestamp: str = Field(default_factory=utc_now_iso)
    room_id: str
    message_id: str
    sender_id: str
    sender_role: Literal["OPERATOR", "ATLAS", "FORGE", "SENTINEL"]
    handoff_type: str | None = None
    task_id: str | None = None
    commit_sha: str | None = None
    hop_count: int | None = None
    coordination_only: bool | None = None
    body_redacted: str = Field(max_length=4_000)


class RoomTranscriptReport(BaseModel):
    """SDK-captured room transcript (explicitly not a BAND Desktop export)."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    room_id: str
    room_name: str
    source: Literal["band-sdk-transcript"] = "band-sdk-transcript"
    band_desktop_export: Literal[False] = False
    entries: list[TranscriptEntry] = Field(default_factory=list)


class AgentUsage(BaseModel):
    """Usage metrics snapshot for a single agent identity."""

    model_config = ConfigDict(extra="forbid")

    requests_attempted: int = Field(ge=0)
    requests_succeeded: int = Field(ge=0)
    requests_failed: int = Field(ge=0)
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    elapsed_seconds: float = Field(ge=0.0)
    usage_complete: bool = False


class UsageReport(BaseModel):
    """Aggregate Groq usage report across all three agents."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    provider: Literal["groq"] = "groq"
    model: Literal["openai/gpt-oss-20b"] = "openai/gpt-oss-20b"
    by_agent: dict[str, AgentUsage]
    total_requests: int = Field(ge=0)
    total_requests_succeeded: int = Field(ge=0)
    total_input_tokens: int | None = None
    total_output_tokens: int | None = None
    total_tokens: int | None = None
    usage_complete: bool = False
    total_elapsed_seconds: float = Field(ge=0.0)
    estimated_cost_usd: float | None = None


class PostRunAuditResult(BaseModel):
    """Clean-room independent verification audit of the final deliverable commit."""

    model_config = ConfigDict(extra="forbid")

    verified_commit_sha: str | None = None
    git_clean: bool = False
    files_count: int = Field(default=0, ge=0)
    deliverable_files: list[str] = Field(default_factory=list)
    fresh_snapshot_pytest_ok: bool = False
    fresh_snapshot_ruff_ok: bool | None = None
    cleanup_ok: bool = False
    secret_scan_clean: bool = False
    allow_execution_default_false: bool = True
    passed: bool = False
    notes: list[str] = Field(default_factory=list)


class RehearsalReport(BaseModel):
    """Fail-closed summary report for a Phase 9 end-to-end rehearsal."""

    model_config = ConfigDict(extra="forbid")

    phase: Literal["PHASE_9"] = "PHASE_9"
    run_id: str
    started_at: str
    finished_at: str = Field(default_factory=utc_now_iso)
    room_name: str
    room_id: str | None = None
    agent_ids: dict[str, str] = Field(default_factory=dict)
    mandate_hashes: dict[str, str] = Field(default_factory=dict)
    transport_mode: Literal["real_band", "unit_test_in_memory"]
    execution_mode: Literal["real_docker", "unit_test_mocked", "blocked"]
    inference_provider: Literal["groq"] = "groq"
    inference_model: Literal["openai/gpt-oss-20b"] = "openai/gpt-oss-20b"
    spec_summary: str
    final_state: RehearsalState
    autonomous_clean: bool = False
    interventions: list[InterventionRecord] = Field(default_factory=list)
    final_commit_sha: str | None = None
    deliverable_path: str | None = None
    tasks: list[TaskOutcomeRecord] = Field(default_factory=list)
    organic_defects_detected: int = Field(default=0, ge=0)
    organic_repairs_completed: int = Field(default=0, ge=0)
    post_run_audit: PostRunAuditResult = Field(default_factory=PostRunAuditResult)
    clean_shutdown: bool = False
    leftover_containers: list[str] = Field(default_factory=list)
    failure_reason: str | None = None
    allow_execution_default: bool = False

    @model_validator(mode="after")
    def _enforce_autonomous_clean_invariant(self) -> Self:
        if self.autonomous_clean:
            if len(self.interventions) != 0:
                raise ValueError("autonomous_clean=True requires zero interventions.")
            if self.final_state != RehearsalState.HANDOVER_READY:
                raise ValueError("autonomous_clean=True requires final_state=HANDOVER_READY.")
            if not self.post_run_audit.passed:
                raise ValueError("autonomous_clean=True requires post_run_audit.passed=True.")
            if self.transport_mode != "real_band":
                raise ValueError("autonomous_clean=True requires transport_mode='real_band'.")
            if self.execution_mode != "real_docker":
                raise ValueError("autonomous_clean=True requires execution_mode='real_docker'.")
            if self.inference_provider != "groq" or self.inference_model != "openai/gpt-oss-20b":
                raise ValueError("autonomous_clean=True requires groq openai/gpt-oss-20b.")
        return self


class ArtifactManifest(BaseModel):
    """SHA-256 tamper-evident manifest covering deliverable and report files."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    created_at: str = Field(default_factory=utc_now_iso)
    files: dict[str, str]
