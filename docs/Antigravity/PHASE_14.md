# ForgeZero — Phase 14: Official Exposure Challenge Runner, Fair-Play Audit & Submission Staging

**Project:** ForgeZero — Autonomous Self-Healing Software Factory  
**Tagline:** Specify. Build. Verify. Ship.  
**Date:** 2026-12-22  
**Mode Executed:** **Mode 1 ONLY** (audit Phases 0–13, refresh submission bundle in gitignored `.forgezero/submission_package/`, verify checksums + fresh-clone + zero-echo secret scan)  
**Confirmed Deadline:** `2026-12-22T17:00:00Z` (**10:30 PM IST**)  
**Status:** **`PARTIALLY COMPLETE — MODE 1 STAGING READY / AWAITING USER AUTHORIZATION`**  
*(Zero official `Exposure` runs, zero `git push`/`gh`/uploads, zero video uploads, zero form submissions executed.)*

> **Docs Note:** Saved under `docs/Antigravity/PHASE_14.md` per your standing rule for Phases 10–15.

---

## 1. Critical Antigravity Skill Triage

### Read & Applied (High-Impact Essential Set)
| Skill | Concrete Control / Decision Driven |
| :--- | :--- |
| `python` | Strict Python 3.13 typing, stdlib-first helpers, zero new PyPI deps (`uv.lock` preserved at `55` packages). |
| `architecture` | Preserved Phases 0–13 workflow and contracts untouched; minimal additive updates strictly inside `src/forgezero/submission/` and `scripts/submission/`. |
| `security-audit` / `sast-scanning` / `codebase-audit-pre-push` | Verified `scan_security.py` returns **`CLEAN` (`0` findings)** on `.forgezero/submission_package/`; blocked credential-looking filenames, private paths, and raw usernames. |
| `stride-analysis-patterns` / `threat-mitigation-mapping` | Added `forgezero rehearsal live 17` and `forgezero rehearsal live 18` to `RESERVED_ROOM_NAMES`; enforced `FORBIDDEN_AGENT_IDS`, Desktop-only `room.json` provenance, and PNG/JPEG/WEBP magic-byte cover checks. |
| `test-driven-development` | Full regression suite verified green (`326 passed, 3 skipped`). |
| `documentation` | Saved cleanly under `docs/Antigravity/PHASE_14.md` with repo-relative links only and zero local paths/usernames/secrets. |

### Intentionally Excluded
- **Excluded by scope:** UI/UX, mobile, database, ML fine-tuning, cloud/K8s, marketing/SEO, PPTX/video, and game skills.
- **Excluded by context budget (unread):** `secrets-management`, `container-security-hardening`, `verification-before-completion`, `python-testing-patterns`, `python-code-style`, `python-type-safety`, `python-anti-patterns`, `python-error-handling`, `python-resilience`, `threat-modeling-expert`, `security-compliance-compliance-check`, `git-advanced-workflows`, `error-handling-patterns`.

---

## 2. Architecture & Workflow Freeze Confirmation

- Core workflow preserved verbatim: `OPERATOR -> ATLAS -> FORGE -> SENTINEL -> [DEFECT_REPORT -> FORGE repair -> SENTINEL re-verify + regressions] -> ATLAS (HANDOVER_READY)`.
- Canonical identities (`forgezero_atlas`, `forgezero_forge`, `forgezero_sentinel`), `ROLE_PERMISSIONS`, `HandoffEnvelope` (`coordination_only=True` default), `SENTINEL`-only `TaskTracker.record_verification`, Groq `openai/gpt-oss-20b` lock, and `SandboxPolicy().allow_execution=False` default are all intact.
- Minimal additive updates in this pass:
  - [scripts/submission/run_official_challenge.py](../../scripts/submission/run_official_challenge.py): added `"forgezero rehearsal live 17"` and `"forgezero rehearsal live 18"` to `RESERVED_ROOM_NAMES` (`9` total blocked).
  - [src/forgezero/submission/packager.py](../../src/forgezero/submission/packager.py): included `phase10_band_cleanup.json`, `phase10_preflight.json`, `phase12_doctor.json`, `phase12_service_smoke.json`, and `phase12_release_smoke.json` in `FACTORY.md`'s evidence table.

