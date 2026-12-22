"""Unit tests for Phase 15 final release QA, public-repo staging, PDF & HTML deck safety."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from forgezero.sandbox_policy import SandboxPolicy
from forgezero.submission.packager import stage_submission_bundle, verify_submission_bundle
from scripts.submission import finalize_release as mod


def _stage_valid_bundle(root: Path, *, complete: bool = False) -> Path:
    rdir = root / ".forgezero" / "reports"
    rdir.mkdir(parents=True, exist_ok=True)
    usage = rdir / "phase9_usage.json"
    usage.write_text(
        json.dumps(
            {
                "run_id": "test-run",
                "total_requests": 2,
                "total_input_tokens": 100,
                "total_output_tokens": 50,
                "total_tokens": 150,
                "usage_complete": True,
                "total_elapsed_seconds": 1.5,
            }
        ),
        encoding="utf-8",
    )
    (root / "LICENSE").write_text(
        "MIT License\n\nCopyright (c) 2026 "
        + ("ForgeZero Team" if complete else "[COPYRIGHT HOLDER]")
        + "\n",
        encoding="utf-8",
    )
    room_path = None
    stages_dir = None
    if complete:
        room_path = root / "desktop_room.json"
        room_path.write_text(
            json.dumps(
                {
                    "messages": [
                        {"sender_id": "a", "content": "plan"},
                        {"sender_id": "b", "content": "build"},
                        {"sender_id": "c", "content": "verify"},
                    ]
                }
            ),
            encoding="utf-8",
        )
        stages_dir = root / "official_stages"
        (stages_dir / "stage-1").mkdir(parents=True)
        (stages_dir / "stage-1" / "app.py").write_text("ok = True\n", encoding="utf-8")

    bundle = root / ".forgezero" / "submission_package"
    stage_submission_bundle(
        workspace_root=root,
        bundle_dir=bundle,
        usage_report_paths=[usage],
        room_json_path=room_path,
        confirm_desktop_export=complete,
        official_stages_dir=stages_dir,
    )
    return bundle


def test_clean_zero_history_staging_and_pending_manual_inputs(tmp_path: Path) -> None:
    bundle = _stage_valid_bundle(tmp_path, complete=False)
    out = tmp_path / ".forgezero" / "public_repo_ready"
    res = mod.finalize_release(
        workspace_root=tmp_path,
        source_bundle=bundle,
        output_dir=out,
        allowed_public_handles=("@sak" + "thixenium",),
    )
    assert res["final_status"] == "PENDING_MANUAL_INPUTS"
    assert res["license_status"] == "MANUAL_REQUIRED"
    assert res["fresh_clone_audit"]["passed"] is True
    assert res["fresh_clone_audit"]["temp_cleaned"] is True
    assert (out / "README.md").is_file()
    assert (out / "PUBLIC_CHECKSUMS.sha256").is_file()
    assert not (out / "ROOM_EXPORT_REQUIRED.txt").exists()
    assert not (out / ".git").exists()
    deck_html = (bundle / "presentation" / "ForgeZero_Deck.html").read_text(encoding="utf-8")
    assert "http://" not in deck_html and "https://" not in deck_html
    assert "<img " not in deck_html
    assert verify_submission_bundle(bundle, allowed_public_handles=("@sak" + "thixenium",)) == (
        True,
        [],
    )


def test_license_parenthetical_placeholder_and_harness_usage_json(tmp_path: Path) -> None:
    bundle = _stage_valid_bundle(tmp_path, complete=False)
    (bundle / "LICENSE").write_text(
        "MIT License\n\nCopyright (c) 2026 ForgeZero Contributors "
        "(verify copyright holder name before publishing)\n",
        encoding="utf-8",
    )
    # Re-checksum bundle after updating LICENSE
    from scripts.submission.finalize_release import _write_public_checksums

    _write_public_checksums(bundle, tmp_path, checksum_filename="CHECKSUMS.sha256")
    hu = tmp_path / "harness_usage.json"
    hu.write_text('{"stages": 1, "tokens": 120}\n', encoding="utf-8")
    res = mod.finalize_release(
        workspace_root=tmp_path,
        source_bundle=bundle,
        output_dir=tmp_path / ".forgezero" / "public_repo_ready",
        harness_usage_json=hu,
    )
    assert res["license_status"] == "MANUAL_REQUIRED"
    assert res["harness_usage_status"] == "VALID"

    bad_hu = tmp_path / "bad_usage.json"
    bad_hu.write_text("{not-json", encoding="utf-8")
    res_bad = mod.finalize_release(
        workspace_root=tmp_path,
        source_bundle=bundle,
        output_dir=tmp_path / ".forgezero" / "public_repo_ready_2",
        harness_usage_json=bad_hu,
    )
    assert res_bad["harness_usage_status"] == "INVALID"
    assert "harness_usage_json_malformed" in res_bad["hard_blockers"]


def test_ready_to_publish_flips_only_when_all_hard_inputs_present(tmp_path: Path) -> None:
    bundle = _stage_valid_bundle(tmp_path, complete=True)
    pdf = tmp_path / "deck.pdf"
    pdf.write_bytes(b"%PDF-1.4\n1 0 obj<<>>endobj\n%%EOF\n")
    out = tmp_path / ".forgezero" / "public_repo_ready"
    res = mod.finalize_release(
        workspace_root=tmp_path,
        source_bundle=bundle,
        output_dir=out,
        pdf_path=pdf,
        public_repo_url="https://github.com/example/forgezero",
        youtube_url="https://youtu.be/dQw4w9WgXcQ",
    )
    assert res["final_status"] == "READY_TO_PUBLISH"
    assert res["hard_blockers"] == []
    assert res["manual_actions"] == []
    assert res["pdf_check"]["valid"] is True


def test_include_factory_source_blocks_secret_canary_fail_closed(tmp_path: Path) -> None:
    bundle = _stage_valid_bundle(tmp_path, complete=False)
    (tmp_path / "src").mkdir()
    canary = "gsk_" + "A" * 52
    (tmp_path / "src" / "leak.py").write_text(f'KEY = "{canary}"\n', encoding="utf-8")
    out = tmp_path / ".forgezero" / "public_repo_ready"
    with pytest.raises(mod.SecurityGateError):
        mod.finalize_release(
            workspace_root=tmp_path,
            source_bundle=bundle,
            output_dir=out,
            include_factory_source=True,
        )
    assert not out.exists()


def test_link_checker_pdf_validator_and_url_validator(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text(
        "[ok](ok.md) [broken](missing.md) ![img](assets/cover.png) "
        "[abs](file:///C:/foo) [win](C:\\Users\\demo)\n",
        encoding="utf-8",
    )
    (tmp_path / "ok.md").write_text("ok\n", encoding="utf-8")
    issues = mod.check_markdown_links(tmp_path, ["README.md"])
    assert any("broken_link" in i and "missing.md" in i for i in issues)
    assert any("broken_link" in i and "assets/cover.png" in i for i in issues)
    assert any("absolute_local_link" in i for i in issues)

    bad_pdf = tmp_path / "fake.pdf"
    bad_pdf.write_text("not a pdf", encoding="utf-8")
    chk = mod.validate_pdf_artifact(bad_pdf, workspace_root=tmp_path)
    assert chk["valid"] is False and "invalid_pdf_header" in chk["issues"]

    big_pdf = tmp_path / "big.pdf"
    big_pdf.write_bytes(b"%PDF-1.4\n" + b"0" * 500 + b"\n%%EOF\n")
    assert (
        mod.validate_pdf_artifact(big_pdf, workspace_root=tmp_path, max_bytes=100)["valid"] is False
    )

    assert mod.validate_public_url("https://github.com/org/repo", "github")[0] is True
    assert mod.validate_public_url("http://evil.com/org/repo", "github")[0] is False
    assert mod.validate_public_url("https://youtu.be/abc123", "youtube")[0] is True
    assert mod.validate_public_url("https://example.com/v", "youtube")[0] is False


def test_static_no_push_upload_and_sandbox_default_false() -> None:
    assert SandboxPolicy().allow_execution is False
    src_text = Path("scripts/submission/finalize_release.py").read_text(encoding="utf-8").lower()
    for forbidden in ("git push", "git remote add", "gh repo create", "gh release"):
        assert forbidden not in src_text
