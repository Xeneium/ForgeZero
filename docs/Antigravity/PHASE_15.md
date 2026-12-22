# ForgeZero — Phase 15: Final QA, Clean Public-Repo Release, Demo Media Kit & Submission Readiness

## 1. Honest Final Status

| Field | Value |
| --- | --- |
| **Phase 15 Verdict** | **`PENDING_MANUAL_INPUTS`** (from `.forgezero/reports/phase15_final_qa.json`) |
| **Hard Blockers** | `[]` (zero security, checksum, link, or fresh-clone failures) |
| **Generated At** | `2026-12-22T08:51:17.497773+00:00` |
| **Hackathon Deadline** | `2026-12-22T17:00:00Z` (**Tue, Dec 22, 2026 — 10:30 PM IST**) |
| **Target Wrap Time** | **~9:30 PM IST** (60-minute safety buffer) |
| **External Actions Performed** | **NONE** — no `git push`, `git remote add`, `gh repo create`, uploads, official `Exposure` execution, remote BAND changes, or form submissions |
| **Network / Sandbox Mode** | 100% local & offline (no `BypassSandbox`, no `.env` reads/writes) |

> **Why `PENDING_MANUAL_INPUTS` and not `READY_TO_PUBLISH`:** ForgeZero does **not** fabricate submission artifacts. Official `Exposure` stage outputs (`stage-1/`+), a genuine BAND Desktop `room.json` export, the user-exported PDF (`<= 50 MB`), the public GitHub URL, and the YouTube demo URL (`<= 5 min`) are not yet present in the workspace.

### Open Manual Blockers & Confirmations Before Publishing

1. **BAND API key rotation:** Confirm previously exposed `BAND_USER_API_KEY` was revoked and replaced in BAND and `.env` (`ROTATION REQUIRED — USER ACTION`).
2. **Root `LICENSE` copyright holder:** [LICENSE](../../LICENSE) line 3 currently reads `Copyright (c) 2026 ForgeZero Contributors (verify copyright holder name before publishing)`. Confirm or replace with the intended legal name/team name before pushing publicly. *(Note: `finalize_release.py` reports `license_status: "READY"` because the literal `[COPYRIGHT HOLDER]` bracket token is absent; this doc flags the parenthetical reminder explicitly.)*
3. **Official `Exposure` specs & `harness/`:** Not yet placed in the workspace (`harness_check_status: "SKIPPED_NO_HARNESS"`). Mode 2 official run remains pending.
4. **Genuine BAND Desktop `room.json`:** Not yet supplied (`room_export_status: "MISSING"`). SDK transcripts are stamped `band_desktop_export: false` and are rejected as substitutes.
5. **Presentation PDF & Demo Video:** Export PDF (`<= 50 MB`) from `.forgezero/submission_package/presentation/ForgeZero_Deck.html` and record/upload `<= 5 min` video using `.forgezero/submission_package/demo/DEMO_VIDEO_RUNBOOK.txt`.
6. **Public GitHub Push & Form Submit:** Push clean zero-history `.forgezero/public_repo_ready/`, paste URLs into the submission form, verify incognito, and submit.
7. **Organizer Eligibility Notes:** `7` unresolved Phase 0 eligibility questions remain recorded as `UNVERIFIED` inside `.forgezero/reports/phase14_readiness.json`.

---

## 2. Critical Skill Triage

### Skills Read & Applied (Relevant to Phase 15 & Earlier Hardening Passes)

