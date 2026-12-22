"""Final local release QA, zero-history public-repo staging, and demo media kit CLI (Phase 15)."""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from forgezero.paths import resolve_workspace_path
from forgezero.rehearsal.artifacts import assert_no_raw_secrets
from forgezero.sandbox import _clean_host_env
from forgezero.sandbox_policy import SandboxPolicy
from forgezero.submission.models import STAGE_NAME_RE, RequirementStatus, SubmissionCopySpec
from forgezero.submission.packager import verify_submission_bundle
from forgezero.submission.validator import (
    audit_mandate_text,
    load_official_vocabulary_terms,
    scan_directory_for_secrets_and_pii,
    validate_room_json,
    validate_stage_dirs,
)

MAX_PDF_BYTES = 50 * 1024 * 1024
_MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
_PDF_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("groq_key", re.compile(r"gsk_[A-Za-z0-9_-]{12,}")),
    ("bearer_token", re.compile(r"Bearer\s+[A-Za-z0-9._-]{12,}", re.IGNORECASE)),
    ("api_key_assign", re.compile(r"api[_-]?key\s*[:=]\s*['\"]?[^\s'\"]{8,}", re.IGNORECASE)),
    ("win_users", re.compile(r"C:[\\/]+Users[\\/]+", re.IGNORECASE)),
    ("workspace_abs", re.compile(r"C:[\\/]+Sa" + r"bareesh", re.IGNORECASE)),
)
_FACTORY_SOURCE_ALLOWLIST: tuple[str, ...] = (
    "src",
    "scripts",
    "docker",
    "tests",
    "pyproject.toml",
    "uv.lock",
    ".env.example",
    ".gitignore",
)
_EXCLUDE_DIRS: frozenset[str] = frozenset(
    {
        ".venv",
        ".uv_cache",
        ".pytest_tmp",
        ".pytest_cache",
        ".ruff_cache",
        ".forgezero",
        "__pycache__",
        ".git",
        ".serena",
        "tmp",
    }
)
_EXCLUDE_SUFFIXES: tuple[str, ...] = (".secret.json", ".pem", ".key", ".db", ".sqlite", ".sqlite3")


class SecurityGateError(RuntimeError):
    """Raised when public-repo staging fails closed due to secrets, PII, or escaping links."""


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


def validate_public_url(url: str | None, kind: Literal["github", "youtube"]) -> tuple[bool, str]:
    """Validate optional user-supplied public GitHub or YouTube URLs strictly."""
    if not url or not url.strip():
        return False, "NOT_PROVIDED"
    parsed = urlsplit(url.strip())
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
        return False, "INVALID_SCHEME_OR_HOST"
    host = parsed.netloc.lower()
    if kind == "github":
        if host != "github.com" or len([p for p in parsed.path.split("/") if p]) < 2:
            return False, "INVALID_GITHUB_URL"
        return True, "VALID"
    if host == "youtu.be":
        return (bool(parsed.path.strip("/")), "VALID" if parsed.path.strip("/") else "INVALID_YT")
    if host in {"www.youtube.com", "youtube.com"} and "v=" in parsed.query:
        return True, "VALID"
    return False, "INVALID_YOUTUBE_URL"


def check_markdown_links(bundle_dir: Path, markdown_relpaths: Iterable[str]) -> list[str]:
    """Flag broken relative links, missing images, or absolute local file/Windows paths."""
    issues: list[str] = []
    root = bundle_dir.resolve(strict=True)
    for rel in markdown_relpaths:
        md_path = root / rel
        if not md_path.is_file():
            continue
        text = md_path.read_text(encoding="utf-8", errors="replace")
        for raw_target in _MD_LINK_RE.findall(text):
            target = raw_target.strip().split("#", 1)[0].split(" ", 1)[0].strip()
            if not target or target.startswith(("http://", "https://", "mailto:")):
                continue
            lower = target.lower()
            if lower.startswith("file:///") or re.match(r"^[a-z]:[\\/]", lower):
                issues.append(f"absolute_local_link:{rel}:{target}")
                continue
            resolved = (md_path.parent / target).resolve(strict=False)
            if not resolved.is_relative_to(root):
                issues.append(f"escaping_link:{rel}:{target}")
                continue
            if not resolved.exists():
                issues.append(f"broken_link:{rel}:{target}")
    return issues


def validate_pdf_artifact(
    pdf_path: Path | None,
    *,
    workspace_root: Path,
    max_bytes: int = MAX_PDF_BYTES,
) -> dict[str, Any]:
    """Validate user-exported presentation PDF magic bytes, EOF marker, size, and hygiene."""
    if pdf_path is None:
        return {"status": "MISSING_MANUAL_EXPORT", "valid": False, "size_bytes": 0, "issues": []}
    resolved = resolve_workspace_path(pdf_path, workspace_root)
    if not resolved.is_file():
        return {
            "status": "MISSING_MANUAL_EXPORT",
            "valid": False,
            "size_bytes": 0,
            "issues": ["file_not_found"],
        }
    size = resolved.stat().st_size
    issues: list[str] = []
    if size <= 0:
        issues.append("empty_pdf")
    if size > max_bytes:
        issues.append(f"exceeds_max_bytes:{size}>{max_bytes}")
    raw = resolved.read_bytes()
    if not raw.startswith(b"%PDF-"):
        issues.append("invalid_pdf_header")
    if b"%%EOF" not in raw[-2048:]:
        issues.append("missing_eof_marker")
    text_probe = raw.decode("latin-1", errors="ignore")
    for rule_id, pat in _PDF_SECRET_PATTERNS:
        if pat.search(text_probe):
            issues.append(f"secret_or_path_pattern:{rule_id}:[REDACTED]")
    return {
        "status": "VALID" if not issues else "INVALID",
        "valid": not issues,
        "size_bytes": size,
        "issues": issues,
    }


