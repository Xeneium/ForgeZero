"""Unit tests for Phase 9 rehearsal models, invariants, artifacts, and secret scanning."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from forgezero.rehearsal import (
    ArtifactSecurityError,
    InterventionRecord,
    PostRunAuditResult,
    RehearsalConfig,
    RehearsalReport,
    RehearsalState,
    RoomTranscriptReport,
    TranscriptEntry,
    UsageReport,
    verify_manifest_integrity,
    write_rehearsal_bundle,
)


def _passing_audit() -> PostRunAuditResult:
    return PostRunAuditResult(
        verified_commit_sha="a" * 40,
        git_clean=True,
        files_count=1,
        deliverable_files=["ledger.py"],
        fresh_snapshot_pytest_ok=True,
        fresh_snapshot_ruff_ok=True,
        cleanup_ok=True,
        secret_scan_clean=True,
        allow_execution_default_false=True,
        passed=True,
    )


def test_rehearsal_config_validation() -> None:
    cfg = RehearsalConfig(run_id="reh-001", spec_text="Build a small pure-Python ledger module.")
    assert cfg.room_name == "ForgeZero Rehearsal"
    assert cfg.max_repair_attempts == 2

    with pytest.raises(ValidationError):
        RehearsalConfig(run_id="../escape", spec_text="Valid spec text with enough length.")

    with pytest.raises(ValidationError):
        RehearsalConfig(run_id="reh-002", spec_text="too short")


def test_rehearsal_report_autonomous_clean_invariants() -> None:
    base_kwargs = {
        "run_id": "reh-001",
        "started_at": "2026-12-19T00:00:00+00:00",
        "room_name": "ForgeZero Rehearsal",
        "transport_mode": "real_band",
        "execution_mode": "real_docker",
        "spec_summary": "Ledger module",
        "final_state": RehearsalState.HANDOVER_READY,
        "post_run_audit": _passing_audit(),
        "autonomous_clean": True,
    }
    ok = RehearsalReport(**base_kwargs)
    assert ok.autonomous_clean is True

    # Reject if interventions present
    with pytest.raises(ValidationError, match="zero interventions"):
        RehearsalReport(
            **{
                **base_kwargs,
                "interventions": [
                    InterventionRecord(actor="human", kind="hint", reason="Gave a hint")
                ],
            }
        )

    # Reject if mock transport or mocked docker
    with pytest.raises(ValidationError, match="real_band"):
        RehearsalReport(**{**base_kwargs, "transport_mode": "unit_test_in_memory"})

    with pytest.raises(ValidationError, match="real_docker"):
        RehearsalReport(**{**base_kwargs, "execution_mode": "unit_test_mocked"})

    # Reject if audit failed
    with pytest.raises(ValidationError, match="post_run_audit.passed"):
        RehearsalReport(**{**base_kwargs, "post_run_audit": PostRunAuditResult(passed=False)})


def test_bundle_atomic_write_manifest_tamper_and_secret_block(tmp_path: Path) -> None:
    deliv = tmp_path / "deliv"
    deliv.mkdir()
    (deliv / "ledger.py").write_text("VALUE = 1\n", encoding="utf-8")

    report = RehearsalReport(
        run_id="reh-art-01",
        started_at="2026-12-19T00:00:00+00:00",
        room_name="ForgeZero Rehearsal",
        transport_mode="real_band",
        execution_mode="real_docker",
        spec_summary="Ledger",
        final_state=RehearsalState.HANDOVER_READY,
        post_run_audit=_passing_audit(),
        autonomous_clean=True,
    )
    usage = UsageReport(
        run_id="reh-art-01",
        by_agent={},
        total_requests=3,
        total_requests_succeeded=3,
        total_elapsed_seconds=5.0,
    )
    transcript = RoomTranscriptReport(
        run_id="reh-art-01",
        room_id="room-1",
        room_name="ForgeZero Rehearsal",
        entries=[
            TranscriptEntry(
                seq=1,
                room_id="room-1",
                message_id="m-1",
                sender_id="op-1",
                sender_role="OPERATOR",
                body_redacted="@forgezero_atlas Build ledger",
            )
        ],
    )
    bundle_dir, manifest = write_rehearsal_bundle(
        workspace_root=tmp_path,
        run_id="reh-art-01",
        report=report,
        usage=usage,
        transcript=transcript,
        deliverable_snapshot_dir=deliv,
    )
    assert manifest.files["reports/phase9_rehearsal_report.json"]
    assert manifest.files["deliverable/ledger.py"]
    assert (bundle_dir / "phase9_room_transcript.json").is_file()
    tr_text = (bundle_dir / "phase9_room_transcript.json").read_text(encoding="utf-8")
    assert '"source": "band-sdk-transcript"' in tr_text
    assert '"band_desktop_export": false' in tr_text

    ok, mismatches = verify_manifest_integrity(
        manifest=manifest,
        bundle_dir=bundle_dir,
        deliverable_snapshot_dir=deliv,
    )
    assert ok is True and mismatches == []

    # Tampering a deliverable byte fails manifest verification
    (deliv / "ledger.py").write_text("VALUE = 2\n", encoding="utf-8")
    ok2, mismatches2 = verify_manifest_integrity(
        manifest=manifest,
        bundle_dir=bundle_dir,
        deliverable_snapshot_dir=deliv,
    )
    assert ok2 is False and "tampered:deliverable/ledger.py" in mismatches2

    # Raw secret canary raises ArtifactSecurityError
    canary = "gsk_supersecretcanary1234567890"
    bad_report = report.model_copy(update={"spec_summary": f"leaked {canary}"})
    with pytest.raises(ArtifactSecurityError):
        write_rehearsal_bundle(
            workspace_root=tmp_path,
            run_id="reh-leak-01",
            report=bad_report,
            usage=usage,
            transcript=transcript,
            known_secrets=(canary,),
        )


def test_expanded_secret_redaction_and_private_key_detection() -> None:
    """Expanded patterns redact synthetic credentials and flag PEM private key headers."""
    from forgezero.rehearsal.artifacts import (
        assert_no_raw_secrets,
        has_private_key_material,
        sanitize_text,
    )

    synthetic_gh = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2"
    synthetic_aws = "AKIA" + "0123456789ABCDEF"
    synthetic_url = "https://user:pass_synthetic@example.com/path"
    synthetic_pem = "-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----"
    synthetic_band = "band_" + "synthetic_secret_0001"

    assert has_private_key_material(synthetic_pem) is True
    assert has_private_key_material("normal task specification") is False

    for sample in (synthetic_gh, synthetic_aws, synthetic_url, synthetic_pem, synthetic_band):
        cleaned = sanitize_text(sample)
        assert sample not in cleaned
        with pytest.raises(ArtifactSecurityError):
            assert_no_raw_secrets(sample)