| Skill | Concrete Impact on Phase 15 |
| --- | --- |
| `python` | Clean Python 3.13 CLI typing, stdlib-only `finalize_release.py` helpers, `shell=False` allowlisted subprocess call, `from __future__ import annotations`. |
| `understand-project-yylo` | Audited actual disk reports, `submission/` packager contract, and `test_main_cli.py` integration before finalizing. |
| `code-audit` | Caught checksum drift between `finalize_release.py` and `verify_submission_bundle()`, plus the absolute `pdf_file` path leak fixed during verification. |
| `security-audit` | Enforced fail-closed `SecurityGateError`, zero-echo secret/PII scans on `.forgezero/public_repo_ready/` and `.forgezero/submission_package/`, and PDF header/EOF/pattern checks. |
| `codebase-audit-pre-push` | Isolated zero-history `.forgezero/public_repo_ready/` staging allowlist so private Git history, `.env`, caches, and internal drafts cannot leak on push. |
| `stride-analysis-patterns` / `threat-mitigation-mapping` | Mapped spoofing/tampering/disclosure threats to sorted SHA-256 manifests (`PUBLIC_CHECKSUMS.sha256` & `CHECKSUMS.sha256`), URL host allowlists, and `band_desktop_export` provenance checks. |
| `test-driven-development` / `systematic-debugging` | Added focused tests in `tests/test_phase15_finalize.py`, diagnosed both real failures from pytest output cleanly, and re-verified the full suite. |
| `architecture` | Preserved strict additive boundary: all Phase 15 code lives in `scripts/submission/finalize_release.py` and `tests/test_phase15_finalize.py` with zero `src/forgezero/` edits. |
| `documentation` | Structured this report strictly from verified disk outputs using repo-relative links only. |

### Skills Budget-Excluded or Not Loaded for Phase 15

- `secrets-management`, `container-security-hardening`, `verification-before-completion`, `python-testing-patterns`, `python-code-style`, `python-type-safety`, `python-anti-patterns`, `python-error-handling`, `python-resilience`, `threat-modeling-expert`, `security-compliance-compliance-check`, `git-advanced-workflows`, `error-handling-patterns` (excluded due to context-budget limits or non-essential for local offline release QA).

---

## 3. Architecture & Workflow Freeze Verification

- **`src/forgezero/` modifications in Phase 15:** **Zero.** All Phase 15 additions live strictly in:
  - `scripts/submission/finalize_release.py`
  - `tests/test_phase15_finalize.py`
  - `docs/Antigravity/PHASE_15.md`
  - Gitignored runtime outputs under `.forgezero/public_repo_ready/`, `.forgezero/submission_package/`, and `.forgezero/reports/phase15_final_qa.json`.
- **Workflow preserved verbatim:** `OPERATOR -> ATLAS (plan/delegate) -> FORGE (implement/commit) -> SENTINEL (independent tests + exact-commit Docker snapshot verification) -> [DEFECT_REPORT -> FORGE repair -> SENTINEL re-verify + regressions] -> ATLAS (post-run audit -> HANDOVER_READY)`.
- **Safety lock:** `SandboxPolicy().allow_execution` defaults to `False` (`allow_execution_default_false: true` verified in `phase15_final_qa.json` and `test_static_no_push_upload_and_sandbox_default_false`).
- **Canonical remote BAND seats (from Phase 10 cleanup):** Strictly `3` production seats (`forgezero_atlas`, `forgezero_forge`, `forgezero_sentinel`); all `5` legacy/probe identities deleted in Phase 10.
- **Inference lock:** `groq / openai/gpt-oss-20b` at `https://api.groq.com` (`uv.lock` untouched — `55` packages).
- **Bugs caught & fixed during Phase 15 verification:**
  1. **Bundle checksum drift:** Writing the 4 generated artifacts inside `.forgezero/submission_package/` caused `verify_submission_bundle()` (`tests/test_main_cli.py`) to report `unlisted:*`. Fixed by refreshing `CHECKSUMS.sha256` inside `finalize_release.py` **only** when the source bundle passed integrity checks beforehand and post-generation scanning returns zero findings.
  2. **Absolute `pdf_file` path leak:** Passing a valid `--pdf-path` wrote an absolute local Windows path into `SUBMISSION_FORM_READY.{json,txt}`, caught immediately by the post-generation security scan in `test_ready_to_publish_flips_only_when_all_hard_inputs_present`. Fixed to emit a workspace-relative POSIX path (or bare filename if outside workspace).

