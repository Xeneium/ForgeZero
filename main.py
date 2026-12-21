"""ForgeZero — Autonomous Self-Healing Software Factory.

Production entrypoint designed to run cleanly inside `.venv`:

    python main.py                    # Readiness dashboard + safe status check (default)
    python main.py doctor             # Run environment & Docker readiness diagnostics
    python main.py rehearse [...]     # Forward to scripts/rehearsal/run_rehearsal.py
    python main.py package [...]      # Forward to scripts/ops/package_release.py
    python main.py submission [...]   # Forward to scripts/submission/prepare_submission.py
    python main.py official [...]     # Forward to gated run_official_challenge.py
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from forgezero import __version__
from forgezero.sandbox_policy import SandboxPolicy

REPO_ROOT = Path(__file__).resolve().parent


def _safe_load_json(path: Path) -> dict[str, object]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _run_script(script_relpath: str, extra_args: list[str]) -> int:
    script_path = REPO_ROOT / script_relpath
    if not script_path.is_file():
        print(f"ERROR: Script not found: {script_relpath}", file=sys.stderr)
        return 1
    proc = subprocess.run(
        [sys.executable, str(script_path), *extra_args],
        cwd=REPO_ROOT,
        shell=False,
    )
    return proc.returncode


def _print_dashboard() -> int:
    """Display read-only production readiness dashboard (zero network/secret reads)."""
    reports_dir = REPO_ROOT / ".forgezero" / "reports"
    policy = SandboxPolicy()

    print("=" * 72)
    print(f"  ForgeZero v{__version__} | Autonomous Self-Healing Software Factory")
    print("  Specify. Build. Verify. Ship.")
    print("=" * 72)
    print(f"  Python      : {sys.version.split()[0]} ({sys.executable})")
    print("  Inference   : groq / openai/gpt-oss-20b (locked)")
    print("  Transport   : BAND SDK (three roles by default, six via --extended-team)")
    print(f"  Sandbox     : allow_execution={policy.allow_execution} (fail-closed default)")
    print("-" * 72)
    print("  Recorded checks (historical evidence):")

    entries: list[tuple[str, str, tuple[str, ...]]] = [
        ("Phase 1 (Sandbox)", "phase1_live_verify.json", ("status",)),
        ("Phase 2 (Groq LLM)", "phase2_live_verify.json", ("status",)),
        ("Latest Groq probe", "current_groq_probe.json", ("status",)),
        ("Phase 3 (BAND SDK)", "phase3_live_verify.json", ("status",)),
        ("Phase 4 (3-Agent Team)", "phase4_live_verify.json", ("status",)),
        ("Phase 5 (Coding Tools)", "phase5_live_verify.json", ("status",)),
        ("Phase 6 (Planning)", "phase6_live_verify.json", ("live_groq_plan",)),
        ("Phase 7 (Verification)", "phase7_live_verify.json", ("status",)),
        ("Phase 8 (Self-Healing)", "phase8_live_verify.json", ("status",)),
        ("Phase 9 (E2E Rehearsal)", "phase9_rehearsal_report.json", ("final_state", "run_id")),
        ("Phase 10 (Doctor)", "phase10_doctor.json", ("status",)),
        ("Phase 11 (Submission)", "phase11_readiness.json", ("overall_ready_to_submit",)),
    ]

    for label, filename, keys in entries:
        data = _safe_load_json(reports_dir / filename)
        if not data:
            status_text = "NOT_RECORDED"
        elif filename == "phase6_live_verify.json":
            sub = data.get("live_groq_plan")
            status_text = str(sub.get("status", "UNKNOWN")) if isinstance(sub, dict) else "UNKNOWN"
        elif filename == "phase9_rehearsal_report.json":
            run_id = data.get("run_id", "?")
            state = data.get("final_state", "UNKNOWN")
            status_text = f"{state} ({run_id})"
        elif filename == "phase11_readiness.json":
            ready = data.get("overall_ready_to_submit", False)
            status_text = "READY_TO_SUBMIT" if ready else "STAGED_AWAITING_OFFICIAL_RUN"
        else:
            status_text = str(data.get(keys[0], "UNKNOWN"))
        print(f"    {label:<24} : {status_text}")

    print("-" * 72)
    print("  Commands:")
    print("    python main.py doctor [--check-docker]")
    print("    python main.py rehearse --dry-run")
    print("    python main.py rehearse --dry-run --extended-team")
    print("    python main.py package --dry-run")
    print("    python main.py submission --verify-bundle")
    print("    python main.py official --dry-run")
    print("=" * 72)

    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for ForgeZero."""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in {"status", "--status"}:
        return _print_dashboard()

    command, rest = args[0].lower(), args[1:]
    dispatch: dict[str, str] = {
        "doctor": "scripts/ops/doctor.py",
        "rehearse": "scripts/rehearsal/run_rehearsal.py",
        "package": "scripts/ops/package_release.py",
        "submission": "scripts/submission/prepare_submission.py",
        "official": "scripts/submission/run_official_challenge.py",
    }
    if command in dispatch:
        return _run_script(dispatch[command], rest)

    if command in {"-h", "--help", "help"}:
        return _print_dashboard()

    print(
        f"Unknown command: {command!r}. Run 'python main.py --help' for usage.",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
