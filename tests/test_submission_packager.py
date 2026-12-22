"""Unit tests for Phase 11 submission bundle staging and tamper verification."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from forgezero.submission.packager import stage_submission_bundle, verify_submission_bundle
from forgezero.submission.validator import SubmissionSecurityError


def _make_fake_usage_report(workspace: Path) -> Path:
    rdir = workspace / ".forgezero" / "reports"
    rdir.mkdir(parents=True, exist_ok=True)
    report = rdir / "phase9_usage.json"
    report.write_text(
        json.dumps(
            {
                "run_id": "reh-test-01",
                "total_requests": 0,
                "total_input_tokens": None,
                "total_output_tokens": None,
                "total_tokens": None,
                "usage_complete": False,
                "total_elapsed_seconds": 1.2,
                "by_agent": {},
            }
        ),
        encoding="utf-8",
    )
    return report


def test_stage_bundle_is_complete_honest_and_tamper_evident(tmp_path: Path) -> None:
    usage_path = _make_fake_usage_report(tmp_path)
    bundle_dir = tmp_path / ".forgezero" / "submission_package"

    readiness = stage_submission_bundle(
        workspace_root=tmp_path,
        bundle_dir=bundle_dir,
        usage_report_paths=[usage_path],
    )

    assert readiness.overall_ready_to_submit is False
    assert readiness.allow_execution_default_false is True
    assert not (bundle_dir / "room.json").exists()
    assert not (bundle_dir / "stage-1").exists()
    assert (bundle_dir / "ROOM_EXPORT_REQUIRED.txt").is_file()
    for rel in (
        "README.md",
        "FACTORY.md",
        "mandates/atlas.md",
        "mandates/forge.md",
        "mandates/sentinel.md",
        "usage.json",
        "presentation/PRESENTATION_OUTLINE.txt",
        "demo/DEMO_VIDEO_SCRIPT.txt",
        "SUBMISSION_COPY.json",
        "SUBMISSION_READINESS.json",
        "CHECKSUMS.sha256",
    ):
        assert (bundle_dir / rel).is_file(), f"Missing staged file: {rel}"

    ok, issues = verify_submission_bundle(bundle_dir)
    assert ok is True, issues
    assert issues == []

    # Tamper a single byte and verify detection
    readme = bundle_dir / "README.md"
    readme.write_text(readme.read_text(encoding="utf-8") + " ", encoding="utf-8")
    ok_after, issues_after = verify_submission_bundle(bundle_dir)
    assert ok_after is False
    assert any("README.md" in item for item in issues_after)


def test_stage_bundle_fails_closed_on_secret_canary_in_official_stage(tmp_path: Path) -> None:
    usage_path = _make_fake_usage_report(tmp_path)
    stages_src = tmp_path / "official_stages"
    stage1 = stages_src / "stage-1"
    stage1.mkdir(parents=True)
    canary = "gsk_" + "syntheticLeakCanary123456"
    (stage1 / "app.py").write_text(f'API_KEY = "{canary}"\n', encoding="utf-8")

    bundle_dir = tmp_path / ".forgezero" / "submission_package"
    with pytest.raises(SubmissionSecurityError):
        stage_submission_bundle(
            workspace_root=tmp_path,
            bundle_dir=bundle_dir,
            usage_report_paths=[usage_path],
            official_stages_dir=stages_src,
        )


def test_stage_bundle_cover_image_magic_bytes_and_mode3_checks(tmp_path: Path) -> None:
    usage_path = _make_fake_usage_report(tmp_path)
    bundle_dir = tmp_path / ".forgezero" / "submission_package"

    fake_png = tmp_path / "fake.png"
    fake_png.write_text("not really a png", encoding="utf-8")
    with pytest.raises(SubmissionSecurityError, match="magic-byte"):
        stage_submission_bundle(
            workspace_root=tmp_path,
            bundle_dir=bundle_dir,
            usage_report_paths=[usage_path],
            cover_image_path=fake_png,
        )

    real_png = tmp_path / "cover.png"
    real_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
    room_file = tmp_path / "desktop_room.json"
    room_file.write_text(
        json.dumps(
            {
                "messages": [
                    {"sender_id": "atlas", "content": "plan"},
                    {"sender_id": "forge", "content": "build"},
                    {"sender_id": "sentinel", "content": "verify"},
                ]
            }
        ),
        encoding="utf-8",
    )
    stages_src = tmp_path / "official_stages"
    (stages_src / "stage-1").mkdir(parents=True)
    (stages_src / "stage-1" / "app.py").write_text("ok = True\n", encoding="utf-8")

    readiness = stage_submission_bundle(
        workspace_root=tmp_path,
        bundle_dir=bundle_dir,
        usage_report_paths=[usage_path],
        room_json_path=room_file,
        confirm_desktop_export=True,
        official_stages_dir=stages_src,
        cover_image_path=real_png,
        confirm_pdf_ready=True,
        confirm_video_url_ready=True,
    )
    assert readiness.cover_image_staged is True
    assert (bundle_dir / "assets" / "forgezero_cover.png").is_file()
    assert "![ForgeZero](assets/forgezero_cover.png)" in (bundle_dir / "README.md").read_text(
        encoding="utf-8"
    )
    assert readiness.checks["room_json"].value == "READY"
    assert readiness.checks["official_stages"].value == "READY"
    assert readiness.checks["presentation_pdf"].value == "READY"
    assert readiness.checks["demo_video_url"].value == "READY"
    assert readiness.overall_ready_to_submit is False