---

## 4. Phases 0–15 Milestone Table (Verified On-Disk Reports)

| Phase | Artifact / Doc | On-Disk Report Evidence | Status |
| --- | --- | --- | --- |
| Phase 0 | Project foundation | `pyproject.toml`, `uv.lock` (`55` pkgs), Git | Complete (`docs/PHASE_0..11.md` show `D` in working tree from external deletion; not touched) |
| Phase 1 | Sandbox & Groq probe | `.forgezero/reports/phase1_live_verify.json` | `LIVE_VERIFIED` (`phase1_groq_probe.json`: `BLOCKED`, historical) |
| Phase 2 | BAND transport / Groq | `.forgezero/reports/phase2_live_verify.json` | `LIVE_VERIFIED` (`current_groq_probe.json`: `BLOCKED`, historical) |
| Phase 3 | Probe messaging | `.forgezero/reports/phase3_live_verify.json` | `REPLY_VERIFIED` |
| Phase 4 | Connections & handoffs | `.forgezero/reports/phase4_connections.json`, `phase4_live_verify.json` | `CONNECTED` / `LIVE_VERIFIED` |
| Phase 5 | Tools & git ops | `.forgezero/reports/phase5_live_verify.json` | `LIVE_VERIFIED` |
| Phase 6 | Planning & DAG | `.forgezero/reports/phase6_live_verify.json` | `offline_smoke: PASS`, `live_groq_plan: LIVE_VERIFIED` |
| Phase 7 | Independent QA | `.forgezero/reports/phase7_live_verify.json` | `LIVE_VERIFIED` |
| Phase 8 | Bounded self-healing | `.forgezero/reports/phase8_live_verify.json` | `LIVE_VERIFIED` |
| Phase 9 | Live E2E rehearsal (`reh-live-18`) | `.forgezero/reports/phase9_rehearsal_report.json`, `phase9_usage.json`, `phase9_manifest.json` | `FAILED` (transient Groq incomplete response on req 2; `clean_shutdown: true`, `autonomous_clean: false`, `3/3` manifest hashes valid) — **not yet closed live** |
| Phase A | Pre-flight audit | [PHASE_A_PREFLIGHT.md](PHASE_A_PREFLIGHT.md), `.forgezero/reports/phase_a_preflight.json` | `phase_a_automated_status: BLOCKED` (Docker was down then), `phase_b_readiness: GO_WITH_WARNINGS` |
| Phase B | Hardening & security scan | [PHASE_B_HARDENING_SECURITY.md](PHASE_B_HARDENING_SECURITY.md), `.forgezero/reports/security_audit.json` | Complete; `0` real secrets (see Section 5 breakdown) |
| Phase 10 | BAND cleanup & pre-flight | [PHASE_10.md](PHASE_10.md), `phase10_band_cleanup.json`, `phase10_preflight.json` | `8 -> 3` canonical seats (`only_three_canonical_remain: true`), `phase11_readiness: GO`, `phase13_live_rehearsal_readiness: GO` (`66/100` Groq RPD remaining at probe time) |
| Phase 11 | Repo-map, caps & TPM pacer | [PHASE_11.md](PHASE_11.md), `phase11_readiness.json` | Complete (additive modules & tests) |
| Phase 12 | Service verifier, observability & packager | [PHASE_12.md](PHASE_12.md), `phase12_doctor.json`, `phase12_service_smoke.json`, `phase12_release_smoke.json` | Doctor `PASS_WITH_WARNINGS`; service smoke `PASSED` (`approved: true`, `cleanup_ok: true`); release double-build `reproducible_double_build_match: true`, `integrity_verified: true`, `pytest_ok: true`, `ruff_ok: false` (NTFS bind-mount `EXE002` only) |
| Phase 13 | Live rehearsal fix & proof | [PHASE_13.md](PHASE_13.md), `phase9_reh-live-17` & `phase9_reh-live-18` | `PARTIALLY COMPLETE` (`@[[uuid]]` echo-prefix fix verified live in `reh-live-18`; stopped on transient Groq error) |
| Phase 14 | Mode 1 submission staging | [PHASE_14.md](PHASE_14.md), `phase14_readiness.json` | Mode 1 ready; `overall_ready_to_submit: false`, `fresh_clone_audit.passed: true`, `7` unresolved eligibility questions |
| Phase 15 | Final QA & public-repo staging | [PHASE_15.md](PHASE_15.md), `phase15_final_qa.json` | **`PENDING_MANUAL_INPUTS`** (`hard_blockers: []`, zero-history staging & fresh-clone verified) |

