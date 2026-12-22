"""Clean, fail-closed staging packager for the Phase 11 submission bundle."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Iterable
from pathlib import Path
from typing import Literal

from forgezero.agents.mandates import get_role_mandate
from forgezero.agents.roles import AgentRole
from forgezero.inference.budget import PricingConfig
from forgezero.paths import resolve_workspace_path
from forgezero.rehearsal.artifacts import sha256_file
from forgezero.sandbox_policy import SandboxPolicy
from forgezero.submission.models import (
    STAGE_NAME_RE,
    MandateAuditResult,
    RequirementStatus,
    SubmissionCopySpec,
    SubmissionReadinessReport,
)
from forgezero.submission.validator import (
    UNRESOLVED_ELIGIBILITY_QUESTIONS,
    SubmissionSecurityError,
    aggregate_usage_export,
    audit_mandate_text,
    render_generic_mandate_file,
    scan_directory_for_secrets_and_pii,
    validate_room_json,
    validate_stage_dirs,
)


def _atomic_write_text(target: Path, content: str, root: Path) -> None:
    resolved = resolve_workspace_path(target, root)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{resolved.name}.",
        suffix=".tmp",
        dir=str(resolved.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, resolved)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _default_copy_spec() -> SubmissionCopySpec:
    return SubmissionCopySpec(
        title="ForgeZero — Autonomous Self-Healing Software Factory",
        summary=(
            "Three-agent software factory (ATLAS, FORGE, SENTINEL) collaborating over BAND "
            "with Groq openai/gpt-oss-20b, exact-commit CPU-only Docker verification, "
            "independent acceptance tests, and bounded crash-recoverable self-healing."
        ),
    )


def _load_safe_report_summary(workspace_root: Path) -> dict[str, dict[str, object]]:
    reports_dir = workspace_root / ".forgezero" / "reports"
    summary: dict[str, dict[str, object]] = {}
    if not reports_dir.is_dir():
        return summary
    for fname in (
        "phase1_live_verify.json",
        "phase2_live_verify.json",
        "phase3_live_verify.json",
        "phase4_live_verify.json",
        "phase5_live_verify.json",
        "phase6_live_verify.json",
        "phase7_live_verify.json",
        "phase8_live_verify.json",
        "phase9_rehearsal_report.json",
        "phase10_doctor.json",
        "phase10_band_cleanup.json",
        "phase10_preflight.json",
        "phase10_release_manifest.json",
        "phase12_doctor.json",
        "phase12_service_smoke.json",
        "phase12_release_smoke.json",
        "phase_a_preflight.json",
        "security_audit.json",
    ):
        fpath = reports_dir / fname
        if not fpath.is_file():
            continue
        try:
            data = json.loads(fpath.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        safe: dict[str, object] = {}
        for key in (
            "status",
            "final_state",
            "autonomous_clean",
            "repair_mode",
            "attempts_used",
            "task_status",
            "run_id",
            "clean_shutdown",
            "default_allow_execution",
            "clean_room_status",
            "reproducible_double_build_match",
            "total_findings",
        ):
            if key in data:
                safe[key] = data[key]
        if fname == "phase6_live_verify.json" and isinstance(data.get("live_groq_plan"), dict):
            safe["status"] = data["live_groq_plan"].get("status")
            safe["task_count"] = data["live_groq_plan"].get("task_count")
        if fname in {"phase10_release_manifest.json", "phase12_release_smoke.json"}:
            safe["status"] = data.get("clean_room_status")
        if fname == "phase10_band_cleanup.json":
            safe["status"] = (
                "ONLY_3_CANONICAL_REMAIN"
                if data.get("only_three_canonical_remain")
                else "CLEANUP_INCOMPLETE"
            )
            safe["total_remote_agents"] = data.get("total_remote_agents")
        if fname == "phase10_preflight.json" and isinstance(data.get("verdicts"), dict):
            safe["status"] = data["verdicts"].get("phase13_live_rehearsal_readiness")
        summary[fname] = safe
    return summary


_IMAGE_SIGNATURES: tuple[tuple[str, bytes, bytes | None], ...] = (
    (".png", b"\x89PNG\r\n\x1a\n", None),
    (".jpg", b"\xff\xd8\xff", None),
    (".jpeg", b"\xff\xd8\xff", None),
    (".webp", b"RIFF", b"WEBP"),
)
_MAX_COVER_IMAGE_BYTES = 10 * 1024 * 1024


def _validate_and_copy_cover_image(
    cover_image_path: Path, bundle_dir: Path, workspace_root: Path
) -> str:
    src = resolve_workspace_path(cover_image_path, workspace_root)
    if not src.is_file():
        raise SubmissionSecurityError(f"Cover image not found: {cover_image_path}")
    size = src.stat().st_size
    if size <= 0 or size > _MAX_COVER_IMAGE_BYTES:
        raise SubmissionSecurityError(
            f"Cover image size {size} bytes out of range (1..{_MAX_COVER_IMAGE_BYTES})."
        )
    ext = src.suffix.lower()
    head = src.read_bytes()[:16]
    matched = False
    for sig_ext, prefix, sub in _IMAGE_SIGNATURES:
        if ext == sig_ext and head.startswith(prefix):
            if sub is None or head[8:12] == sub:
                matched = True
                break
    if not matched:
        raise SubmissionSecurityError(
            f"Cover image failed magic-byte validation for extension {ext!r}."
        )
    dest_rel = f"assets/forgezero_cover{ext}"
    dest = resolve_workspace_path(bundle_dir / dest_rel, workspace_root)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest)
    return dest_rel


def _render_readme(
    *,
    usage_run_type: str,
    report_summary: dict[str, dict[str, object]],
    room_ready: bool,
    stage1_ready: bool,
    cover_relpath: str | None = None,
) -> str:
    p9_state = report_summary.get("phase9_rehearsal_report.json", {}).get("final_state", "NOT_RUN")
    banner = f"![ForgeZero]({cover_relpath})\n\n" if cover_relpath else ""
    room_note = (
        "Verified BAND Desktop export included."
        if room_ready
        else "PENDING manual BAND Desktop export (see ROOM_EXPORT_REQUIRED.txt)."
    )
    stage_note = (
        "Official stage outputs included."
        if stage1_ready
        else "PENDING authorized official challenge run."
    )
    return (
        "# ForgeZero — Autonomous Self-Healing Software Factory\n\n"
        f"{banner}"
        "> Specify. Build. Verify. Ship.\n\n"
        "ForgeZero is a Python 3.13 multi-agent software factory where three specialized "
        "autonomous agents collaborate over **BAND** (`band-sdk`) using Groq-hosted "
        "`openai/gpt-oss-20b` exclusively, paired with exact-commit CPU-only Docker "
        "verification.\n\n"
        "## Agents\n\n"
        "- **ATLAS** — Architect and Engineering Lead (planning, dependency DAG, "
        "delegation, handover)\n"
        "- **FORGE** — Software Implementation Engineer (file editing, Git commits, "
        "defect repair)\n"
        "- **SENTINEL** — Independent QA and Reliability Engineer (standalone acceptance "
        "tests, exact-commit snapshot verification, regression gates)\n\n"
        "## Bundle Contents\n\n"
        "- [`FACTORY.md`](FACTORY.md) — Architecture, guardrails, verified results, and "
        "limitations.\n"
        "- [`mandates/`](mandates/) — Generic, fair-play-compliant agent seat mandates.\n"
        "- [`usage.json`](usage.json) — Aggregated Groq token/request usage "
        f"(`run_type: {usage_run_type}`).\n"
        f"- `room.json` — {room_note}\n"
        f"- `stage-1/`+ — {stage_note}\n\n"
        "## Current Verification Snapshot\n\n"
        f"- Phase 9 Rehearsal #1 latest recorded state: `{p9_state}`\n"
        "- Default execution safety gate: `SandboxPolicy().allow_execution = False`\n"
        "- Inference lock: `groq` / `openai/gpt-oss-20b` only (no fallback, no local GPU)\n\n"
        "## Reproducible Setup\n\n"
        "```powershell\n"
        "$env:UV_CACHE_DIR = '.uv_cache'\n"
        "uv sync --group dev\n"
        "uv lock --check\n"
        "uv run --no-sync pytest -q\n"
        "uv run --no-sync ruff check src tests scripts\n"
        "uv run --no-sync ruff format --check src tests scripts\n"
        "```\n\n"
        "Copy `.env.example` to `.env` locally and supply your own `GROQ_API_KEY` and "
        "`BAND_USER_API_KEY` (never commit `.env`).\n"
    )


def _render_factory_md(
    report_summary: dict[str, dict[str, object]],
    usage_total_requests: int,
    usage_total_tokens: int | None,
    usage_run_type: str,
    estimated_list_price_usd: float | None = None,
) -> str:
    rows = []
    for fname, info in sorted(report_summary.items()):
        status = info.get("status") or info.get("final_state") or "UNKNOWN"
        rows.append(f"| `{fname}` | `{status}` |")
    evidence_table = "\n".join(rows) if rows else "| _(none found)_ | `UNVERIFIED` |"
    tokens_label = (
        str(usage_total_tokens) if usage_total_tokens is not None else "null (incomplete)"
    )
    est_label = (
        f"${estimated_list_price_usd:.6f} (list-rate estimate, not billed invoice)"
        if estimated_list_price_usd is not None
        else "null (no pricing config supplied)"
    )

    questions_md = "\n".join(f"- {q}" for q in UNRESOLVED_ELIGIBILITY_QUESTIONS)
    return (
        "# ForgeZero Factory Architecture (`FACTORY.md`)\n\n"
        "## 1. Workflow\n\n"
        "```text\n"
        "OPERATOR -> ATLAS (plan/delegate)\n"
        "         -> FORGE (implement/commit)\n"
        "         -> SENTINEL (independent tests + exact-commit Docker snapshot verification)\n"
        "         -> [DEFECT_REPORT -> FORGE repair -> SENTINEL re-verify + regressions]\n"
        "         -> ATLAS (post-run audit -> HANDOVER_READY)\n"
        "```\n\n"
        "## 2. Hard Architectural Locks\n\n"
        "- **Inference:** Exclusively Groq Cloud (`openai/gpt-oss-20b`), bounded shared "
        "concurrency (`<= 1`), no automatic provider/model fallback, no local GPU/Ollama.\n"
        "- **Communication:** Exclusively official BAND Python SDK (`BandAgentTransport`) "
        "across `forgezero_atlas`, `forgezero_forge`, and `forgezero_sentinel`.\n"
        "- **Execution Isolation:** CPU-only Docker sandbox (`--network=none`, read-only "
        "root filesystem, non-root `65532:65532`, dropped capabilities, "
        "`no-new-privileges`, memory/CPU/PID/time/output limits). "
        "`SandboxPolicy().allow_execution` defaults to `False` in library code.\n"
        "- **Verification Integrity:** Exact candidate Git commit snapshot exported via "
        "`git archive` (ignoring dirty uncommitted edits). `SENTINEL` alone can mark "
        "tasks `VERIFIED`.\n"
        "- **Self-Healing:** Bounded retry count, no-progress SHA detection, atomic "
        "repair checkpoints, and regression verification against previously passing suites.\n\n"
        "## 3. Recorded Evidence Summary\n\n"
        "| Report | Recorded Status |\n"
        "| :--- | :--- |\n"
        f"{evidence_table}\n\n"
        f"Aggregated `usage.json` (`run_type: {usage_run_type}`): "
        f"`total_requests={usage_total_requests}`, `total_tokens={tokens_label}`, "
        f"`actual_billed_usd=null`, `estimated_list_price_usd={est_label}`.\n\n"
        "## 4. Honest Limitations & Open Organizer Questions\n\n"
        "- Python path checks do not replace OS-level container isolation.\n"
        "- Windows NTFS directories inherit ACLs rather than enforcing POSIX `0600` mode bits.\n"
        "- BAND SDK room transcripts are explicitly flagged `band_desktop_export: false` and never "
        "presented as BAND Desktop `room.json` exports.\n"
        "- Unresolved organizer eligibility questions:\n"
        f"{questions_md}\n"
    )


def _render_presentation_outline(report_summary: dict[str, dict[str, object]]) -> str:
    p7 = report_summary.get("phase7_live_verify.json", {}).get("status", "UNVERIFIED")
    p8 = report_summary.get("phase8_live_verify.json", {}).get("status", "UNVERIFIED")
    return (
        "FORGEZERO — PRESENTATION DECK OUTLINE (TARGET: <= 50 MB PDF)\n"
        "============================================================\n\n"
        "Slide 1 — Title & Tagline\n"
        "  ForgeZero — Autonomous Self-Healing Software Factory\n"
        "  Specify. Build. Verify. Ship.\n\n"
        "Slide 2 — Problem & Dark Factory Architecture\n"
        "  End-to-end flow: OPERATOR -> ATLAS -> FORGE -> SENTINEL -> REPAIR -> HANDOVER_READY\n"
        "  Real BAND WebSocket collaboration + exclusive Groq openai/gpt-oss-20b inference\n\n"
        "Slide 3 — Three-Agent Roles & Guardrails\n"
        "  Generic fair-play mandates (mandates/atlas.md, forge.md, sentinel.md)\n"
        "  Default-deny permission matrix; SENTINEL-only verification approval\n"
        "  Fail-closed SandboxPolicy().allow_execution=False default\n\n"
        "Slide 4 — Exact-Commit Verification & CPU-Only Sandbox\n"
        "  git archive snapshot excludes dirty edits\n"
        "  --network=none, read-only root, non-root 65532:65532, resource caps\n\n"
        "Slide 5 — Real Bad Result Caught & Fixed (Evidence)\n"
        f"  Phase 7 ({p7}): SENTINEL rejected buggy Commit A with defects, "
        "approved fixed Commit B\n"
        f"  Phase 8 ({p8}): FORGE autonomously repaired defect in 1 attempt; "
        "regression suite passed\n"
        "  Add official challenge defect/repair evidence once Mode 2 completes\n\n"
        "Slide 6 — Real Usage & Token Transparency\n"
        "  Insert verified metrics from usage.json (requests, tokens, elapsed time)\n"
        "  Clearly note estimated_cost_usd=null unless verified dated pricing is supplied\n\n"
        "Slide 7 — Stage Reached, Honest Limitations & Demo\n"
        "  Insert official stage reached + harness verification summary\n"
        "  Note SDK transcript vs BAND Desktop export and organizer confirmation status\n"
    )


def _render_demo_video_script() -> str:
    return (
        "FORGEZERO — DEMO VIDEO SCRIPT & SHOT LIST (<= 5:00 MAX)\n"
        "=======================================================\n\n"
        "[0:00 - 0:30] Hook & Architecture\n"
        "  Show title card + brief overview of ATLAS, FORGE, SENTINEL on BAND + Groq.\n\n"
        "[0:30 - 1:30] Live BAND Room & Spec Dispatch\n"
        "  Show active BAND room with all 3 production agents online.\n"
        "  Dispatch the specification with zero mid-run steering.\n\n"
        "[1:30 - 2:30] ATLAS Plan & FORGE Implementation\n"
        "  Show ATLAS structured task DAG and TASK_ASSIGNMENT handoff.\n"
        "  Show FORGE writing code and committing exact candidate SHA.\n\n"
        "[2:30 - 3:45] SENTINEL Exact-Commit Verification & Self-Healing\n"
        "  Show independent acceptance tests running in --network=none CPU-only Docker.\n"
        "  Show defect detection -> FORGE repair -> SENTINEL re-verify + regressions.\n\n"
        "[3:45 - 4:30] HANDOVER_READY & Verified Outputs\n"
        "  Show clean repo, stage-1/+ artifacts, usage.json, and CHECKSUMS.sha256.\n\n"
        "[4:30 - 4:55] Honest Summary & Closing\n"
        "  Recap exact stage reached, real metrics, and key lesson learned.\n"
    )


def _clear_staging_dir(bundle_dir: Path, workspace_root: Path) -> None:
    resolved_bundle = resolve_workspace_path(bundle_dir, workspace_root)
    resolved_root = workspace_root.resolve(strict=True)
    if resolved_bundle == resolved_root:
        raise SubmissionSecurityError("Refusing to clear workspace root as staging directory.")
    if resolved_bundle.exists():
        for child in list(resolved_bundle.iterdir()):
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink(missing_ok=True)
    else:
        resolved_bundle.mkdir(parents=True, exist_ok=True)


def _copy_official_stages(
    official_stages_dir: Path, bundle_dir: Path, workspace_root: Path
) -> None:
    src_root = resolve_workspace_path(official_stages_dir, workspace_root)
    if not src_root.is_dir():
        raise FileNotFoundError(f"official_stages_dir not found: {official_stages_dir}")
    for child in sorted(src_root.iterdir()):
        if child.is_dir() and STAGE_NAME_RE.fullmatch(child.name):
            dest = resolve_workspace_path(bundle_dir / child.name, workspace_root)
            shutil.copytree(child, dest, symlinks=False)


def _write_checksums(bundle_dir: Path, workspace_root: Path) -> dict[str, str]:
    checksums: dict[str, str] = {}
    for entry in sorted(bundle_dir.rglob("*")):
        if not entry.is_file():
            continue
        rel = entry.relative_to(bundle_dir).as_posix()
        if rel == "CHECKSUMS.sha256":
            continue
        checksums[rel] = sha256_file(entry)
    lines = [f"{digest}  {rel}" for rel, digest in sorted(checksums.items())]
    _atomic_write_text(bundle_dir / "CHECKSUMS.sha256", "\n".join(lines) + "\n", workspace_root)
    return checksums


def stage_submission_bundle(
    *,
    workspace_root: Path,
    bundle_dir: Path | None = None,
    usage_report_paths: list[Path] | None = None,
    usage_run_type: Literal["rehearsal", "official_challenge"] = "rehearsal",
    room_json_path: Path | None = None,
    confirm_desktop_export: bool = False,
    official_stages_dir: Path | None = None,
    cover_image_path: Path | None = None,
    harness_label: str = "ForgeZero Python Orchestrator (band-sdk + pydantic-ai)",
    deadline_utc: str = "2026-12-22T17:00:00Z",
    pricing_config: PricingConfig | None = None,
    confirm_pdf_ready: bool = False,
    confirm_video_url_ready: bool = False,
    forbidden_agent_ids: Iterable[str] = (),
    forbidden_terms: Iterable[str] = (),
    extra_secrets: tuple[str, ...] = (),
    allowed_public_handles: Iterable[str] = (),
    mode: str = "stage_bundle",
) -> SubmissionReadinessReport:
    """Stage a clean, secret-scrubbed, checksummed submission draft inside *bundle_dir*."""
    root = workspace_root.resolve(strict=True)
    target_bundle = (
        resolve_workspace_path(bundle_dir, root)
        if bundle_dir is not None
        else resolve_workspace_path(".forgezero/submission_package", root)
    )
    _clear_staging_dir(target_bundle, root)

    # 1. Generic fair-play mandates
    mandate_results: list[MandateAuditResult] = []
    for role in AgentRole:
        mandate = get_role_mandate(role)
        rendered = render_generic_mandate_file(role, mandate, harness_label=harness_label)
        rel_name = f"mandates/{role.value.lower()}.md"
        _atomic_write_text(target_bundle / rel_name, rendered, root)
        mandate_results.append(
            audit_mandate_text(role.value, rel_name, rendered, forbidden_terms=forbidden_terms)
        )

    # 2. Usage export (real local reports only)
    if usage_report_paths is None:
        default_usage = root / ".forgezero" / "reports" / "phase9_usage.json"
        paths_to_use = [default_usage] if default_usage.is_file() else []
    else:
        paths_to_use = [p for p in usage_report_paths if p.is_file()]
    usage_export = aggregate_usage_export(
        paths_to_use,
        run_type=usage_run_type,
        pricing_config=pricing_config,
    )
    _atomic_write_text(
        target_bundle / "usage.json",
        usage_export.model_dump_json(indent=2) + "\n",
        root,
    )

    # 3. Room export (never fabricate BAND Desktop room.json)
    room_check = validate_room_json(
        room_json_path,
        confirm_desktop_export=confirm_desktop_export,
        forbidden_agent_ids=forbidden_agent_ids,
        extra_secrets=extra_secrets,
    )
    if room_check.is_verified_desktop_export and room_json_path is not None:
        resolved_room = resolve_workspace_path(room_json_path, root)
        shutil.copy2(resolved_room, target_bundle / "room.json")
    else:
        _atomic_write_text(
            target_bundle / "ROOM_EXPORT_REQUIRED.txt",
            "BAND Desktop room.json export has NOT been supplied yet.\n"
            "Do NOT substitute a band-sdk transcript as room.json.\n"
            "Export directly from BAND Desktop, then re-run:\n"
            "  scripts/submission/prepare_submission.py --stage-bundle "
            "--room-json <path> --confirm-desktop-export\n",
            root,
        )

    # 4. Official stages (never put rehearsal outputs into stage-1/)
    if official_stages_dir is not None:
        _copy_official_stages(official_stages_dir, target_bundle, root)
    stages = validate_stage_dirs(target_bundle)
    stage1_ready = any(
        s.stage_name == "stage-1" and s.status == RequirementStatus.READY for s in stages
    )
    if not stage1_ready:
        _atomic_write_text(
            target_bundle / "STAGE_OUTPUTS_REQUIRED.txt",
            "Official hackathon stage outputs (stage-1/, stage-2/, ...) have NOT been "
            "generated yet.\n"
            "Do NOT place Phase 9/10 rehearsal apps into stage-1/.\n"
            "After receiving explicit user authorization, run:\n"
            "  scripts/submission/run_official_challenge.py --confirm-official-challenge ...\n",
            root,
        )

    # Optional cover image (never fabricated!)
    cover_relpath: str | None = None
    if cover_image_path is not None:
        cover_relpath = _validate_and_copy_cover_image(cover_image_path, target_bundle, root)

    # Copy root LICENSE if present
    license_src = root / "LICENSE"
    if license_src.is_file():
        shutil.copy2(license_src, target_bundle / "LICENSE")

    # 5. Documentation drafts strictly inside staging dir
    report_summary = _load_safe_report_summary(root)
    _atomic_write_text(
        target_bundle / "README.md",
        _render_readme(
            usage_run_type=usage_run_type,
            report_summary=report_summary,
            room_ready=room_check.is_verified_desktop_export,
            stage1_ready=stage1_ready,
            cover_relpath=cover_relpath,
        ),
        root,
    )
    _atomic_write_text(
        target_bundle / "FACTORY.md",
        _render_factory_md(
            report_summary=report_summary,
            usage_total_requests=usage_export.total_requests,
            usage_total_tokens=usage_export.total_tokens,
            usage_run_type=usage_run_type,
            estimated_list_price_usd=usage_export.estimated_list_price_usd,
        ),
        root,
    )
    _atomic_write_text(
        target_bundle / "presentation/PRESENTATION_OUTLINE.txt",
        _render_presentation_outline(report_summary),
        root,
    )
    _atomic_write_text(
        target_bundle / "demo/DEMO_VIDEO_SCRIPT.txt",
        _render_demo_video_script(),
        root,
    )

    copy_spec = _default_copy_spec()
    _atomic_write_text(
        target_bundle / "SUBMISSION_COPY.json",
        copy_spec.model_dump_json(indent=2) + "\n",
        root,
    )

    # 6. Fail-closed secret, forbidden-file & local-path scan before finalizing
    security_findings = scan_directory_for_secrets_and_pii(
        target_bundle,
        extra_secrets=extra_secrets,
        allowed_public_handles=allowed_public_handles,
    )
    if security_findings:
        raise SubmissionSecurityError(
            f"Staging blocked: {len(security_findings)} secret/PII/forbidden-file "
            f"finding(s) detected in staging bundle."
        )

    allow_exec_default_false = SandboxPolicy().allow_execution is False
    mandates_ok = len(mandate_results) == 3 and all(m.passed for m in mandate_results)
    checks: dict[str, RequirementStatus] = {
        "readme_md": RequirementStatus.READY,
        "factory_md": RequirementStatus.READY,
        "mandates": RequirementStatus.READY if mandates_ok else RequirementStatus.INVALID,
        "usage_json": RequirementStatus.READY
        if usage_run_type == "official_challenge" and usage_export.usage_complete
        else RequirementStatus.UNVERIFIED,
        "room_json": room_check.status,
        "official_stages": RequirementStatus.READY if stage1_ready else RequirementStatus.MISSING,
        "security_scan": RequirementStatus.READY,
        "presentation_pdf": (
            RequirementStatus.READY if confirm_pdf_ready else RequirementStatus.MANUAL_REQUIRED
        ),
        "demo_video_url": (
            RequirementStatus.READY
            if confirm_video_url_ready
            else RequirementStatus.MANUAL_REQUIRED
        ),
        "organizer_eligibility": RequirementStatus.UNVERIFIED,
        "allow_execution_default_false": RequirementStatus.READY
        if allow_exec_default_false
        else RequirementStatus.INVALID,
    }

    manual_actions = [
        "Confirm organizer eligibility questions (band-sdk vs BAND Desktop seats, "
        "gpt-oss-20b track).",
        "Confirm previously exposed BAND_USER_API_KEY rotation.",
    ]
    if not stage1_ready:
        manual_actions.append(
            "Run authorized official challenge (scripts/submission/run_official_challenge.py "
            "--confirm-official-challenge ...) and stage stage-1/+ artifacts."
        )
    if not room_check.is_verified_desktop_export:
        manual_actions.append("Export genuine room.json directly from BAND Desktop.")
    if not confirm_pdf_ready:
        manual_actions.append(
            "Render PDF presentation (<= 50 MB) from presentation/PRESENTATION_OUTLINE.txt."
        )
    if not confirm_video_url_ready:
        manual_actions.append(
            "Record and upload demo video (<= 5 min) from demo/DEMO_VIDEO_SCRIPT.txt."
        )
    manual_actions.append(
        "Review staged bundle manually, push public GitHub repo, and submit official form."
    )

    readiness = SubmissionReadinessReport(
        deadline_utc=deadline_utc,
        mode=mode,
        overall_ready_to_submit=False,
        checks=checks,
        mandates=mandate_results,
        room_export=room_check,
        stages=stages,
        security_findings=[],
        cover_image_staged=cover_relpath is not None,
        unresolved_eligibility_questions=list(UNRESOLVED_ELIGIBILITY_QUESTIONS),
        manual_actions_remaining=manual_actions,
        copy_spec=copy_spec,
        allow_execution_default_false=allow_exec_default_false,
    )
    _atomic_write_text(
        target_bundle / "SUBMISSION_READINESS.json",
        readiness.model_dump_json(indent=2) + "\n",
        root,
    )

    # Re-scan after readiness JSON write so even metadata stays spotless
    post_findings = scan_directory_for_secrets_and_pii(
        target_bundle,
        extra_secrets=extra_secrets,
        allowed_public_handles=allowed_public_handles,
    )
    if post_findings:
        raise SubmissionSecurityError(
            f"Staging blocked after readiness write: {len(post_findings)} finding(s)."
        )

    _write_checksums(target_bundle, root)
    return readiness


def verify_submission_bundle(
    bundle_dir: Path,
    *,
    extra_secrets: tuple[str, ...] = (),
    forbidden_terms: Iterable[str] = (),
    allowed_public_handles: Iterable[str] = (),
) -> tuple[bool, list[str]]:
    """Verify CHECKSUMS.sha256 integrity, zero secrets/PII, and passing fair-play mandates."""
    issues: list[str] = []
    if not bundle_dir.is_dir():
        return False, [f"bundle_missing:{bundle_dir}"]

    checksum_file = bundle_dir / "CHECKSUMS.sha256"
    if not checksum_file.is_file():
        return False, ["missing:CHECKSUMS.sha256"]

    expected: dict[str, str] = {}
    for line in checksum_file.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        parts = stripped.split("  ", 1)
        if len(parts) != 2:
            issues.append(f"malformed_checksum_line:{stripped}")
            continue
        expected[parts[1]] = parts[0]

    actual_files = {
        entry.relative_to(bundle_dir).as_posix()
        for entry in bundle_dir.rglob("*")
        if entry.is_file() and entry.relative_to(bundle_dir).as_posix() != "CHECKSUMS.sha256"
    }

    for rel, exp_sha in sorted(expected.items()):
        target = bundle_dir / rel
        if not target.is_file():
            issues.append(f"missing:{rel}")
            continue
        act_sha = hashlib.sha256(target.read_bytes()).hexdigest()
        if act_sha != exp_sha:
            issues.append(f"tampered:{rel}")

    for extra_rel in sorted(actual_files - set(expected)):
        issues.append(f"unlisted:{extra_rel}")

    try:
        sec_findings = scan_directory_for_secrets_and_pii(
            bundle_dir,
            extra_secrets=extra_secrets,
            allowed_public_handles=allowed_public_handles,
        )
    except SubmissionSecurityError as exc:
        issues.append(f"security_error:{exc}")
    else:
        for finding in sec_findings:
            issues.append(
                f"security:{finding.category}:{finding.file_relpath}:{finding.line_number}"
            )

    for role in AgentRole:
        rel_mandate = f"mandates/{role.value.lower()}.md"
        mpath = bundle_dir / rel_mandate
        if not mpath.is_file():
            issues.append(f"missing_mandate:{rel_mandate}")
            continue
        res = audit_mandate_text(
            role.value,
            rel_mandate,
            mpath.read_text(encoding="utf-8"),
            forbidden_terms=forbidden_terms,
        )
        if not res.passed:
            issues.append(f"mandate_failed:{rel_mandate}:{res.leaked_terms_found}")

    return (not issues), issues
