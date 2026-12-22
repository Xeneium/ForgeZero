"""Read-only Phase 10 pre-flight gate reusing verified Phase A helpers."""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from forgezero.inference.config import ALLOWED_API_ORIGIN, ALLOWED_MODEL, ALLOWED_PROVIDER
from forgezero.paths import resolve_workspace_path
from forgezero.sandbox_policy import SandboxPolicy

try:
    from scripts.ops import preflight_phase_a as pa
except ModuleNotFoundError:  # Direct CLI invocation
    import preflight_phase_a as pa  # type: ignore[import-not-found,no-redef]


def evaluate_phase10_verdicts(
    sections: dict[str, Any],
    *,
    live_flags: dict[str, bool],
) -> dict[str, Any]:
    """Compute strict GO/NO_GO readiness for Phase 11 and Phase 13 live rehearsal."""
    local_ok = sections["local_environment"].get("status") == "PASS"
    env_ok = sections["env_hygiene"].get("status") in {"PASS", "WARN"}
    allow_exec_false = sections["local_environment"].get("allow_execution_default_false") is True

    docker_sec = sections["docker"]
    docker_ok = bool(live_flags["docker"] and docker_sec.get("status") == "PASS")

    band_sec = sections["band"]
    identities = band_sec.get("identities") if isinstance(band_sec.get("identities"), dict) else {}
    total_remote = band_sec.get("total_remote_agents")
    if total_remote is None:
        total_remote = identities.get("total_remote_agents")
    three_only = total_remote == 3
    keep_auth = band_sec.get("three_keep_authenticated")
    if keep_auth is None and isinstance(identities.get("agents"), list):
        keep_agents = [
            a for a in identities["agents"] if a.get("classification") == "PRODUCTION_KEEP"
        ]
        keep_auth = len(keep_agents) == 3 and all(
            a.get("authenticated") is True for a in keep_agents
        )
    rooms_clean = band_sec.get("rooms_uncontaminated")
    if rooms_clean is None:
        rooms_sec = band_sec.get("rooms")
        if isinstance(rooms_sec, dict):
            rooms_clean = not bool(rooms_sec.get("contaminated_rooms"))
        else:
            rooms_clean = True
    band_ok = bool(
        live_flags["band"]
        and band_sec.get("status") == "PASS"
        and keep_auth is True
        and rooms_clean is True
        and three_only
    )

    groq_sec = sections["groq"]
    groq_ok = bool(live_flags["groq"] and groq_sec.get("status") == "PASS")
    headers = groq_sec.get("rate_limit_headers") or {}
    rem_req_raw = headers.get("x-ratelimit-remaining-requests")
    try:
        rem_req = int(rem_req_raw) if rem_req_raw is not None else None
    except ValueError:
        rem_req = None
    groq_quota_ok = rem_req is None or rem_req >= 15

    blockers: list[str] = []
    if not local_ok:
        blockers.append("local_environment_not_pass")
    if not allow_exec_false:
        blockers.append("sandbox_allow_execution_default_not_false")
    if not docker_ok:
        blockers.append(
            "docker_not_live_verified"
            if not live_flags["docker"]
            else "docker_daemon_or_image_blocked"
        )
    if not band_ok:
        if not live_flags["band"]:
            blockers.append("identities_not_live_verified")
        elif not three_only:
            blockers.append(f"expected_3_remote_agents_got_{total_remote}")
        else:
            blockers.append("identities_or_rooms_not_clean")
    if not groq_ok:
        blockers.append("groq_not_live_verified" if not live_flags["groq"] else "groq_probe_failed")
    elif not groq_quota_ok:
        blockers.append(f"groq_rpd_low_remaining_{rem_req}")

    phase11_ready = local_ok and env_ok and allow_exec_false
    phase13_ready = phase11_ready and docker_ok and band_ok and groq_ok and groq_quota_ok

    manual_checklist = [
        "Confirm previously exposed BAND_USER_API_KEY was revoked and replaced in .env.",
        "Open BAND Desktop to verify exactly 3 forgezero_* seats appear and test room.json export.",
        "Confirm Groq Free Plan vs Developer tier headroom before multi-stage runs.",
        "Keep Docker Desktop running before starting Phase 13 live rehearsal.",
        "Place official Exposure specs and harness/ inside workspace before Phase 14.",
    ]
    return {
        "phase11_readiness": "GO" if phase11_ready else "NO_GO",
        "phase13_live_rehearsal_readiness": "GO" if phase13_ready else "NO_GO",
        "only_three_remote_agents_verified": bool(live_flags["band"] and three_only),
        "groq_remaining_requests": rem_req,
        "blockers": blockers,
        "manual_checklist": manual_checklist,
    }


def run_phase10_preflight(
    *,
    workspace_root: Path,
    dotenv_rel: str = ".env",
    prefer_dotenv: bool = False,
    check_docker: bool = False,
    check_band: bool = False,
    check_groq: bool = False,
) -> dict[str, Any]:
    """Run read-only Phase 10 pre-flight reusing verified Phase A check functions."""
    base = pa.run_preflight(
        workspace_root=workspace_root,
        dotenv_rel=dotenv_rel,
        prefer_dotenv=prefer_dotenv,
        check_docker=check_docker,
        check_band=check_band,
        check_groq=check_groq,
    )
    sections = base["sections"]
    verdicts = evaluate_phase10_verdicts(
        sections,
        live_flags={"docker": check_docker, "band": check_band, "groq": check_groq},
    )
    return {
        "phase": "PHASE_10",
        "tool": "preflight_phase10",
        "generated_at": datetime.now(UTC).isoformat(),
        "read_only": True,
        "inference_lock": {
            "provider": ALLOWED_PROVIDER,
            "model": ALLOWED_MODEL,
            "api_base_url": ALLOWED_API_ORIGIN,
        },
        "allow_execution_default_false": SandboxPolicy().allow_execution is False,
        "sections": sections,
        "verdicts": verdicts,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ForgeZero Phase 10 read-only pre-flight gate.")
    parser.add_argument("--dotenv", default=".env")
    parser.add_argument("--prefer-dotenv", action="store_true")
    parser.add_argument("--check-docker", action="store_true")
    parser.add_argument("--check-band", action="store_true")
    parser.add_argument("--check-groq", action="store_true")
    parser.add_argument("--check-all-live", action="store_true")
    parser.add_argument("--write-report", default=None)
    args = parser.parse_args(argv)

    check_docker = args.check_docker or args.check_all_live
    check_band = args.check_band or args.check_all_live
    check_groq = args.check_groq or args.check_all_live
    root = Path.cwd().resolve()

    report = run_phase10_preflight(
        workspace_root=root,
        dotenv_rel=args.dotenv,
        prefer_dotenv=args.prefer_dotenv,
        check_docker=check_docker,
        check_band=check_band,
        check_groq=check_groq,
    )
    active_secrets = pa._collect_active_secrets(root, args.dotenv)
    serialized = json.dumps(report, indent=2)
    pa._assert_zero_echo(serialized, known_secrets=active_secrets)

    if args.write_report:
        out_path = resolve_workspace_path(args.write_report, root)
        pa.write_redacted_report(
            report, str(out_path.relative_to(root)), root, known_secrets=active_secrets
        )
    print(serialized)
    return 0 if report["verdicts"]["phase11_readiness"] == "GO" else 1


if __name__ == "__main__":
    raise SystemExit(main())