---

## 5. Final QA Audit Results

### Clean Zero-History Public-Repo Staging (`.forgezero/public_repo_ready/`)

- **Files staged (`8` total = `7` payload + `PUBLIC_CHECKSUMS.sha256`):**
  - `FACTORY.md`
  - `LICENSE`
  - `PUBLIC_CHECKSUMS.sha256`
  - `README.md`
  - `usage.json`
  - `mandates/atlas.md`
  - `mandates/forge.md`
  - `mandates/sentinel.md`
- **Excluded cleanly:** `.git/`, `.env`, `.forgezero/`, caches, internal drafts (`ROOM_EXPORT_REQUIRED.txt`, `STAGE_OUTPUTS_REQUIRED.txt`, `SUBMISSION_READINESS.json`, `CHECKSUMS.sha256`), and factory source (`--include-factory-source` defaults to `false`).
- **Isolated fresh-clone audit (`phase15_final_qa.json`):** `performed: true`, `passed: true`, `temp_cleaned: true`, `files_verified: 8`, `link_issues: []`, `security_findings_count: 0`, `harness_check_status: "SKIPPED_NOT_REQUESTED"`.

### Source Bundle & Generated Media Kit (`.forgezero/submission_package/`)

- `prepare_submission.py --verify-bundle --fresh-clone-check`: **`verified: true`, `issues: []`, `files_verified: 18`, `security_findings_count: 0`, `harness_check_status: "SKIPPED_NO_HARNESS"`**.
- **Generated Phase 15 artifacts:**
  - `.forgezero/submission_package/presentation/ForgeZero_Deck.html` — self-contained, zero-CDN, landscape-printable 7-slide HTML deck populated strictly from verified local reports.
  - `.forgezero/submission_package/demo/DEMO_VIDEO_RUNBOOK.txt` — timestamped `<= 5:00` recording runbook and screen-privacy checklist.
  - `.forgezero/submission_package/SUBMISSION_FORM_READY.json` and `SUBMISSION_FORM_READY.txt` — validated paste sheet with explicit `[PASTE PUBLIC GITHUB URL]`, `[PASTE YOUTUBE URL]`, and `[ATTACH PDF <= 50 MB]` slots (zero fabricated URLs).
- **Mandates (`ATLAS`, `FORGE`, `SENTINEL`):** All 3 have `has_harness_header: true`, `has_model_header: true`, `leaked_terms_found: []`, `passed: true`.
  - `mandates/atlas.md`: `fab8bd584099e0eaf8af864acd83b01237b4e6e0040e087f614a8001db576e91`
  - `mandates/forge.md`: `5c3cf6185d9a3744ed320d341072bd49669724de11a3cae0342c7c3fec202def`
  - `mandates/sentinel.md`: `06f71dfece31114d82766b5f1f8cd6fb137d67daacae39a8aeae8ef6b0a12d6a`
