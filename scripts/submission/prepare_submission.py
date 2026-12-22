"""CLI for Phase 11 submission readiness auditing, staging, and tamper verification."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from pathlib import Path

from forgezero.agents.mandates import get_role_mandate
from forgezero.agents.roles import AgentRole
from forgezero.inference.budget import GROQ_GPT_OSS_20B_ESTIMATE_PRICING
from forgezero.paths import resolve_workspace_path
from forgezero.sandbox_policy import SandboxPolicy
from forgezero.submission.models import (
    RequirementStatus,
    SubmissionCopySpec,
    SubmissionReadinessReport,
)
from forgezero.submission.packager import stage_submission_bundle, verify_submission_bundle
from forgezero.submission.validator import (
    UNRESOLVED_ELIGIBILITY_QUESTIONS,
    SubmissionSecurityError,
    audit_mandate_text,
    load_official_vocabulary_terms,
    render_generic_mandate_file,
    validate_room_json,
    validate_stage_dirs,
    verify_fresh_clone_bundle,
)


def _atomic_write_report(path: Path, text: str, root: Path) -> None:
    resolved = resolve_workspace_path(path, root)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{resolved.name}.",
        suffix=".tmp",
        dir=str(resolved.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, resolved)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _run_read_only_audit(
    root: Path,
    bundle_dir: Path,
    room_json_path: Path | None,
    confirm_desktop_export: bool,
    forbidden_terms: tuple[str, ...],
) -> SubmissionReadinessReport:
    mandates = []
    for role in AgentRole:
        mandate = get_role_mandate(role)
        rendered = render_generic_mandate_file(role, mandate)
        mandates.append(
            audit_mandate_text(
                role.value,
                f"mandates/{role.value.lower()}.md",
                rendered,
                forbidden_terms=forbidden_terms,
            )
        )
    room_check = validate_room_json(
        room_json_path,
        confirm_desktop_export=confirm_desktop_export,
    )
    stages = validate_stage_dirs(bundle_dir)
    stage1_ready = any(
        s.stage_name == "stage-1" and s.status == RequirementStatus.READY for s in stages
    )
    allow_exec_default_false = SandboxPolicy().allow_execution is False
    checks = {
        "mandates": (
            RequirementStatus.READY
            if all(m.passed for m in mandates)
            else RequirementStatus.INVALID
        ),
        "room_json": room_check.status,
        "official_stages": RequirementStatus.READY if stage1_ready else RequirementStatus.MISSING,
        "presentation_pdf": RequirementStatus.MANUAL_REQUIRED,
        "demo_video_url": RequirementStatus.MANUAL_REQUIRED,
        "organizer_eligibility": RequirementStatus.UNVERIFIED,
        "allow_execution_default_false": (
            RequirementStatus.READY if allow_exec_default_false else RequirementStatus.INVALID
        ),
    }
    return SubmissionReadinessReport(
        mode="audit_only",
        overall_ready_to_submit=False,
        checks=checks,
        mandates=mandates,
        room_export=room_check,
        stages=stages,
        security_findings=[],
        unresolved_eligibility_questions=list(UNRESOLVED_ELIGIBILITY_QUESTIONS),
        manual_actions_remaining=[
            "Stage bundle with --stage-bundle after reviewing audit results.",
            "Complete authorized official challenge run and BAND Desktop room.json export.",
            "Render PDF presentation and record <= 5 min demo video.",
        ],
        copy_spec=SubmissionCopySpec(
            title="ForgeZero — Autonomous Self-Healing Software Factory",
            summary=(
                "Three-agent software factory (ATLAS, FORGE, SENTINEL) collaborating over BAND "
                "with Groq openai/gpt-oss-20b and exact-commit CPU-only Docker verification."
            ),
        ),
        allow_execution_default_false=allow_exec_default_false,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="ForgeZero Phase 11 submission audit, staging, and verification CLI."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Read-only readiness audit (default).")
    mode.add_argument("--audit-only", action="store_true", help="Read-only readiness audit.")
    mode.add_argument(
        "--stage-bundle",
        action="store_true",
        help="Stage clean reviewable bundle under .forgezero/submission_package/.",
    )
    mode.add_argument(
        "--verify-bundle",
        action="store_true",
        help="Verify CHECKSUMS.sha256, secret/PII scan, and mandate fair-play audit.",
    )
    parser.add_argument("--bundle-dir", default=".forgezero/submission_package")
    parser.add_argument("--deadline-utc", default="2026-12-22T17:00:00Z")
    parser.add_argument(
        "--harness-label",
        default="ForgeZero Python Orchestrator (band-sdk + pydantic-ai)",
    )
    parser.add_argument("--room-json", default=None)
    parser.add_argument("--confirm-desktop-export", action="store_true")
    parser.add_argument("--official-stages-dir", default=None)
    parser.add_argument("--official-usage-report", default=None)
    parser.add_argument("--cover-image", default=None)
    parser.add_argument("--allowed-public-handle", action="append", default=[])
    parser.add_argument("--confirm-pdf-ready", action="store_true")
    parser.add_argument("--confirm-video-url-ready", action="store_true")
    parser.add_argument("--use-groq-list-pricing", action="store_true")
    parser.add_argument("--fresh-clone-check", action="store_true")
    parser.add_argument("--run-harness-check", action="store_true")
    parser.add_argument("--write-report", default=None)
    parser.add_argument("--forbidden-terms", nargs="*", default=[])
    args = parser.parse_args(argv)

    root = Path.cwd().resolve()
    bundle_dir = resolve_workspace_path(args.bundle_dir, root)
    room_path = resolve_workspace_path(args.room_json, root) if args.room_json else None
    stages_path = (
        resolve_workspace_path(args.official_stages_dir, root) if args.official_stages_dir else None
    )
    cover_path = resolve_workspace_path(args.cover_image, root) if args.cover_image else None
    allowed_handles = tuple(args.allowed_public_handle)
    forbidden = tuple(dict.fromkeys((*args.forbidden_terms, *load_official_vocabulary_terms(root))))

    if args.verify_bundle:
        ok, issues = verify_submission_bundle(
            bundle_dir,
            forbidden_terms=forbidden,
            allowed_public_handles=allowed_handles,
        )
        fresh = (
            verify_fresh_clone_bundle(
                bundle_dir,
                workspace_root=root,
                harness_dir=root if args.run_harness_check else None,
                run_harness_check=args.run_harness_check,
                allowed_public_handles=allowed_handles,
            )
            if args.fresh_clone_check
            else None
        )
        if fresh is not None and not fresh.passed:
            ok = False
            issues.extend(f"fresh_clone:{n}" for n in fresh.notes)
        payload = {
            "phase": "PHASE_11",
            "mode": "verify_bundle",
            "bundle_dir": args.bundle_dir,
            "verified": ok,
            "issues": issues,
            "fresh_clone_audit": fresh.model_dump(mode="json") if fresh else None,
        }
        print(json.dumps(payload, indent=2))
        return 0 if ok else 1

    if args.stage_bundle:
        if args.official_usage_report:
            usage_paths = [resolve_workspace_path(args.official_usage_report, root)]
            usage_run_type = "official_challenge"
        else:
            default_usage = root / ".forgezero" / "reports" / "phase9_usage.json"
            usage_paths = [default_usage] if default_usage.is_file() else []
            usage_run_type = "rehearsal"
        try:
            readiness = stage_submission_bundle(
                workspace_root=root,
                bundle_dir=bundle_dir,
                usage_report_paths=usage_paths,
                usage_run_type=usage_run_type,  # type: ignore[arg-type]
                room_json_path=room_path,
                confirm_desktop_export=args.confirm_desktop_export,
                official_stages_dir=stages_path,
                cover_image_path=cover_path,
                harness_label=args.harness_label,
                deadline_utc=args.deadline_utc,
                pricing_config=(
                    GROQ_GPT_OSS_20B_ESTIMATE_PRICING if args.use_groq_list_pricing else None
                ),
                confirm_pdf_ready=args.confirm_pdf_ready,
                confirm_video_url_ready=args.confirm_video_url_ready,
                forbidden_terms=forbidden,
                allowed_public_handles=allowed_handles,
            )
        except SubmissionSecurityError as exc:
            print(json.dumps({"phase": "PHASE_11", "status": "BLOCKED", "error": str(exc)}))
            return 2

        fresh_audit = None
        if args.fresh_clone_check:
            fresh_audit = verify_fresh_clone_bundle(
                bundle_dir,
                workspace_root=root,
                harness_dir=root if args.run_harness_check else None,
                run_harness_check=args.run_harness_check,
                allowed_public_handles=allowed_handles,
            )
            readiness = readiness.model_copy(update={"fresh_clone_audit": fresh_audit})

        report_json = readiness.model_dump_json(indent=2) + "\n"
        if args.write_report:
            _atomic_write_report(Path(args.write_report), report_json, root)
        print(
            json.dumps(
                {
                    "phase": "PHASE_11",
                    "mode": "stage_bundle",
                    "bundle_dir": args.bundle_dir,
                    "deadline_utc": readiness.deadline_utc,
                    "overall_ready_to_submit": readiness.overall_ready_to_submit,
                    "mandates_all_passed": all(m.passed for m in readiness.mandates),
                    "room_export_status": readiness.room_export.status.value,
                    "stage_1_status": readiness.stages[0].status.value,
                    "cover_image_staged": readiness.cover_image_staged,
                    "security_findings_count": len(readiness.security_findings),
                    "fresh_clone_passed": fresh_audit.passed if fresh_audit else None,
                    "allow_execution_default_false": readiness.allow_execution_default_false,
                },
                indent=2,
            )
        )
        fresh_ok = fresh_audit is None or fresh_audit.passed
        return 0 if (all(m.passed for m in readiness.mandates) and fresh_ok) else 1

    # Default: read-only audit / dry-run
    readiness = _run_read_only_audit(
        root, bundle_dir, room_path, args.confirm_desktop_export, forbidden
    )
    report_json = readiness.model_dump_json(indent=2) + "\n"
    if args.write_report:
        _atomic_write_report(Path(args.write_report), report_json, root)
    print(report_json, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