---

## 3. Actual Phases 0–13 Readiness Audit Table

| Phase | Evidence | Recorded Status |
| :--- | :--- | :--- |
| Phases 1–8 | `.forgezero/reports/phase{1..8}_live_verify.json`, `phase4_connections.json` | `LIVE_VERIFIED` / `REPLY_VERIFIED` / `CONNECTED` |
| Phase 9 | `.forgezero/reports/phase9_reh-live-01`..`18`, `phase9_reh-8d771daa` | `PARTIALLY COMPLETE` (none reached `HANDOVER_READY` + `autonomous_clean=true`) |
| Phase 10 | `.forgezero/reports/phase10_band_cleanup.json`, `phase10_preflight.json`, `security_audit.json` | **`GO`** (`8 -> 3` canonical agents remaining, Docker `linux 29.10.2`, Groq `66/100` RPD, `0` real secrets) |
| Phase 11 | [PHASE_11.md](PHASE_11.md) | **`COMPLETE`** (AST repo-map, truncation caps, TPM pacer, UUID routing, negative refusals) |
| Phase 12 | `.forgezero/reports/phase12_{doctor,service_smoke,release_smoke}.json` | **`COMPLETE`** (`ServiceContainerVerifier` `PASSED` `p95=17.167ms`/`16.015ms`, double-build SHA-256 match, `EXE002` bind-mount note) |
| Phase 13 | [PHASE_13.md](PHASE_13.md), `.forgezero/reports/phase9_reh-live-18/` | **`PARTIALLY COMPLETE`** (real BAND `@[[<uuid>]]` echo fix verified live; `reh-live-18` stopped cleanly on Groq incomplete response; `3/3` manifest hashes OK) |
| **Phase 14** | **`.forgezero/reports/phase14_readiness.json`** | **`MODE 1 STAGING READY`** (`overall_ready_to_submit: false`) |

---

## 4. Fair-Play Mandate Audit (`.forgezero/submission_package/mandates/`)

| Role | `Harness:` | `Model:` | Leaks | SHA-256 | Result |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `ATLAS` | `true` | `true` | `[]` | `fab8bd584099e0eaf8af864acd83b01237b4e6e0040e087f614a8001db576e91` | `PASS` |
| `FORGE` | `true` | `true` | `[]` | `5c3cf6185d9a3744ed320d341072bd49669724de11a3cae0342c7c3fec202def` | `PASS` |
| `SENTINEL` | `true` | `true` | `[]` | `06f71dfece31114d82766b5f1f8cd6fb137d67daacae39a8aeae8ef6b0a12d6a` | `PASS` |

---

## 5. Staged Bundle Summary (`.forgezero/submission_package/`)

- **14 files staged (gitignored):** `CHECKSUMS.sha256`, `FACTORY.md`, `LICENSE`, `README.md`, `ROOM_EXPORT_REQUIRED.txt`, `STAGE_OUTPUTS_REQUIRED.txt`, `SUBMISSION_COPY.json`, `SUBMISSION_READINESS.json`, `demo/DEMO_VIDEO_SCRIPT.txt`, `mandates/atlas.md`, `mandates/forge.md`, `mandates/sentinel.md`, `presentation/PRESENTATION_OUTLINE.txt`, `usage.json`.
- **`prepare_submission.py --stage-bundle --fresh-clone-check --write-report .forgezero/reports/phase14_readiness.json`:** `deadline_utc: "2026-12-22T17:00:00Z"`, `overall_ready_to_submit: false`, `mandates_all_passed: true`, `room_export_status: "MISSING"`, `stage_1_status: "MISSING"`, `cover_image_staged: false`, `security_findings_count: 0`, `fresh_clone_passed: true`, `allow_execution_default_false: true`.
- **`prepare_submission.py --verify-bundle --fresh-clone-check`:** **`verified: true, issues: []`** (`files_verified: 14`, `security_findings_count: 0`, `harness_check_status: "SKIPPED_NO_HARNESS"`).
- **`run_official_challenge.py --dry-run`:** **`status: "AWAITING_USER_AUTHORIZATION"`**.
- **`scan_security.py --mode working-tree --target .forgezero/submission_package`:** **`status: "CLEAN"`** (`files_scanned: 14`, `total_findings: 0`).
- **Why `overall_ready_to_submit` is `false`:** official `stage-1/`+ outputs (`MISSING`), genuine BAND Desktop `room.json` (`MISSING` — SDK transcripts rejected), `usage.json` (`UNVERIFIED` non-official rehearsal data), `presentation_pdf` (`MANUAL_REQUIRED`), `demo_video_url` (`MANUAL_REQUIRED`), and `organizer_eligibility` (`UNVERIFIED`).

