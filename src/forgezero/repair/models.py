"""Strict Pydantic v2 models and checkpoint state for Phase 8 self-healing."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{2,47}$")
COMMIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp string."""
    return datetime.now(UTC).isoformat()


class RepairState(StrEnum):
    """Explicit lifecycle and terminal states for a bounded repair run."""

    INIT = "INIT"
    WAITING_FOR_REPAIR = "WAITING_FOR_REPAIR"
    REPAIR_COMMITTED = "REPAIR_COMMITTED"
    VERIFYING = "VERIFYING"
    REPAIRED_AND_VERIFIED = "REPAIRED_AND_VERIFIED"
    REPAIR_EXHAUSTED = "REPAIR_EXHAUSTED"
    STALLED_NO_CHANGE = "STALLED_NO_CHANGE"
    EXECUTION_BLOCKED = "EXECUTION_BLOCKED"
    EXECUTION_UNAVAILABLE = "EXECUTION_UNAVAILABLE"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
    REPAIR_ERROR = "REPAIR_ERROR"
    INTERRUPTED = "INTERRUPTED"


TERMINAL_REPAIR_STATES: frozenset[RepairState] = frozenset(
    {
        RepairState.REPAIRED_AND_VERIFIED,
        RepairState.REPAIR_EXHAUSTED,
        RepairState.STALLED_NO_CHANGE,
        RepairState.EXECUTION_BLOCKED,
        RepairState.EXECUTION_UNAVAILABLE,
        RepairState.BUDGET_EXCEEDED,
        RepairState.REPAIR_ERROR,
        RepairState.INTERRUPTED,
    }
)


def _validate_sha(value: str) -> str:
    cleaned = value.strip()
    if not COMMIT_SHA_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid commit_sha {value!r}; expected 7-40 hex characters.")
    return cleaned


class RepairDecisionDraft(BaseModel):
    """Structured output returned by FORGE after attempting a tool-based fix."""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=3, max_length=800)
    root_cause: str = Field(min_length=3, max_length=800)
    commit_sha: str | None = None
    blocked_reason: str | None = Field(default=None, max_length=800)

    @field_validator("commit_sha")
    @classmethod
    def _check_optional_sha(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return _validate_sha(value)


class RepairAttemptRecord(BaseModel):
    """Auditable record of a single FORGE repair attempt + SENTINEL verification."""

    model_config = ConfigDict(extra="forbid")

    attempt_number: int = Field(ge=1)
    base_commit_sha: str
    candidate_commit_sha: str | None = None
    forge_summary: str = Field(default="", max_length=800)
    root_cause: str = Field(default="", max_length=800)
    acceptance_verdict_status: str | None = None
    regression_results: list[dict[str, str | bool]] = Field(default_factory=list)
    defect_signature: str | None = None
    dirty_working_tree: bool = False
    error: str | None = Field(default=None, max_length=800)
    started_at: str = Field(default_factory=utc_now_iso)
    finished_at: str | None = None

    @field_validator("base_commit_sha")
    @classmethod
    def _check_base_sha(cls, value: str) -> str:
        return _validate_sha(value)

    @field_validator("candidate_commit_sha")
    @classmethod
    def _check_candidate_sha(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_sha(value)


class RepairRunState(BaseModel):
    """Crash-recoverable checkpoint state for a Phase 8 self-healing run."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    task_id: str = Field(min_length=2, max_length=64)
    correlation_id: str = Field(min_length=3, max_length=64)
    state: RepairState = RepairState.INIT
    max_attempts: int = Field(default=3, ge=1, le=5)
    attempts_used: int = Field(default=0, ge=0)
    initial_commit_sha: str
    current_commit_sha: str
    final_verified_commit_sha: str | None = None
    latest_defect_report: dict[str, Any] | None = None
    attempts: list[RepairAttemptRecord] = Field(default_factory=list)
    handoff_log: list[dict[str, Any]] = Field(default_factory=list)
    failure_reason: str | None = Field(default=None, max_length=1000)
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)

    @field_validator("run_id")
    @classmethod
    def _check_run_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not RUN_ID_RE.fullmatch(cleaned):
            raise ValueError(
                f"Invalid run_id {value!r}; expected 3-48 chars of [A-Za-z0-9_-] "
                "starting alphanumeric."
            )
        return cleaned

    @field_validator("initial_commit_sha", "current_commit_sha")
    @classmethod
    def _check_required_sha(cls, value: str) -> str:
        return _validate_sha(value)

    @field_validator("final_verified_commit_sha")
    @classmethod
    def _check_final_sha(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_sha(value)

    @property
    def is_terminal(self) -> bool:
        """Return True if this repair run has reached a terminal state."""
        return self.state in TERMINAL_REPAIR_STATES
