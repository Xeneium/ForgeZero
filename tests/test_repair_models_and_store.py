"""Unit tests for Phase 8 repair models and atomic RepairStore."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from forgezero.paths import WorkspaceBoundaryError
from forgezero.repair.models import RepairAttemptRecord, RepairRunState, RepairState
from forgezero.repair.store import RepairStore, RepairStoreError


def test_repair_run_state_validation_bounds() -> None:
    sha = "a" * 40
    run = RepairRunState(
        run_id="run-001",
        task_id="T-001",
        correlation_id="corr-1",
        initial_commit_sha=sha,
        current_commit_sha=sha,
        max_attempts=3,
    )
    assert run.is_terminal is False
    assert run.model_copy(update={"state": RepairState.REPAIRED_AND_VERIFIED}).is_terminal is True

    with pytest.raises(ValidationError):
        RepairRunState(
            run_id="../escape",
            task_id="T-001",
            correlation_id="corr-1",
            initial_commit_sha=sha,
            current_commit_sha=sha,
        )

    with pytest.raises(ValidationError):
        RepairRunState(
            run_id="run-002",
            task_id="T-001",
            correlation_id="corr-1",
            initial_commit_sha=sha,
            current_commit_sha=sha,
            max_attempts=6,
        )

    with pytest.raises(ValidationError):
        RepairRunState(
            run_id="run-003",
            task_id="T-001",
            correlation_id="corr-1",
            initial_commit_sha="HEAD",
            current_commit_sha=sha,
        )

    with pytest.raises(ValidationError):
        RepairRunState(
            run_id="run-004",
            task_id="T-001",
            correlation_id="corr-1",
            initial_commit_sha=sha,
            current_commit_sha=sha,
            extra_field="nope",  # type: ignore[call-arg]
        )


def test_repair_store_atomic_roundtrip_and_traversal_rejection(tmp_path: Path) -> None:
    sha_a = "a" * 40
    sha_b = "b" * 40
    store = RepairStore(workspace_root=tmp_path)
    run = RepairRunState(
        run_id="repair-roundtrip-01",
        task_id="T-001",
        correlation_id="corr-rt",
        state=RepairState.REPAIR_COMMITTED,
        attempts_used=1,
        initial_commit_sha=sha_a,
        current_commit_sha=sha_b,
        latest_defect_report={"report_id": "rep-1", "defects": []},
        attempts=[
            RepairAttemptRecord(
                attempt_number=1,
                base_commit_sha=sha_a,
                candidate_commit_sha=sha_b,
                forge_summary="Fixed formula",
            )
        ],
        handoff_log=[{"handoff_type": "DEFECT_REPORT", "hop_count": 1}],
    )
    saved_path = store.save(run)
    assert saved_path.is_file()
    assert store.exists("repair-roundtrip-01")
    assert store.list_run_ids() == ["repair-roundtrip-01"]

    fresh_store = RepairStore(workspace_root=tmp_path)
    loaded = fresh_store.load("repair-roundtrip-01")
    assert loaded.current_commit_sha == sha_b
    assert loaded.attempts[0].forge_summary == "Fixed formula"
    assert loaded.handoff_log[0]["handoff_type"] == "DEFECT_REPORT"

    with pytest.raises(RepairStoreError):
        store.load("../evil")

    with pytest.raises(WorkspaceBoundaryError):
        RepairStore(base_dir=Path("../outside"), workspace_root=tmp_path)
