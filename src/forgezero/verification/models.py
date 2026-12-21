"""Strict Pydantic v2 models and fail-closed verdict invariants for Phase 7."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

TEST_FILENAME_RE = re.compile(r"^test_[a-z0-9_]{1,48}\.py$")
COMMIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,63}$")


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp string."""
    return datetime.now(UTC).isoformat()


class VerificationStatus(StrEnum):
    """Terminal outcomes for SENTINEL exact-commit verification."""

    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXECUTION_BLOCKED = "EXECUTION_BLOCKED"
    EXECUTION_UNAVAILABLE = "EXECUTION_UNAVAILABLE"
    TEST_GENERATION_FAILED = "TEST_GENERATION_FAILED"
    ERROR = "ERROR"


class DefectSeverity(StrEnum):
    """Severity levels for defects reported by SENTINEL."""

    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class GeneratedTestDraft(BaseModel):
    """Structured LLM output schema for independent acceptance-test generation."""

    model_config = ConfigDict(extra="forbid")

    test_filename: str = Field(min_length=8, max_length=56)
    test_code: str = Field(min_length=20, max_length=32_000)
    criteria_covered: list[str] = Field(min_length=1, max_length=15)

    @field_validator("test_filename")
    @classmethod
    def _validate_filename(cls, value: str) -> str:
        cleaned = value.strip()
        if not TEST_FILENAME_RE.fullmatch(cleaned):
            raise ValueError(
                f"Invalid test_filename {value!r}; expected '^test_[a-z0-9_]{{1,48}}\\.py$'."
            )
        return cleaned

    @field_validator("criteria_covered")
    @classmethod
    def _validate_criteria(cls, values: list[str]) -> list[str]:
        cleaned = [item.strip() for item in values if item and item.strip()]
        if not cleaned:
            raise ValueError("criteria_covered must contain at least one non-empty item.")
        return cleaned


class GeneratedAcceptanceSuite(BaseModel):
    """Validated independent pytest acceptance suite with deterministic SHA-256."""

    model_config = ConfigDict(extra="forbid")

    task_id: str
    test_filename: str
    test_code: str = Field(min_length=20, max_length=32_000)
    criteria_covered: list[str] = Field(min_length=1, max_length=15)
    code_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("task_id")
    @classmethod
    def _validate_task_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not TASK_ID_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid task_id {value!r}.")
        return cleaned

    @field_validator("test_filename")
    @classmethod
    def _validate_filename(cls, value: str) -> str:
        cleaned = value.strip()
        if not TEST_FILENAME_RE.fullmatch(cleaned):
            raise ValueError(
                f"Invalid test_filename {value!r}; expected '^test_[a-z0-9_]{{1,48}}\\.py$'."
            )
        return cleaned

    @field_validator("criteria_covered")
    @classmethod
    def _validate_criteria(cls, values: list[str]) -> list[str]:
        cleaned = [item.strip() for item in values if item and item.strip()]
        if not cleaned:
            raise ValueError("criteria_covered must contain at least one non-empty item.")
        return cleaned


class CheckResultSummary(BaseModel):
    """Bounded, secret-redacted summary of a single sandboxed check."""

    model_config = ConfigDict(extra="forbid")

    operation: Literal["pytest", "ruff"]
    ok: bool
    status: str = Field(min_length=1, max_length=64)
    exit_code: int | None = None
    timed_out: bool = False
    truncated: bool = False
    cleanup_ok: bool | None = None
    stdout_excerpt: str = Field(default="", max_length=4000)
    stderr_excerpt: str = Field(default="", max_length=4000)


class DefectItem(BaseModel):
    """A single actionable defect discovered during verification."""

    model_config = ConfigDict(extra="forbid")

    defect_id: str = Field(pattern=r"^D-\d{3,}$")
    severity: DefectSeverity
    source_check: Literal["pytest", "ruff", "snapshot", "test_generation", "sandbox"]
    criterion_ref: str = Field(min_length=1, max_length=200)
    summary: str = Field(min_length=3, max_length=400)
    evidence_excerpt: str = Field(default="", max_length=2000)


class DefectReport(BaseModel):
    """Structured defect report attached to a REJECTED verification verdict."""

    model_config = ConfigDict(extra="forbid")

    report_id: str = Field(min_length=3, max_length=64)
    task_id: str = Field(min_length=2, max_length=64)
    commit_sha: str
    summary: str = Field(min_length=3, max_length=600)
    defects: list[DefectItem] = Field(min_length=1, max_length=20)
    reproduction_command: str = Field(min_length=3, max_length=400)
    created_at: str = Field(default_factory=utc_now_iso)

    @field_validator("commit_sha")
    @classmethod
    def _validate_sha(cls, value: str) -> str:
        cleaned = value.strip()
        if not COMMIT_SHA_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid commit_sha {value!r}; expected 7-40 hex characters.")
        return cleaned


class VerificationVerdict(BaseModel):
    """Fail-closed SENTINEL verification verdict for an exact commit SHA."""

    model_config = ConfigDict(extra="forbid")

    task_id: str
    commit_sha: str
    status: VerificationStatus
    approved: bool
    test_file: str | None = None
    test_code_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    checks: list[CheckResultSummary] = Field(default_factory=list)
    defect_report: DefectReport | None = None
    verified_at: str = Field(default_factory=utc_now_iso)

    @field_validator("commit_sha")
    @classmethod
    def _validate_sha(cls, value: str) -> str:
        cleaned = value.strip()
        if not COMMIT_SHA_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid commit_sha {value!r}; expected 7-40 hex characters.")
        return cleaned

    @model_validator(mode="after")
    def _enforce_verdict_invariants(self) -> Self:
        if self.approved:
            if self.status != VerificationStatus.APPROVED:
                raise ValueError("approved=True requires status=APPROVED.")
            if self.defect_report is not None:
                raise ValueError("approved=True cannot carry a defect_report.")
            pytest_checks = [c for c in self.checks if c.operation == "pytest"]
            if not pytest_checks:
                raise ValueError("approved=True requires at least one executed pytest check.")
            for check in self.checks:
                if not check.ok or check.timed_out or check.cleanup_ok is not True:
                    raise ValueError(
                        f"approved=True requires every check to pass cleanly "
                        f"(failed on {check.operation}: ok={check.ok}, "
                        f"timed_out={check.timed_out}, cleanup_ok={check.cleanup_ok})."
                    )
        if self.status == VerificationStatus.APPROVED and not self.approved:
            raise ValueError("status=APPROVED requires approved=True.")
        if self.status == VerificationStatus.REJECTED:
            if self.approved:
                raise ValueError("status=REJECTED requires approved=False.")
            if self.defect_report is None or len(self.defect_report.defects) < 1:
                raise ValueError("status=REJECTED requires a non-empty defect_report.")
        return self
