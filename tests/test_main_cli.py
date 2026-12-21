"""Unit tests for the root production entrypoint main.py."""

from __future__ import annotations

import main as forgezero_main
from forgezero.sandbox_policy import SandboxPolicy


def test_main_default_dashboard_exits_zero_and_preserves_sandbox_default(capsys) -> None:
    rc = forgezero_main.main([])
    captured = capsys.readouterr()
    assert rc == 0
    assert "ForgeZero" in captured.out
    assert "openai/gpt-oss-20b" in captured.out
    assert "allow_execution=False" in captured.out
    assert SandboxPolicy().allow_execution is False


def test_main_submission_verify_and_official_dry_run() -> None:
    assert forgezero_main.main(["submission", "--verify-bundle"]) == 0
    assert forgezero_main.main(["official", "--dry-run"]) == 0


def test_main_unknown_command_returns_nonzero() -> None:
    assert forgezero_main.main(["does-not-exist"]) == 2


def test_live_rehearsal_requires_band_key_replacement() -> None:
    assert forgezero_main.main(["rehearse", "--confirm-live-rehearsal"]) == 2


def test_dashboard_handles_bom_and_unreadable_report_data(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(forgezero_main, "REPO_ROOT", tmp_path)
    reports = tmp_path / ".forgezero" / "reports"
    reports.mkdir(parents=True)
    (reports / "phase1_live_verify.json").write_bytes(b"\xff\xff")
    (reports / "current_groq_probe.json").write_text('{"status":"BLOCKED"}', encoding="utf-8-sig")
    assert forgezero_main.main([]) == 0
    output = capsys.readouterr().out
    assert "historical evidence" in output
    assert any(
        "Phase 1 (Sandbox)" in line and "NOT_RECORDED" in line for line in output.splitlines()
    )
    assert any("Latest Groq probe" in line and "BLOCKED" in line for line in output.splitlines())
