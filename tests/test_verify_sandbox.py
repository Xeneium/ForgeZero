"""Mocked unit tests for scripts/sandbox/verify_sandbox.py."""

import json
import subprocess
from pathlib import Path

from scripts.sandbox.verify_sandbox import main, run_verification


def test_verify_sandbox_dry_run_when_docker_blocked(tmp_path: Path) -> None:
    """Dry-run reports BLOCKED cleanly when Docker daemon is inaccessible."""

    def fake_runner(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=b"permission denied")

    report = run_verification(project_root=tmp_path, confirm_live_docker=False, runner=fake_runner)
    assert report["default_allow_execution"] is False
    assert report["status"] == "BLOCKED"
    assert report["checks"]["docker_daemon"]["status"] == "BLOCKED"  # type: ignore[index]


def test_verify_sandbox_live_mocked_report_write(tmp_path: Path, monkeypatch: object) -> None:
    """Mocked live run exercises report writing without touching real Docker."""
    # Ensure default CLI dry-run writes report inside workspace
    report_rel = ".forgezero/reports/test_phase1.json"
    monkeypatch.chdir(tmp_path)  # type: ignore[attr-defined]
    monkeypatch.setattr("sys.argv", ["verify_sandbox.py", "--write-report", report_rel])  # type: ignore[attr-defined]
    monkeypatch.setattr(
        "scripts.sandbox.verify_sandbox.subprocess.run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=b"no daemon"),
    )
    rc = main()
    assert rc == 1
    saved = json.loads((tmp_path / report_rel).read_text(encoding="utf-8"))
    assert saved["default_allow_execution"] is False
    assert saved["status"] == "BLOCKED"