---

## 6. Validation Outputs

- `uv lock --check`: exit `0` (`Resolved 55 packages in 1ms`)
- Python: `Python 3.13.18`
- `ruff check src tests scripts`: `All checks passed!`
- `ruff format --check src tests scripts`: `138 files already formatted`
- `ruff check --select S --statistics src scripts`: `62` (`32 S101`, `12 S607`, `11 S603`, `4 S110`, `3 S108`)
- `pytest -q -rs --basetemp=.pytest_tmp`: **`326 passed, 3 skipped in 84.53s`** (exit `0`; skipped: `tests/test_sandbox.py:103`, `tests/test_sandbox.py:137`, `tests/test_tools_workspace.py:80`).

---

## 7. Open Reminders & Mode 2 / Mode 3 / Phase 15 Checklist

- **`BAND_USER_API_KEY`:** `ROTATION REQUIRED (USER ACTION)` (unverified in BAND UI).
- **Root [LICENSE](../../LICENSE):** verify `[COPYRIGHT HOLDER]` before public push.
- **Organizer eligibility (`UNVERIFIED`):** custom `band-sdk` vs native BAND Desktop seats; `room.json` export compatibility; Groq `openai/gpt-oss-20b` track/Small-Model cap; offline scope; containerization scope; permitted scaffolding/mandates; exact final submission form fields/URL/deadline (`2026-12-22T17:00:00Z` / **10:30 PM IST**).

### Mode 2 — Official `Exposure` Run (after specs + `harness/` are inside workspace and authorized)
```powershell
$env:UV_CACHE_DIR = ".uv_cache"
Remove-Item Env:GROQ_API_KEY -ErrorAction SilentlyContinue
uv run --no-sync python scripts/submission/run_official_challenge.py `
  --confirm-official-challenge `
  --confirm-band-key-replaced `
  --run-id official-2026 `
  --spec-dir <workspace-relative-specs-dir> `
  --fresh-room-name "ForgeZero Official Exposure 2026" `
  --result-repo-dir <new-empty-workspace-dir> `
  --dotenv .env `
  --prefer-dotenv `
  --harness-cmd python -m harness run --track exposure
```

### Mode 3 — Final Bundle Seal (after BAND Desktop `room.json` export)
```powershell
$env:UV_CACHE_DIR = ".uv_cache"
uv run --no-sync python scripts/submission/prepare_submission.py `
  --stage-bundle `
  --fresh-clone-check `
  --room-json <path-to-band-desktop-room.json> `
  --confirm-desktop-export `
  --official-stages-dir .forgezero/official_run/official-2026/stages `
  --official-usage-report <path-to-official-usage.json> `
  --allowed-public-handle "@sakthixenium" `
  --write-report .forgezero/reports/phase14_readiness.json
uv run --no-sync python scripts/submission/prepare_submission.py --verify-bundle --fresh-clone-check --allowed-public-handle "@sakthixenium"
```

### Phase 15 Launch Checklist
1. Place official `Exposure` specs + `harness/` in workspace, confirm `BAND_USER_API_KEY` rotation, run Mode 2 + `harness check`.
2. Export genuine `room.json` directly from **BAND Desktop** and seal via Mode 3 (add `--cover-image`, `--confirm-pdf-ready`, `--confirm-video-url-ready` when actually ready).
3. Render PDF (`<= 50 MB`) from `presentation/PRESENTATION_OUTLINE.txt` and record/upload YouTube video (`<= 5 min` showing active BAND room with only the 3 `forgezero_*` agents).
4. Review `.forgezero/submission_package/` manually, push public GitHub repo, and submit form before **10:30 PM IST (17:00 UTC)**.
