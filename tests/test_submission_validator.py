"""Unit tests for Phase 11 fair-play, room export, usage, secret/PII, and stage validators."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from forgezero.agents.mandates import get_role_mandate
from forgezero.agents.roles import AgentRole
from forgezero.inference.budget import GROQ_GPT_OSS_20B_ESTIMATE_PRICING
from forgezero.submission.models import RequirementStatus, SubmissionCopySpec
from forgezero.submission.validator import (
    aggregate_usage_export,
    audit_mandate_text,
    render_generic_mandate_file,
    scan_directory_for_secrets_and_pii,
    validate_room_json,
    validate_stage_dirs,
    verify_fresh_clone_bundle,
)


def test_rendered_mandates_pass_fair_play_audit_for_all_roles() -> None:
    for role in AgentRole:
        mandate = get_role_mandate(role)
        rendered = render_generic_mandate_file(
            role,
            mandate,
            harness_label="ForgeZero Python Orchestrator (band-sdk + pydantic-ai)",
            model_label="groq/openai/gpt-oss-20b",
        )
        lines = rendered.splitlines()
        assert lines[0] == "Harness: ForgeZero Python Orchestrator (band-sdk + pydantic-ai)"
        assert lines[1] == "Model: groq/openai/gpt-oss-20b"

        result = audit_mandate_text(role.value, f"{role.value.lower()}.md", rendered)
        assert result.has_harness_header is True
        assert result.has_model_header is True
        assert result.leaked_terms_found == []
        assert result.passed is True
        assert len(result.sha256) == 64


def test_audit_mandate_text_rejects_missing_headers_and_leaks() -> None:
    missing = audit_mandate_text("ATLAS", "atlas.md", "You are ATLAS.")
    assert missing.passed is False
    assert missing.has_harness_header is False
    assert missing.has_model_header is False

    bad_provider = (
        "Harness: Custom\nModel: ollama/llama3\nCall /api/v1/orders after HTTP 401.\n"
        "See C:\\Users\\demo\\secret.txt and my_secret_token_term.\n"
    )
    leaked = audit_mandate_text(
        "FORGE",
        "forge.md",
        bad_provider,
        forbidden_terms=("my_secret_token_term",),
    )
    assert leaked.passed is False
    assert "ollama" in leaked.leaked_terms_found
    assert "/api/v1/" in leaked.leaked_terms_found
    assert "HTTP 401" in leaked.leaked_terms_found
    assert "my_secret_token_term" in leaked.leaked_terms_found


def test_validate_room_json_missing_sdk_reject_and_desktop_accept(tmp_path: Path) -> None:
    missing = validate_room_json(None)
    assert missing.present is False
    assert missing.is_verified_desktop_export is False
    assert missing.status == RequirementStatus.MISSING

    sdk_file = tmp_path / "sdk_transcript.json"
    sdk_file.write_text(
        json.dumps(
            {
                "source": "band-sdk-transcript",
                "band_desktop_export": False,
                "entries": [{"sender_id": "a"}, {"sender_id": "b"}, {"sender_id": "c"}],
            }
        ),
        encoding="utf-8",
    )
    sdk_check = validate_room_json(sdk_file, confirm_desktop_export=True)
    assert sdk_check.present is True
    assert sdk_check.is_verified_desktop_export is False
    assert sdk_check.status == RequirementStatus.INVALID

    desktop_file = tmp_path / "room.json"
    desktop_file.write_text(
        json.dumps(
            {
                "room": "Official Run",
                "messages": [
                    {"sender_id": "atlas", "content": "plan"},
                    {"sender_id": "forge", "content": "build"},
                    {"sender_id": "sentinel", "content": "verify"},
                ],
            }
        ),
        encoding="utf-8",
    )
    unconfirmed = validate_room_json(desktop_file, confirm_desktop_export=False)
    assert unconfirmed.present is True
    assert unconfirmed.is_verified_desktop_export is False
    assert unconfirmed.status == RequirementStatus.UNVERIFIED
    assert unconfirmed.message_count == 3
    assert unconfirmed.distinct_senders == 3

    confirmed = validate_room_json(desktop_file, confirm_desktop_export=True)
    assert confirmed.present is True
    assert confirmed.is_verified_desktop_export is True
    assert confirmed.status == RequirementStatus.READY


def test_aggregate_usage_export_sums_and_preserves_incomplete_null(tmp_path: Path) -> None:
    r1 = tmp_path / "u1.json"
    r1.write_text(
        json.dumps(
            {
                "run_id": "run-1",
                "total_requests": 4,
                "total_input_tokens": 1000,
                "total_output_tokens": 500,
                "total_tokens": 1500,
                "usage_complete": True,
                "total_elapsed_seconds": 3.25,
                "by_agent": {"ATLAS": {"requests_attempted": 4, "total_tokens": 1500}},
            }
        ),
        encoding="utf-8",
    )
    r2 = tmp_path / "u2.json"
    r2.write_text(
        json.dumps(
            {
                "run_id": "run-2",
                "total_requests": 2,
                "total_input_tokens": None,
                "total_output_tokens": None,
                "total_tokens": None,
                "usage_complete": False,
                "total_elapsed_seconds": 1.75,
                "by_agent": {},
            }
        ),
        encoding="utf-8",
    )

    complete_only = aggregate_usage_export([r1], run_type="rehearsal")
    assert complete_only.total_requests == 4
    assert complete_only.total_tokens == 1500
    assert complete_only.usage_complete is True
    assert complete_only.total_elapsed_seconds == pytest.approx(3.25)
    assert complete_only.estimated_cost_usd is None

    mixed = aggregate_usage_export([r1, r2], run_type="rehearsal")
    assert mixed.total_requests == 6
    assert mixed.total_tokens is None
    assert mixed.usage_complete is False
    assert mixed.total_elapsed_seconds == pytest.approx(5.0)
    assert mixed.estimated_cost_usd is None


def test_scan_directory_catches_secrets_paths_and_forbidden_files_without_echo(
    tmp_path: Path,
) -> None:
    canary_groq = "gsk_" + "syntheticCanary99887766"
    canary_bearer = "Bearer " + "SyntheticBearerToken1234567890"
    (tmp_path / ".env").write_text("FOO=bar\n", encoding="utf-8")
    (tmp_path / "creds.secret.json").write_text("{}\n", encoding="utf-8")
    bad_md = tmp_path / "notes.md"
    bad_md.write_text(
        f"key={canary_groq}\n"
        f"auth: {canary_bearer}\n"
        "path: C:\\Users\\example\\file.txt\n"
        "root: C:\\Sabareesh\\Project\\ForgeZero\n"
        "link: file:///C:/something\n",
        encoding="utf-8",
    )

    findings = scan_directory_for_secrets_and_pii(tmp_path)
    categories = {f.category for f in findings}
    assert "forbidden_file" in categories
    assert "secret_pattern" in categories
    assert "local_path" in categories

    serialized = json.dumps([f.model_dump() for f in findings])
    assert canary_groq not in serialized
    assert "SyntheticBearerToken1234567890" not in serialized


def test_validate_stage_dirs_detects_missing_and_gaps(tmp_path: Path) -> None:
    empty_res = validate_stage_dirs(tmp_path)
    assert len(empty_res) == 1
    assert empty_res[0].stage_name == "stage-1"
    assert empty_res[0].status == RequirementStatus.MISSING

    (tmp_path / "stage-1").mkdir()
    (tmp_path / "stage-1" / "app.py").write_text("print('ok')\n", encoding="utf-8")
    (tmp_path / "stage-3").mkdir()
    (tmp_path / "stage-3" / "app.py").write_text("print('gap')\n", encoding="utf-8")

    gapped = {s.stage_name: s for s in validate_stage_dirs(tmp_path)}
    assert gapped["stage-1"].status == RequirementStatus.READY
    assert gapped["stage-2"].status == RequirementStatus.MISSING
    assert gapped["stage-3"].status == RequirementStatus.INVALID


def test_submission_copy_spec_enforces_length_bounds() -> None:
    valid = SubmissionCopySpec(title="ForgeZero", summary="Autonomous software factory on BAND.")
    assert valid.title == "ForgeZero"

    with pytest.raises(ValidationError):
        SubmissionCopySpec(title="X" * 81, summary="Valid summary text.")

    with pytest.raises(ValidationError):
        SubmissionCopySpec(title="Valid", summary="Y" * 281)


def test_mandate_blocks_exposure_stage_and_room_blocks_forbidden_ids(tmp_path: Path) -> None:
    leaked = audit_mandate_text(
        "ATLAS",
        "atlas.md",
        "Harness: Custom\nModel: groq/openai/gpt-oss-20b\nComplete exposure stage-1.\n",
    )
    assert leaked.passed is False
    assert "exposure" in leaked.leaked_terms_found
    assert "stage-1" in leaked.leaked_terms_found

    bad_room = tmp_path / "room.json"
    probe_id = "71ae2063-0d3f-47a7-b606-61829a3845cf"
    bad_room.write_text(
        json.dumps({"messages": [{"sender_id": probe_id, "content": "hi"}]}),
        encoding="utf-8",
    )
    chk = validate_room_json(
        bad_room,
        confirm_desktop_export=True,
        forbidden_agent_ids=(probe_id,),
    )
    assert chk.status == RequirementStatus.INVALID
    assert chk.contains_forbidden_agent_ids == [probe_id]


def test_usage_pricing_opt_in_public_handle_and_fresh_clone(tmp_path: Path) -> None:
    r1 = tmp_path / "u1.json"
    r1.write_text(
        json.dumps(
            {
                "run_id": "run-price-1",
                "total_requests": 2,
                "total_input_tokens": 1000,
                "total_output_tokens": 500,
                "total_tokens": 1500,
                "usage_complete": True,
                "total_elapsed_seconds": 2.0,
            }
        ),
        encoding="utf-8",
    )
    priced = aggregate_usage_export(
        [r1],
        run_type="official_challenge",
        pricing_config=GROQ_GPT_OSS_20B_ESTIMATE_PRICING,
    )
    assert priced.actual_billed_usd is None
    assert priced.estimated_list_price_usd is not None and priced.estimated_list_price_usd > 0
    assert "estimate_not_billed_invoice" in priced.pricing_note

    bundle = tmp_path / "bundle"
    (bundle / "mandates").mkdir(parents=True)
    (bundle / "README.md").write_text("Owner: @sak" + "thixenium\n", encoding="utf-8")
    (bundle / "FACTORY.md").write_text("Factory\n", encoding="utf-8")
    (bundle / "usage.json").write_text("{}\n", encoding="utf-8")
    (bundle / "mandates" / "atlas.md").write_text("ok\n", encoding="utf-8")

    # Public handle allowed when explicitly allowlisted
    fresh_ok = verify_fresh_clone_bundle(
        bundle,
        workspace_root=tmp_path,
        allowed_public_handles=("@sak" + "thixenium",),
    )
    assert fresh_ok.passed is True
    assert fresh_ok.security_findings_count == 0
    assert fresh_ok.harness_check_status == "SKIPPED_NO_HARNESS"

    # Raw local username and forbidden credential file rejected
    (bundle / "note.txt").write_text("user: " + "sak" + "th\n", encoding="utf-8")
    (bundle / "id_rsa").write_text("dummy\n", encoding="utf-8")
    findings = scan_directory_for_secrets_and_pii(
        bundle,
        allowed_public_handles=("@sak" + "thixenium",),
    )
    cats = {f.category for f in findings}
    assert "username" in cats
    assert "forbidden_file" in cats
