"""Unit tests for Phase 7 verification and defect models."""

from __future__ import annotations

import hashlib

import pytest
from pydantic import ValidationError

from forgezero.verification.models import (
    CheckResultSummary,
    DefectItem,
    DefectReport,
    DefectSeverity,
    GeneratedAcceptanceSuite,
    VerificationStatus,
    VerificationVerdict,
)


def _passing_pytest() -> CheckResultSummary:
    return CheckResultSummary(
        operation="pytest",
        ok=True,
        status="passed",
        exit_code=0,
        timed_out=False,
        cleanup_ok=True,
    )


def _sample_defect() -> DefectItem:
    return DefectItem(
        defect_id="D-001",
        severity=DefectSeverity.HIGH,
        source_check="pytest",
        criterion_ref="T-001",
        summary="FAILED test_acceptance.py::test_edge",
        evidence_excerpt="AssertionError: expected ValueError",
    )


def test_verification_verdict_fail_closed_invariants() -> None:
    sha = "a" * 40
    # Valid APPROVED verdict
    ok_verdict = VerificationVerdict(
        task_id="T-001",
        commit_sha=sha,
        status=VerificationStatus.APPROVED,
        approved=True,
        checks=[_passing_pytest()],
    )
    assert ok_verdict.approved is True

    # Cannot approve without pytest check
    with pytest.raises(ValidationError, match="at least one executed pytest check"):
        VerificationVerdict(
            task_id="T-001",
            commit_sha=sha,
            status=VerificationStatus.APPROVED,
            approved=True,
            checks=[
                CheckResultSummary(
                    operation="ruff",
                    ok=True,
                    status="passed",
                    exit_code=0,
                    cleanup_ok=True,
                )
            ],
        )

    # Cannot approve when timed_out=True or cleanup_ok=False
    with pytest.raises(ValidationError, match="every check to pass cleanly"):
        VerificationVerdict(
            task_id="T-001",
            commit_sha=sha,
            status=VerificationStatus.APPROVED,
            approved=True,
            checks=[
                CheckResultSummary(
                    operation="pytest",
                    ok=True,
                    status="passed",
                    exit_code=0,
                    timed_out=True,
                    cleanup_ok=True,
                )
            ],
        )

    with pytest.raises(ValidationError, match="every check to pass cleanly"):
        VerificationVerdict(
            task_id="T-001",
            commit_sha=sha,
            status=VerificationStatus.APPROVED,
            approved=True,
            checks=[
                CheckResultSummary(
                    operation="pytest",
                    ok=True,
                    status="passed",
                    exit_code=0,
                    timed_out=False,
                    cleanup_ok=False,
                )
            ],
        )

    # Cannot approve with defect_report attached
    with pytest.raises(ValidationError, match="cannot carry a defect_report"):
        VerificationVerdict(
            task_id="T-001",
            commit_sha=sha,
            status=VerificationStatus.APPROVED,
            approved=True,
            checks=[_passing_pytest()],
            defect_report=DefectReport(
                report_id="rep-1",
                task_id="T-001",
                commit_sha=sha,
                summary="Unexpected defect",
                defects=[_sample_defect()],
                reproduction_command="pytest -q",
            ),
        )

    # REJECTED requires non-empty defect_report
    with pytest.raises(ValidationError, match="non-empty defect_report"):
        VerificationVerdict(
            task_id="T-001",
            commit_sha=sha,
            status=VerificationStatus.REJECTED,
            approved=False,
            checks=[_passing_pytest()],
            defect_report=None,
        )


def test_generated_suite_and_defect_report_validation() -> None:
    code = "def test_ok() -> None:\n    assert 1 + 1 == 2\n"
    digest = hashlib.sha256(code.encode("utf-8")).hexdigest()

    for bad_name in ("../evil.py", "test_a/b.py", "not_a_test.py"):
        with pytest.raises(ValidationError):
            GeneratedAcceptanceSuite(
                task_id="T-001",
                test_filename=bad_name,
                test_code=code,
                criteria_covered=["Works"],
                code_sha256=digest,
            )

    with pytest.raises(ValidationError):
        DefectReport(
            report_id="rep-1",
            task_id="T-001",
            commit_sha="HEAD",
            summary="Bad sha",
            defects=[_sample_defect()],
            reproduction_command="pytest -q",
        )

    with pytest.raises(ValidationError):
        DefectReport(
            report_id="rep-1",
            task_id="T-001",
            commit_sha="b" * 40,
            summary="Extra field",
            defects=[_sample_defect()],
            reproduction_command="pytest -q",
            unknown_field="nope",  # type: ignore[call-arg]
        )