- **Provenance & Honesty Checks:**
  - `room.json` provenance: `room_export_status: "MISSING"` (SDK transcript `phase9_room_transcript.json` has `band_desktop_export: false`, `export_source: "band-sdk-transcript"` — rejected as substitute).
  - `usage.json`: `usage_ok: true` (sourced strictly from real `reh-live-18` telemetry: `2` requests, `973` input / `493` output = `1466` total tokens, `72.113s`, `estimated_cost_usd: null`).
  - Official stages: `0 official stages yet — rehearsals verified`.
  - Presentation PDF: `status: "MISSING_MANUAL_EXPORT"`, `valid: false`, `size_bytes: 0`.
  - Relative Markdown links: `link_issues: []` (zero broken local links, zero `file:///` paths).

### Security Scan Breakdown

| Target | Mode | Status | Details |
| --- | --- | --- | --- |
| `.forgezero/public_repo_ready` | `working-tree` | **`CLEAN`** | `8` files scanned, `0` findings |
| `.forgezero/submission_package` | `working-tree` | **`CLEAN`** | `18` files scanned, `0` findings |
| Full workspace + Git history (`security_audit.json`) | `all` | `FINDINGS_BLOCKED` (synthetic/doc matches only) | `286` files (`2` binary skipped) + `3` commits (`1,455,984` diff bytes): `52` total (`32 CRITICAL`, `16 HIGH`, `4 MEDIUM`, `0 LOW`). Breakdown: `tests/` working tree = `17 CRITICAL / 8 HIGH`; `tests/` Git history (`eacb4894ffb6`) = `15 CRITICAL / 8 HIGH` (all synthetic fixtures); `src/forgezero/submission/validator.py` L113 & L116 = `2 MEDIUM` (regex rule definitions); `docs/Antigravity/PHASE_B_HARDENING_SECURITY.md` L45 = `2 MEDIUM` (doc references). **`0` real secrets, `0` tracked credential files.** |

---

## 6. Exact Validation Outputs

| Command | Result |
| --- | --- |
| `uv lock --check` | Exit `0` (`Resolved 55 packages in 1ms`) |
| `uv run --no-sync python --version` | `Python 3.13.18` |
| `uv run --no-sync ruff check src tests scripts` | Exit `0` (`All checks passed!`) |
| `uv run --no-sync ruff format --check src tests scripts` | Exit `0` (`140 files already formatted`) |
| `uv run --no-sync ruff check --select S --statistics src scripts` | `63` total (`32 S101`, `12 S607`, `12 S603`, `4 S110`, `3 S108`; `+1 S603` from allowlisted `shell=False` harness hook in `finalize_release.py`) |
| `finalize_release.py --allowed-public-handle ... --write-report .forgezero/reports/phase15_final_qa.json` | Exit `0` (`final_status: "PENDING_MANUAL_INPUTS"`, `hard_blockers: []`) |
| `prepare_submission.py --verify-bundle --fresh-clone-check` | Exit `0` (`verified: true`, `issues: []`, `files_verified: 18`, `security_findings_count: 0`) |
| `scan_security.py --mode working-tree --target .forgezero/public_repo_ready` | Exit `0` (`CLEAN`, `8` files, `0` findings) |
| `scan_security.py --mode working-tree --target .forgezero/submission_package` | Exit `0` (`CLEAN`, `18` files, `0` findings) |
| `uv run --no-sync pytest -q -rs --basetemp=.pytest_tmp` | Exit `0` — **`331 passed, 3 skipped in 67.33s (0:01:07)`** |

**Exact skipped tests (`3`):**
1. `tests/test_sandbox.py:103` — OS permissions prevent symlink creation (`WinError 1314`).
2. `tests/test_sandbox.py:137` — Unable to create NTFS junction in this environment.
3. `tests/test_tools_workspace.py:80` — Unable to create NTFS junction in this environment.

