"""Strict Pydantic v2 schemas for sequential multi-stage pipeline execution."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

RUN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{2,47}$")


def utc_now_iso() -> str:
    """Return ISO-8601 UTC timestamp string."""
    return datetime.now(UTC).isoformat()


class StageSpec(BaseModel):
    """One ordered stage specification file discovered in a workspace directory."""

    model_config = ConfigDict(extra="forbid")

    stage_number: int = Field(ge=1)
    stage_name: str
    spec_path: str
    spec_text: str | None = Field(default=None, min_length=5)


class StageOutcome(BaseModel):
    """Auditable outcome of executing and archiving one sequential stage."""

    model_config = ConfigDict(extra="forbid")

    stage_number: int = Field(ge=1)
    stage_name: str
    status: Literal[
        "VERIFIED",
        "FAILED",
        "EXECUTION_BLOCKED",
        "EXECUTION_UNAVAILABLE",
        "HARNESS_FAILED",
        "SERVICE_FAILED",
    ]
    base_commit_sha: str | None = None
    verified_commit_sha: str | None = None
    snapshot_dir: str | None = None
    regression_suites_passed: int = Field(default=0, ge=0)
    regression_suites_total: int = Field(default=0, ge=0)
    service_check_status: str | None = None
    harness_exit_code: int | None = None
    harness_output: str | None = None
    harness_command: list[str] | None = None
    harness_report: str | None = None
    error: str | None = None


class MultiStageConfig(BaseModel):
    """Validated config for a sequential multi-stage run."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    fresh_room_name: str = Field(min_length=3, max_length=80)
    harness_cmd: list[str] | None = None
    harness_timeout_seconds: float = Field(default=180.0, gt=0, le=600)
    require_harness_stage_claim: bool = False
    fresh_memory: Literal[True] = True
    allow_hints: Literal[False] = False
    allow_mid_run_approvals: Literal[False] = False

    @field_validator("run_id")
    @classmethod
    def _validate_run_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not RUN_ID_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid run_id {value!r}.")
        return cleaned


class MultiStageSummary(BaseModel):
    """Summary persisted after sequential stage execution stops or completes."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    created_at: str = Field(default_factory=utc_now_iso)
    highest_verified_stage: int = Field(default=0, ge=0)
    total_stages: int = Field(ge=1)
    all_stages_verified: bool
    result_repo_dir: str | None = None
    stages: list[StageOutcome] = Field(default_factory=list)
    interventions: list[dict[str, str]] = Field(default_factory=list)
