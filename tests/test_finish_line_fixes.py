"""Focused regression tests for Finish-Line root-cause and official-harness fixes."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from forgezero.agents.mandates import get_role_mandate
from forgezero.agents.roles import AgentRole
from forgezero.planning.planner import build_task_spec_excerpt
from forgezero.submission.validator import (
    aggregate_usage_export,
    audit_mandate_text,
    load_official_vocabulary_terms,
    render_generic_mandate_file,
)
from forgezero.verification.models import CheckResultSummary
from forgezero.verification.test_generator import run_oracle_sanity_check
from forgezero.verification.verifier import _extract_defects


def test_build_task_spec_excerpt_preserves_short_and_scores_large() -> None:
    short = "# Spec\nDo something simple."
    assert build_task_spec_excerpt(short, max_chars=200) == short

    large = (
        "# Overview\nCore HTTP service contract.\n\n"
        + "# Unrelated Alpha\n"
        + ("alpha filler text\n" * 60)
        + "\n# Target Beta\nHandles widget_sync endpoint with status 201.\n"
        + ("beta details\n" * 10)
        + "\n# Unrelated Gamma\n"
        + ("gamma filler text\n" * 60)
    )
    excerpt = build_task_spec_excerpt(large, query_text="widget_sync endpoint", max_chars=600)
    assert len(excerpt) <= 600
    assert "# Overview" in excerpt
    assert "widget_sync" in excerpt


def test_oracle_sanity_check_warns_on_brittle_match_and_unknown_import() -> None:
    code = (
        "import pytest\n"
        "import wrong_module\n"
        "def test_err():\n"
        "    with pytest.raises(ValueError, match='exact wording'):\n"
        "        wrong_module.run()\n"
    )
    warnings = run_oracle_sanity_check(code, public_interface="Implement target_mod.py")
    assert any("match=" in w for w in warnings)
    assert any("wrong_module" in w for w in warnings)

    clean = "import target_mod\ndef test_ok():\n    assert target_mod.run() == 1\n"
    assert run_oracle_sanity_check(clean, public_interface="Implement target_mod.py") == []


def test_extract_defects_deduplicates_evidence_excerpt() -> None:
    check = CheckResultSummary(
        operation="pytest",
        ok=False,
        status="failed",
        exit_code=1,
        timed_out=False,
        truncated=False,
        cleanup_ok=True,
        stdout_excerpt=(
            "FAILED test_a.py::test_one - AssertionError: 1 != 2\n"
            "E   AssertionError: assert 1 == 2\n"
            "FAILED test_a.py::test_two - AssertionError: 3 != 4\n"
            + ("traceback context line\n" * 40)
        ),
        stderr_excerpt="",
    )
    defects = _extract_defects([check], extra_secrets=())
    assert len(defects) >= 2
    assert len(defects[0].evidence_excerpt) <= 1000
    assert defects[1].evidence_excerpt == "See D-001 (pytest) excerpt."


def test_aggregate_usage_export_reports_measured_lower_bound(tmp_path: Path) -> None:
    partial = tmp_path / "usage_partial.json"
    partial.write_text(
        json.dumps(
            {
                "run_id": "r1",
                "total_requests": 4,
                "total_input_tokens": 1000,
                "total_output_tokens": 500,
                "total_tokens": 1500,
                "usage_complete": False,
                "total_elapsed_seconds": 12.5,
                "by_agent": {},
            }
        ),
        encoding="utf-8",
    )
    export = aggregate_usage_export([partial], run_type="official_challenge")
    assert export.usage_complete is False
    assert export.total_tokens is None
    assert export.measured_tokens_lower_bound == 1500
    assert export.actual_billed_usd is None


def test_official_vocabulary_loaded_and_checked_on_mandates() -> None:
    root = Path.cwd().resolve()
    vocab = load_official_vocabulary_terms(root)
    if vocab:
        assert len(vocab) >= 50
        for role in AgentRole:
            text = render_generic_mandate_file(role, get_role_mandate(role))
            res = audit_mandate_text(
                role.value,
                f"mandates/{role.value.lower()}.md",
                text,
                forbidden_terms=vocab,
            )
            assert res.passed, f"Mandate {role.value} leaked: {res.leaked_terms_found}"
        dirty = (
            render_generic_mandate_file(AgentRole.ATLAS, get_role_mandate(AgentRole.ATLAS))
            + f"\nAvoid {vocab[0]}\n"
        )
        dirty_res = audit_mandate_text("ATLAS", "mandates/atlas.md", dirty, forbidden_terms=vocab)
        assert not dirty_res.passed


def test_reserved_room_names_block_live_21_plus() -> None:
    scripts_dir = str(Path.cwd().resolve() / "scripts" / "submission")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import run_official_challenge as roc

    assert "forgezero rehearsal live 21" in roc.RESERVED_ROOM_NAMES
    assert "forgezero rehearsal live 99" in roc.RESERVED_ROOM_NAMES
    assert "forgezero official exposure 2026 r6" in roc.RESERVED_ROOM_NAMES
    assert "forgezero official exposure 2026 clean" not in roc.RESERVED_ROOM_NAMES


def test_orchestrator_repair_reads_entries_key() -> None:
    orch_src = (
        Path.cwd().resolve() / "src" / "forgezero" / "rehearsal" / "orchestrator.py"
    ).read_text(encoding="utf-8")
    assert 'ws_rep.list_files().get("files")' not in orch_src
    assert 'ws_rep.list_files().get("entries")' in orch_src