**`git status --short` summary:**
- Top-level `docs/PHASE_0_PROJECT_FOUNDATION.md` through `docs/PHASE_11.md` show `D` (deleted externally prior to Phase 15; untouched).
- New untracked directories/files include `docs/Antigravity/`, `scripts/band/cleanup_agents.py`, `scripts/ops/preflight_phase10.py`, `scripts/ops/preflight_phase_a.py`, `scripts/security/`, `scripts/submission/finalize_release.py`, `src/forgezero/tools/repo_map.py`, and Phase 10–15 tests (`tests/test_phase15_finalize.py`, etc.).

---

## 7. Manual Publish & Submit Runbook (Target ~9:30 PM IST / Cutoff 10:30 PM IST)

> Do **not** run any step below until you have personally confirmed `BAND_USER_API_KEY` rotation and `LICENSE` copyright holder wording.

### Step 1 — Close Remaining Blockers (Official Run & BAND Export)
1. Confirm `BAND_USER_API_KEY` rotation in BAND UI and `.env`.
2. Confirm/replace the copyright holder line in [LICENSE](../../LICENSE).
3. Place official `Exposure` stage specs and `harness/` inside workspace (if running Mode 2), then execute the authorized clean-run challenge via `scripts/submission/run_official_challenge.py`.
4. Export genuine `room.json` directly from **BAND Desktop** (do not substitute an SDK transcript), and re-stage Mode 3 via `scripts/submission/prepare_submission.py --stage-bundle --room-json <path> --confirm-desktop-export --official-stages-dir <path> --allowed-public-handle "<your_handle>"`.

### Step 2 — Export & Verify Presentation PDF (`<= 50 MB`)
1. Open `.forgezero/submission_package/presentation/ForgeZero_Deck.html` in a Chromium browser.
2. Print → **Save as PDF** (Landscape, Background graphics ON, Margins: None). Save as `.forgezero/submission_package/presentation/ForgeZero_Deck.pdf` (do not commit `.forgezero/`).
3. Validate the exported PDF locally:
   ```powershell
   $env:UV_CACHE_DIR = ".uv_cache"
   uv run --no-sync python scripts/submission/finalize_release.py `
     --pdf-path .forgezero/submission_package/presentation/ForgeZero_Deck.pdf `
     --allowed-public-handle "<your_handle>" `
     --write-report .forgezero/reports/phase15_final_qa.json
   ```

### Step 3 — Record & Upload Demo Video (`<= 5:00`)
1. Follow `.forgezero/submission_package/demo/DEMO_VIDEO_RUNBOOK.txt` (complete the pre-record privacy checklist first: close `.env`, clear terminal history, mute notifications, confirm only the 3 canonical `forgezero_*` seats appear in BAND).
2. Upload to YouTube as Public or Unlisted (`<= 5:00`) and copy the URL.

### Step 4 — Clean Zero-History Public GitHub Push (Manual Only)
1. Create an empty public GitHub repo in the browser (do **not** initialize with README/LICENSE).
2. Re-run `finalize_release.py` with `--pdf-path`, `--public-repo-url`, and `--youtube-url` (plus `--run-harness-check --harness-dir <dir>` if `harness/` is present) and confirm `final_status == "READY_TO_PUBLISH"` and `fresh_clone_audit.passed == true`.
3. Push **only** the sanitized zero-history staging folder (so private local commit history never leaves this machine):
   ```powershell
   Set-Location .forgezero\public_repo_ready
   git init -b main
   git add .
   git status
   git commit -m "Release ForgeZero submission bundle"
   git remote add origin https://github.com/<org>/<repo>.git
   git push -u origin main
   Set-Location ..\..
   ```

### Step 5 — Incognito Verification & Form Submission
1. Open the public GitHub repo in an **incognito window**: verify zero secrets, zero credential files, intact README/FACTORY/LICENSE/mandates/usage/room/stages.
2. Verify the YouTube video plays cleanly (`<= 5 min`) and PDF opens cleanly (`<= 50 MB`).
3. Paste fields from `.forgezero/submission_package/SUBMISSION_FORM_READY.txt` into the official submission form and submit before **10:30 PM IST**.