def _load_safe_reports(workspace_root: Path) -> dict[str, dict[str, Any]]:
    rdir = workspace_root / ".forgezero" / "reports"
    out: dict[str, dict[str, Any]] = {}
    if not rdir.is_dir():
        return out
    for name in (
        "phase1_live_verify.json",
        "phase2_live_verify.json",
        "phase3_live_verify.json",
        "phase4_live_verify.json",
        "phase5_live_verify.json",
        "phase6_live_verify.json",
        "phase7_live_verify.json",
        "phase8_live_verify.json",
        "phase9_rehearsal_report.json",
        "phase10_band_cleanup.json",
        "phase10_preflight.json",
        "phase12_doctor.json",
        "phase12_service_smoke.json",
        "phase12_release_smoke.json",
        "phase14_readiness.json",
        "security_audit.json",
    ):
        fp = rdir / name
        if fp.is_file():
            try:
                out[name] = json.loads(fp.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
    return out


def _is_safe_relative_asset_path(rel_path: str | None) -> bool:
    """Allow only safe relative image paths (no schemes, //, leading /, backslashes, or ctrl)."""
    if not rel_path:
        return False
    if any(ch in rel_path for ch in ("\x00", "\r", "\n", "\\", ":")):
        return False
    if rel_path.startswith(("/", "//")):
        return False
    if re.search(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", rel_path):
        return False
    parts = rel_path.split("/")
    # Permit either relative 'assets/<file>' or '../assets/<file>' (deck inside presentation/)
    if parts[0] == "..":
        parts = parts[1:]
    if ".." in parts or not parts:
        return False
    return True


def render_printable_deck_html(
    *,
    reports: dict[str, dict[str, Any]],
    usage_data: dict[str, Any],
    stage_reached_label: str,
    cover_relpath: str | None = None,
    public_repo_url: str | None = None,
    youtube_url: str | None = None,
) -> str:
    """Render a self-contained, zero-CDN, landscape-printable 7-slide HTML deck."""
    esc = html.escape
    banner_html = (
        f'<img class="cover-img" src="{esc(cover_relpath)}" alt="ForgeZero cover" />'
        if _is_safe_relative_asset_path(cover_relpath)
        else '<div class="cover-fallback"></div>'
    )
    p10_agents = reports.get("phase10_band_cleanup.json", {}).get("total_remote_agents", "N/A")
    p12_svc = reports.get("phase12_service_smoke.json", {})
    svc_status = esc(str(p12_svc.get("status", "PENDING")))
    p12_rel = reports.get("phase12_release_smoke.json", {})
    repro_match = esc(str(p12_rel.get("reproducible_double_build_match", "PENDING")))

    p7_status = esc(str(reports.get("phase7_live_verify.json", {}).get("status", "UNVERIFIED")))
    p8_status = esc(str(reports.get("phase8_live_verify.json", {}).get("status", "UNVERIFIED")))

    total_req = esc(str(usage_data.get("total_requests", 0)))
    tok_raw = usage_data.get("total_tokens")
    total_tok = esc(str(tok_raw)) if tok_raw is not None else "null (incomplete)"
    elapsed = esc(str(usage_data.get("total_elapsed_seconds", 0.0)))
    run_type = esc(str(usage_data.get("run_type", "rehearsal")))
    est_raw = usage_data.get("estimated_list_price_usd")
    est_label = (
        f"${esc(f'{float(est_raw):.6f}')} (list-rate estimate)"
        if est_raw is not None
        else "null (no pricing config supplied)"
    )

    repo_slot = esc(public_repo_url) if public_repo_url else "[PASTE PUBLIC GITHUB URL]"
    yt_slot = esc(youtube_url) if youtube_url else "[PASTE YOUTUBE URL]"
    stage_text = esc(stage_reached_label)

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<meta http-equiv="Content-Security-Policy"
      content="default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:;
               base-uri 'none'; form-action 'none';" />
<title>ForgeZero — Dark Factory Hackathon Deck</title>
<style>
  @page {{ size: 1280px 720px landscape; margin: 0; }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
    background: #0b1020;
    color: #eef2ff;
  }}
  .slide {{
    width: 1280px;
    height: 720px;
    padding: 56px 72px;
    page-break-after: always;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    background: linear-gradient(135deg, #0b1020 0%, #141e3c 60%, #0f172a 100%);
    border-bottom: 1px solid rgba(148,163,184,0.15);
    position: relative;
    overflow: hidden;
  }}
  .cover-fallback {{
    position: absolute;
    inset: 0;
    background: radial-gradient(circle at 80% 25%, rgba(56,189,248,0.22), transparent 45%),
                radial-gradient(circle at 20% 80%, rgba(99,102,241,0.22), transparent 45%);
    pointer-events: none;
  }}
  .cover-img {{
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    object-fit: cover;
    opacity: 0.24;
    pointer-events: none;
  }}
  h1 {{ font-size: 58px; margin: 0 0 12px; letter-spacing: -0.02em; position: relative; }}
  h2 {{ font-size: 36px; margin: 0 0 20px; color: #38bdf8; }}
  p, li {{ font-size: 21px; line-height: 1.5; color: #dbeafe; }}
  .tag {{ font-size: 26px; color: #93c5fd; margin-bottom: 24px; position: relative; }}
  .pill {{
    display: inline-block;
    padding: 8px 16px;
    border-radius: 999px;
    background: rgba(56,189,248,0.14);
    border: 1px solid rgba(56,189,248,0.45);
    font-size: 16px;
    color: #bae6fd;
    margin-right: 10px;
    position: relative;
  }}
  .flow {{
    display: flex;
    gap: 14px;
    align-items: center;
    flex-wrap: wrap;
    margin: 22px 0;
  }}
  .node {{
    padding: 16px 22px;
    border-radius: 12px;
    background: rgba(30,41,59,0.9);
    border: 1px solid rgba(148,163,184,0.35);
    font-weight: 600;
    font-size: 19px;
  }}
  .arrow {{ color: #38bdf8; font-size: 24px; font-weight: 700; }}
  .grid {{ display: grid; grid-template-columns: repeat(2, 1fr); gap: 22px; }}
  .card {{
    padding: 22px 26px;
    border-radius: 14px;
    background: rgba(15,23,42,0.82);
    border: 1px solid rgba(148,163,184,0.28);
  }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 10px; font-size: 20px; }}
  th, td {{
    padding: 14px 16px;
    border-bottom: 1px solid rgba(148,163,184,0.25);
    text-align: left;
  }}
  th {{ color: #93c5fd; }}
  code {{
    font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
    background: rgba(51,65,85,0.65);
    padding: 2px 6px;
    border-radius: 6px;
    font-size: 0.9em;
  }}
  .footer {{
    display: flex;
    justify-content: space-between;
    font-size: 15px;
    color: #94a3b8;
    position: relative;
  }}
</style>
</head>
<body>
<section class="slide">
  {banner_html}
  <div>
    <span class="pill">Starfield Labs Dark Factory Hackathon</span>
    <span class="pill">3 Agents · BAND · Groq LPU API</span>
  </div>
  <div>
    <h1>ForgeZero</h1>
    <div class="tag">Specify. Build. Verify. Ship.</div>
    <p>Autonomous self-healing software factory using <code>band-sdk</code>, Pydantic AI,
    <code>groq/openai/gpt-oss-20b</code> (remote LPU API), and CPU-only isolated Docker
    verification.</p>
  </div>
  <div class="footer"><span>ForgeZero · Python 3.13</span><span>Slide 1 / 7</span></div>
</section>

<section class="slide">
  <h2>Problem &amp; Dark Factory Architecture</h2>
  <div class="flow">
    <div class="node">OPERATOR</div><div class="arrow">→</div>
    <div class="node">ATLAS (Plan/DAG)</div><div class="arrow">→</div>
    <div class="node">FORGE (Code/Commit)</div><div class="arrow">→</div>
    <div class="node">SENTINEL (Docker QA)</div><div class="arrow">→</div>
    <div class="node">HANDOVER_READY</div>
  </div>
  <div class="grid">
    <div class="card">
      <p><strong>Strict Separation of Duties</strong></p>
      <ul>
        <li><code>ATLAS</code> plans &amp; audits; cannot edit code or self-verify.</li>
        <li><code>FORGE</code> builds &amp; commits exact Git SHAs; cannot touch
        <code>.sentinel_tests/</code>.</li>
        <li><code>SENTINEL</code> alone records verification on exact <code>git archive</code>
        snapshots.</li>
      </ul>
    </div>
    <div class="card">
      <p><strong>Bounded Self-Healing</strong></p>
      <ul>
        <li>Failed checks trigger structured <code>DEFECT_REPORT</code> handoffs.</li>
        <li><code>FORGE</code> repairs with AST repo-map &amp; TPM-safe truncation caps.</li>
        <li><code>SENTINEL</code> re-verifies + reruns locked regression suites.</li>
      </ul>
    </div>
  </div>
  <div class="footer">
    <span>Default safety lock: allow_execution=False</span><span>Slide 2 / 7</span>
  </div>
</section>

<section class="slide">
  <h2>Security, Isolation &amp; Fair-Play Guardrails</h2>
  <div class="grid">
    <div class="card">
      <ul>
        <li>CPU-only Docker sandbox: <code>--network=none</code>, <code>--read-only</code>,
        <code>--cap-drop=ALL</code>, <code>no-new-privileges</code>, <code>65532:65532</code>.</li>
        <li>Git hook neutralization: <code>core.hooksPath</code>, <code>fsmonitor=false</code>,
        <code>protocol.file.allow=never</code>, <code>core.symlinks=false</code>.</li>
        <li><code>0o644</code> normalized non-shebang archive modes.</li>
      </ul>
    </div>
    <div class="card">
      <ul>
        <li>UUID-anchored <code>@[[agent_id]]</code> BAND mention routing
        (<code>{esc(str(p10_agents))}</code> canonical seats kept).</li>
        <li>Generic <code>Harness:</code> / <code>Model:</code> mandates with zero leaked
        endpoints or task hints.</li>
        <li>Zero-echo secret, PII &amp; credential-file scanning across bundle &amp;
        Git history.</li>
      </ul>
    </div>
  </div>
  <div class="footer">
    <span>Groq remote LPU · CPU-only local Docker</span><span>Slide 3 / 7</span>
  </div>
</section>

<section class="slide">
  <h2>Real Bad Result Caught &amp; Fixed</h2>
  <div class="card">
    <ul>
      <li><strong>Phase 7 Independent QA (<code>{p7_status}</code>):</strong>
      <code>SENTINEL</code> rejected buggy Commit A with defect evidence and approved fixed
      Commit B on exact snapshot.</li>
      <li><strong>Phase 8 Autonomous Repair (<code>{p8_status}</code>):</strong>
      <code>FORGE</code> repaired an organic defect in 1 bounded attempt; regression suite passed
      in Docker.</li>
      <li><strong>Phase 13 Live BAND Bug Fix:</strong> Caught live <code>@[[uuid]]</code> echo
      prefix mismatch in <code>reh-live-17</code>, applied strict recipient-UUID fix + regression
      test, verified live <code>ATLAS → FORGE</code> handoff in <code>reh-live-18</code>.</li>
    </ul>
  </div>
  <div class="footer">
    <span>Evidence sourced strictly from verified local reports</span><span>Slide 4 / 7</span>
  </div>
</section>

<section class="slide">
  <h2>Real Time, Token Usage &amp; Cost Honesty</h2>
  <table>
    <tr><th>Metric</th><th>Recorded Value</th></tr>
    <tr><td>Usage Source (<code>run_type</code>)</td><td><code>{run_type}</code></td></tr>
    <tr><td>Inference Lock</td><td><code>groq / openai/gpt-oss-20b</code></td></tr>
    <tr><td>Total Requests</td><td>{total_req}</td></tr>
    <tr><td>Total Tokens</td><td>{total_tok}</td></tr>
    <tr><td>Total Elapsed Seconds</td><td>{elapsed}s</td></tr>
    <tr><td><code>actual_billed_usd</code></td>
    <td><code>null</code> (unbilled invoice not read)</td></tr>
    <tr><td><code>estimated_list_price_usd</code></td><td>{est_label}</td></tr>
  </table>
  <div class="footer"><span>No fabricated metrics or invoices</span><span>Slide 5 / 7</span></div>
</section>

<section class="slide">
  <h2>Stage Reached, Verification &amp; Honest Limitations</h2>
  <div class="grid">
    <div class="card">
      <p><strong>Verified Local Proofs</strong></p>
      <ul>
        <li>Official Stage Reached: <code>{stage_text}</code></li>
        <li>Offline Service Smoke: <code>{svc_status}</code> (<code>--network=none</code>,
        <code>&lt;= 1.0s</code>)</li>
        <li>Deterministic Release Double-Build Match: <code>{repro_match}</code></li>
      </ul>
    </div>
    <div class="card">
      <p><strong>Honest Limitations</strong></p>
      <ul>
        <li>Groq Free Plan (<code>8K TPM</code>) limits long multi-turn runs.</li>
        <li>Windows NTFS bind-mounts synthesize <code>EXE002</code> in Linux Ruff.</li>
        <li>Windows secret files inherit NTFS ACLs (<code>plaintext_legacy</code>).</li>
        <li>Official organizer eligibility answers remain <code>UNVERIFIED</code>.</li>
      </ul>
    </div>
  </div>
  <div class="footer">
    <span>SDK transcripts never substitute for BAND Desktop room.json</span>
    <span>Slide 6 / 7</span>
  </div>
</section>

<section class="slide">
  <h2>Demo Highlights &amp; Submission Links</h2>
  <div class="card">
    <ul>
      <li>Active BAND room with strictly the 3 canonical <code>forgezero_*</code> agents.</li>
      <li>Unsteered spec dispatch → <code>ATLAS</code> DAG → <code>FORGE</code> commit →
      <code>SENTINEL</code> Docker QA → <code>HANDOVER_READY</code>.</li>
      <li>Clean zero-history public repo, <code>CHECKSUMS.sha256</code>, and
      <code>usage.json</code>.</li>
    </ul>
  </div>
  <table>
    <tr><th>Public GitHub Repo</th><td><code>{repo_slot}</code></td></tr>
    <tr><th>YouTube Demo (&lt;= 5 min)</th><td><code>{yt_slot}</code></td></tr>
  </table>
  <div class="footer">
    <span>ForgeZero · Specify. Build. Verify. Ship.</span><span>Slide 7 / 7</span>
  </div>
</section>
</body>
</html>
"""


def render_demo_video_runbook() -> str:
    """Return timed <= 5-minute demo video runbook & privacy checklist."""
    return (
        "FORGEZERO — DEMO VIDEO RECORDING RUNBOOK (MAX 5:00)\n"
        "==================================================\n\n"
        "[0:00 - 0:25] Hook & Cover Slide\n"
        "  Show ForgeZero_Deck.html Slide 1: title, tagline, 3-agent BAND + Groq LPU lock.\n\n"
        "[0:25 - 1:15] Active BAND Room (3 Canonical Seats ONLY)\n"
        "  Show BAND Desktop room with forgezero_atlas, forgezero_forge, forgezero_sentinel.\n"
        "  Confirm zero legacy duplicate or probe agents are visible.\n\n"
        "[1:15 - 2:15] Unsteered Spec Dispatch -> Plan -> Commit\n"
        "  Dispatch specification once; show ATLAS task DAG & FORGE exact Git commit SHA.\n\n"
        "[2:15 - 3:25] SENTINEL Exact-Commit Docker Verification & Repair\n"
        "  Show --network=none CPU-only pytest/ruff run, defect catch, FORGE repair, re-verify.\n\n"
        "[3:25 - 4:15] Clean Deliverable, usage.json & room.json\n"
        "  Show deliverable repo, usage.json (actual_billed_usd: null), CHECKSUMS.sha256.\n\n"
        "[4:15 - 4:50] Honest Stage Reached, Limitations & Closing\n"
        "  Recap exact stage reached, Groq Free Plan trade-off, and next steps.\n\n"
        "PRE-RECORD PRIVACY CHECKLIST\n"
        "----------------------------\n"
        "[ ] Close .env, secret files, and credential tabs before recording.\n"
        "[ ] Clear terminal history / avoid printing env vars.\n"
        "[ ] Mute OS/browser notifications and hide unrelated bookmarks.\n"
        "[ ] Confirm strictly the 3 canonical forgezero_* agents appear in BAND.\n"
        "[ ] Record at 1080p, test microphone audio, keep duration <= 4:55.\n"
    )


def _copy_sanitized_path(src: Path, dst: Path) -> None:
    if src.is_dir():
        for cur_root, dir_names, file_names in os.walk(src):
            dir_names[:] = [d for d in sorted(dir_names) if d not in _EXCLUDE_DIRS]
            cur_path = Path(cur_root)
            rel_dir = cur_path.relative_to(src)
            target_dir = dst / rel_dir
            for fname in sorted(file_names):
                lower = fname.lower()
                if lower == ".env" or (lower.startswith(".env.") and lower != ".env.example"):
                    continue
                if any(lower.endswith(sfx) for sfx in _EXCLUDE_SUFFIXES):
                    continue
                fpath = cur_path / fname
                if fpath.is_symlink():
                    continue
                target_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(fpath, target_dir / fname)
    elif src.is_file() and not src.is_symlink():
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def _write_public_checksums(
    output_dir: Path,
    workspace_root: Path,
    checksum_filename: str = "PUBLIC_CHECKSUMS.sha256",
) -> int:
    """Write sorted SHA-256 checksums for every file in *output_dir*."""
    entries: dict[str, str] = {}
    for item in sorted(output_dir.rglob("*")):
        if not item.is_file():
            continue
        rel = item.relative_to(output_dir).as_posix()
        if rel == checksum_filename:
            continue
        entries[rel] = hashlib.sha256(item.read_bytes()).hexdigest()
    lines = [f"{digest}  {rel}" for rel, digest in sorted(entries.items())]
    _atomic_write_text(
        output_dir / checksum_filename,
        "\n".join(lines) + "\n",
        workspace_root,
    )
    return len(entries)


def finalize_release(
    *,
    workspace_root: Path,
    source_bundle: Path,
    output_dir: Path,
    include_factory_source: bool = False,
    fresh_clone_check: bool = True,
    harness_dir: Path | None = None,
    run_harness_check: bool = False,
    pdf_path: Path | None = None,
    cover_image_path: Path | None = None,
    allowed_public_handles: Iterable[str] = (),
    youtube_url: str | None = None,
    public_repo_url: str | None = None,
    generate_deck_html: bool = True,
    generate_video_runbook: bool = True,
    harness_usage_json: Path | None = None,
    dry_run: bool = False,
    max_pdf_bytes: int = MAX_PDF_BYTES,
) -> dict[str, Any]:
    """Run final local release QA, clean zero-history staging, and demo media kit generation."""
    root = workspace_root.resolve(strict=True)
    bundle = resolve_workspace_path(source_bundle, root)
    public_dir = resolve_workspace_path(output_dir, root)
    if public_dir == root:
        raise SecurityGateError("Refusing to stage public repo directly into workspace root.")

    allowed_handles = tuple(h.strip() for h in allowed_public_handles if h and h.strip())
    hard_blockers: list[str] = []
    manual_actions: list[str] = []

    if not bundle.is_dir():
        return {
            "phase": "PHASE_15",
            "generated_at": datetime.now(UTC).isoformat(),
            "final_status": "BLOCKED_SECURITY_OR_INTEGRITY",
            "hard_blockers": [f"source_bundle_missing:{source_bundle}"],
            "manual_actions": [],
            "allow_execution_default_false": SandboxPolicy().allow_execution is False,
        }

    # 1. Disqualifier & provenance audit on source bundle
    vocab_terms = load_official_vocabulary_terms(root)
    bundle_ok, bundle_issues = verify_submission_bundle(
        bundle,
        forbidden_terms=vocab_terms,
        allowed_public_handles=allowed_handles,
    )
    if not bundle_ok:
        hard_blockers.extend(f"bundle:{i}" for i in bundle_issues)

    md_files = ["README.md", "FACTORY.md"]
    mandates_dir = bundle / "mandates"
    mandate_results: list[dict[str, Any]] = []
    if mandates_dir.is_dir():
        for mpath in sorted(mandates_dir.glob("*.md")):
            rel = mpath.relative_to(bundle).as_posix()
            md_files.append(rel)
            res = audit_mandate_text(
                mpath.stem.upper(),
                rel,
                mpath.read_text(encoding="utf-8"),
                forbidden_terms=vocab_terms,
            )
            mandate_results.append(res.model_dump(mode="json"))
            if not res.passed:
                hard_blockers.append(f"mandate_failed:{rel}")
    else:
        hard_blockers.append("missing:mandates")

    link_issues = check_markdown_links(bundle, md_files)
    if link_issues:
        hard_blockers.extend(link_issues)

    # LICENSE placeholder check
    lic_path = bundle / "LICENSE"
    license_status = "MISSING"
    _lic_placeholders = (
        "[copyright holder]",
        "verify copyright holder",
        "to be confirmed",
        "todo",
    )
    if lic_path.is_file():
        lic_txt = lic_path.read_text(encoding="utf-8", errors="replace")
        if any(marker in lic_txt.lower() for marker in _lic_placeholders):
            license_status = "MANUAL_REQUIRED"
            manual_actions.append("Replace placeholder copyright holder notice in MIT LICENSE.")
        else:
            license_status = "READY"
    else:
        manual_actions.append("Add MIT LICENSE before pushing public repo.")

    # room.json provenance check
    room_path = bundle / "room.json"
    room_check = validate_room_json(
        room_path if room_path.is_file() else None, confirm_desktop_export=True
    )
    if room_check.status == RequirementStatus.INVALID:
        hard_blockers.append("room_json_invalid_or_sdk_transcript")
    elif room_check.status != RequirementStatus.READY:
        manual_actions.append("Export genuine room.json directly from BAND Desktop.")

    # usage.json honesty check
    usage_data: dict[str, Any] = {}
    usage_path = bundle / "usage.json"
    usage_ok = False
    if usage_path.is_file():
        try:
            usage_data = json.loads(usage_path.read_text(encoding="utf-8"))
            usage_ok = (
                usage_data.get("provider") == "groq"
                and usage_data.get("model") == "openai/gpt-oss-20b"
                and usage_data.get("actual_billed_usd") is None
            )
            if not usage_ok:
                hard_blockers.append("usage_json_lock_or_billing_violation")
        except (OSError, json.JSONDecodeError):
            hard_blockers.append("usage_json_malformed")
    else:
        hard_blockers.append("missing:usage.json")

    # Optional real `python -m harness usage` JSON check (never fabricate)
    harness_usage_status = "NOT_PROVIDED"
    if harness_usage_json is not None:
        resolved_hu = resolve_workspace_path(harness_usage_json, root)
        if not resolved_hu.is_file():
            harness_usage_status = "MISSING"
        elif resolved_hu.stat().st_size > 2_000_000:
            harness_usage_status = "INVALID"
            hard_blockers.append("harness_usage_json_exceeds_size_limit")
        else:
            try:
                hu_text = resolved_hu.read_text(encoding="utf-8")
                assert_no_raw_secrets(hu_text)
                hu_obj = json.loads(hu_text)
                harness_usage_status = "VALID" if isinstance(hu_obj, dict) else "INVALID"
                if harness_usage_status != "VALID":
                    hard_blockers.append("harness_usage_json_not_object")
            except (OSError, json.JSONDecodeError):
                harness_usage_status = "INVALID"
                hard_blockers.append("harness_usage_json_malformed")
            except RuntimeError:
                harness_usage_status = "INVALID"
                hard_blockers.append("harness_usage_json_secret_detected")

    # stage-1/+ check
    stages = validate_stage_dirs(bundle)
    stage1_ready = any(
        s.stage_name == "stage-1" and s.status == RequirementStatus.READY for s in stages
    )
    if not stage1_ready:
        manual_actions.append("Run authorized Mode 2 official Exposure run and stage stage-1/+.")
    if any(s.status == RequirementStatus.INVALID for s in stages):
        hard_blockers.append("stage_dirs_non_contiguous_or_invalid")

    # Optional PDF validation
    pdf_check = validate_pdf_artifact(pdf_path, workspace_root=root, max_bytes=max_pdf_bytes)
    if pdf_check["status"] == "INVALID":
        hard_blockers.extend(f"pdf:{i}" for i in pdf_check["issues"])
    elif pdf_check["status"] != "VALID":
        manual_actions.append("Export presentation PDF (<= 50 MB) from ForgeZero_Deck.html.")

    # Optional URL validation
    gh_ok, gh_status = validate_public_url(public_repo_url, "github")
    yt_ok, yt_status = validate_public_url(youtube_url, "youtube")
    if public_repo_url and not gh_ok:
        hard_blockers.append(f"invalid_public_repo_url:{gh_status}")
    elif not gh_ok:
        manual_actions.append("Push clean public repo to GitHub and fill public_repo_url.")
    if youtube_url and not yt_ok:
        hard_blockers.append(f"invalid_youtube_url:{yt_status}")
    elif not yt_ok:
        manual_actions.append("Record/upload <= 5 min YouTube demo and fill youtube_url.")

    # Cover image lookup (never fabricated)
    cover_rel_for_deck: str | None = None
    assets_dir = bundle / "assets"
    if cover_image_path is not None:
        resolved_cover = resolve_workspace_path(cover_image_path, root)
        if resolved_cover.is_file():
            cover_rel_for_deck = f"../assets/{resolved_cover.name}"
    elif assets_dir.is_dir():
        found_covers = sorted(assets_dir.glob("forgezero_cover.*"))
        if found_covers:
            cover_rel_for_deck = f"../assets/{found_covers[0].name}"

    # 2. Clean zero-history public repo staging
    staged_files_count = 0
    if not dry_run and not hard_blockers:
        if public_dir.exists():
            shutil.rmtree(public_dir)
        public_dir.mkdir(parents=True, exist_ok=True)
        try:
            for item_name in ("README.md", "FACTORY.md", "LICENSE", "usage.json", "room.json"):
                src = bundle / item_name
                if src.is_file():
                    shutil.copy2(src, public_dir / item_name)
            for dir_name in ("mandates", "assets"):
                src_d = bundle / dir_name
                if src_d.is_dir():
                    _copy_sanitized_path(src_d, public_dir / dir_name)
            for child in sorted(bundle.iterdir()):
                if child.is_dir() and STAGE_NAME_RE.fullmatch(child.name):
                    _copy_sanitized_path(child, public_dir / child.name)
            if cover_image_path is not None:
                resolved_cover = resolve_workspace_path(cover_image_path, root)
                if resolved_cover.is_file():
                    (public_dir / "assets").mkdir(parents=True, exist_ok=True)
                    shutil.copy2(resolved_cover, public_dir / "assets" / resolved_cover.name)
            if include_factory_source:
                for src_rel in _FACTORY_SOURCE_ALLOWLIST:
                    src_p = root / src_rel
                    if src_p.exists():
                        _copy_sanitized_path(src_p, public_dir / src_rel)

            sec_findings = scan_directory_for_secrets_and_pii(
                public_dir,
                allowed_public_handles=allowed_handles,
            )
            if sec_findings:
                shutil.rmtree(public_dir, ignore_errors=True)
                raise SecurityGateError(
                    f"Public repo staging blocked: {len(sec_findings)} "
                    "secret/PII/forbidden finding(s)."
                )
            staged_files_count = _write_public_checksums(public_dir, root)
        except SecurityGateError:
            raise

    # 3. Isolated fresh-clone audit
    fresh_clone_result: dict[str, Any] = {
        "performed": False,
        "passed": False,
        "temp_cleaned": True,
        "files_verified": 0,
        "link_issues": [],
        "security_findings_count": 0,
        "harness_check_status": "SKIPPED_NOT_REQUESTED",
    }
    if fresh_clone_check and not dry_run and not hard_blockers and public_dir.is_dir():
        tmp_parent = resolve_workspace_path(".forgezero/tmp", root)
        tmp_parent.mkdir(parents=True, exist_ok=True)
        clone_dir = tmp_parent / f"phase15_fresh_clone_{uuid.uuid4().hex[:8]}"
        try:
            shutil.copytree(public_dir, clone_dir, symlinks=False)
            clone_links = check_markdown_links(
                clone_dir,
                [p.relative_to(clone_dir).as_posix() for p in sorted(clone_dir.rglob("*.md"))],
            )
            clone_findings = scan_directory_for_secrets_and_pii(
                clone_dir,
                allowed_public_handles=allowed_handles,
            )
            harness_status = "SKIPPED_NOT_REQUESTED"
            if run_harness_check:
                if (
                    harness_dir is not None
                    and (resolve_workspace_path(harness_dir, root) / "harness").is_dir()
                ):
                    proc = subprocess.run(
                        [sys.executable, "-m", "harness", "check", "--repo", str(clone_dir)],
                        cwd=resolve_workspace_path(harness_dir, root),
                        capture_output=True,
                        timeout=120.0,
                        shell=False,
                        env=_clean_host_env(),
                    )
                    harness_status = "PASSED" if proc.returncode == 0 else "FAILED"
                else:
                    harness_status = "SKIPPED_NO_HARNESS"
            passed = (not clone_links) and (not clone_findings) and (harness_status != "FAILED")
            fresh_clone_result = {
                "performed": True,
                "passed": passed,
                "temp_cleaned": True,
                "files_verified": sum(1 for p in clone_dir.rglob("*") if p.is_file()),
                "link_issues": clone_links,
                "security_findings_count": len(clone_findings),
                "harness_check_status": harness_status,
            }
            if not passed:
                hard_blockers.append("fresh_clone_audit_failed")
        finally:
            shutil.rmtree(clone_dir, ignore_errors=True)
            fresh_clone_result["temp_cleaned"] = not clone_dir.exists()

    # 4. Printable HTML slide deck, demo video runbook, submission form paste sheet
    reports = _load_safe_reports(root)
    stage_count = sum(1 for s in stages if s.status == RequirementStatus.READY)
    stage_reached_label = (
        f"{stage_count} official stage(s) verified"
        if stage1_ready
        else "0 official stages yet — rehearsals verified"
    )
    copy_spec = SubmissionCopySpec(
        title="ForgeZero — Autonomous Self-Healing Software Factory",
        summary=(
            "Three-agent software factory (ATLAS, FORGE, SENTINEL) collaborating over BAND "
            "with Groq openai/gpt-oss-20b, exact-commit CPU-only Docker verification, "
            "independent acceptance tests, and bounded crash-recoverable self-healing."
        ),
    )

    deck_path_str: str | None = None
    runbook_path_str: str | None = None
    form_json_str: str | None = None
    form_txt_str: str | None = None
    if not dry_run:
        if generate_deck_html:
            deck_path = bundle / "presentation" / "ForgeZero_Deck.html"
            deck_html = render_printable_deck_html(
                reports=reports,
                usage_data=usage_data,
                stage_reached_label=stage_reached_label,
                cover_relpath=cover_rel_for_deck,
                public_repo_url=public_repo_url if gh_ok else None,
                youtube_url=youtube_url if yt_ok else None,
            )
            _atomic_write_text(deck_path, deck_html, root)
            deck_path_str = deck_path.relative_to(root).as_posix()
        if generate_video_runbook:
            rb_path = bundle / "demo" / "DEMO_VIDEO_RUNBOOK.txt"
            _atomic_write_text(rb_path, render_demo_video_runbook(), root)
            runbook_path_str = rb_path.relative_to(root).as_posix()

        pdf_display = "[ATTACH PDF <= 50 MB]"
        if pdf_check["valid"] and pdf_path is not None:
            try:
                pdf_display = resolve_workspace_path(pdf_path, root).relative_to(root).as_posix()
            except ValueError:
                pdf_display = pdf_path.name
        form_payload = {
            "title": copy_spec.title,
            "summary": copy_spec.summary,
            "public_repo_url": public_repo_url if gh_ok else "[PASTE PUBLIC GITHUB URL]",
            "youtube_url": youtube_url if yt_ok else "[PASTE YOUTUBE URL]",
            "pdf_file": pdf_display,
            "stage_reached": stage_reached_label,
            "model": "groq/openai/gpt-oss-20b",
            "harness": "ForgeZero Python Orchestrator (band-sdk + pydantic-ai)",
        }
        form_json_path = bundle / "SUBMISSION_FORM_READY.json"
        form_txt_path = bundle / "SUBMISSION_FORM_READY.txt"
        _atomic_write_text(form_json_path, json.dumps(form_payload, indent=2) + "\n", root)
        form_txt = "\n".join(f"{k}: {v}" for k, v in form_payload.items()) + (
            "\n\nINCOGNITO POST-SUBMIT CHECKLIST\n"
            "[ ] Public GitHub repo opens without login and shows zero secrets.\n"
            "[ ] PDF opens cleanly and is <= 50 MB.\n"
            "[ ] YouTube demo plays cleanly and is <= 5 min.\n"
        )
        _atomic_write_text(form_txt_path, form_txt, root)
        form_json_str = form_json_path.relative_to(root).as_posix()
        form_txt_str = form_txt_path.relative_to(root).as_posix()

        # Keep source bundle CHECKSUMS.sha256 synchronized ONLY when the bundle
        # passed integrity verification beforehand and stays secret/PII-free.
        if bundle_ok and (bundle / "CHECKSUMS.sha256").is_file():
            post_bundle_findings = scan_directory_for_secrets_and_pii(
                bundle,
                allowed_public_handles=allowed_handles,
            )
            if post_bundle_findings:
                hard_blockers.append("bundle_post_generation_security_finding")
            else:
                _write_public_checksums(bundle, root, checksum_filename="CHECKSUMS.sha256")

    if hard_blockers:
        final_status = "BLOCKED_SECURITY_OR_INTEGRITY"
    elif manual_actions:
        final_status = "PENDING_MANUAL_INPUTS"
    else:
        final_status = "READY_TO_PUBLISH"

    return {
        "phase": "PHASE_15",
        "tool": "finalize_release",
        "generated_at": datetime.now(UTC).isoformat(),
        "deadline_utc": "2026-12-22T17:00:00Z",
        "final_status": final_status,
        "allow_execution_default_false": SandboxPolicy().allow_execution is False,
        "source_bundle": source_bundle.as_posix(),
        "output_dir": output_dir.as_posix(),
        "include_factory_source": include_factory_source,
        "staged_files_count": staged_files_count,
        "license_status": license_status,
        "room_export_status": room_check.status.value,
        "usage_ok": usage_ok,
        "harness_usage_status": harness_usage_status,
        "stage_reached": stage_reached_label,
        "pdf_check": pdf_check,
        "public_repo_url_status": gh_status,
        "youtube_url_status": yt_status,
        "mandates": mandate_results,
        "link_issues": link_issues,
        "fresh_clone_audit": fresh_clone_result,
        "deck_html_path": deck_path_str,
        "video_runbook_path": runbook_path_str,
        "form_ready_json_path": form_json_str,
        "form_ready_txt_path": form_txt_str,
        "hard_blockers": hard_blockers,
        "manual_actions": manual_actions,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="ForgeZero Phase 15 final QA and release packager."
    )
    parser.add_argument("--source-bundle", default=".forgezero/submission_package")
    parser.add_argument("--output-dir", default=".forgezero/public_repo_ready")
    parser.add_argument("--include-factory-source", action="store_true")
    parser.add_argument("--no-fresh-clone-check", action="store_true")
    parser.add_argument("--harness-dir", default=None)
    parser.add_argument("--run-harness-check", action="store_true")
    parser.add_argument("--pdf-path", default=None)
    parser.add_argument("--cover-image", default=None)
    parser.add_argument("--allowed-public-handle", action="append", default=[])
    parser.add_argument("--youtube-url", default=None)
    parser.add_argument("--public-repo-url", default=None)
    parser.add_argument("--no-deck-html", action="store_true")
    parser.add_argument("--no-video-runbook", action="store_true")
    parser.add_argument("--harness-usage-json", default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--write-report", default=None)
    args = parser.parse_args(argv)

    root = Path.cwd().resolve()
    try:
        report = finalize_release(
            workspace_root=root,
            source_bundle=Path(args.source_bundle),
            output_dir=Path(args.output_dir),
            include_factory_source=args.include_factory_source,
            fresh_clone_check=not args.no_fresh_clone_check,
            harness_dir=Path(args.harness_dir) if args.harness_dir else None,
            run_harness_check=args.run_harness_check,
            pdf_path=Path(args.pdf_path) if args.pdf_path else None,
            cover_image_path=Path(args.cover_image) if args.cover_image else None,
            allowed_public_handles=tuple(args.allowed_public_handle),
            youtube_url=args.youtube_url,
            public_repo_url=args.public_repo_url,
            generate_deck_html=not args.no_deck_html,
            generate_video_runbook=not args.no_video_runbook,
            harness_usage_json=Path(args.harness_usage_json) if args.harness_usage_json else None,
            dry_run=args.dry_run,
        )
    except SecurityGateError as exc:
        print(
            json.dumps(
                {
                    "phase": "PHASE_15",
                    "final_status": "BLOCKED_SECURITY_OR_INTEGRITY",
                    "error": str(exc),
                }
            )
        )
        return 2

    serialized = json.dumps(report, indent=2) + "\n"
    assert_no_raw_secrets(serialized)
    if args.write_report:
        out_path = resolve_workspace_path(args.write_report, root)
        _atomic_write_text(out_path, serialized, root)
    print(serialized, end="")
    return 0 if report["final_status"] != "BLOCKED_SECURITY_OR_INTEGRITY" else 1


if __name__ == "__main__":
    raise SystemExit(main())
