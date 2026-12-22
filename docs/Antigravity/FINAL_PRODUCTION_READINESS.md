# ForgeZero — Final Production Readiness Report

## 1. Top-Line Verdict

| Dimension | Honest Verdict | Evidence |
| --- | --- | --- |
| **Production Engineering & Hardening** | **`COMPLETE`** | `414 passed, 3 skipped`, `ruff check` clean, `141` files formatted, `S110: 0`, `S108: 0`, `real_secret_findings: 0`, live audited `Dockerfile` smoke `PASSED` |
| **Phase 9 Live Closure (`reh-live-19` / `reh-live-20`)** | **`PARTIALLY COMPLETE`** | `reh-live-19` exposed Groq HTTP 400 `tool_use_failed` truncation at `2048` tokens (root-caused & fixed). Clean retry `reh-live-20` ran **all 3 real agents end to end** (`7` transcript entries, `3` organic defects caught, `2` autonomous repair rounds, `0` interventions, `clean_shutdown: true`, `0` orphan containers, `3/3` SHA-256 manifest verified), stopping honestly at `REPAIR_EXHAUSTED` (not `HANDOVER_READY`). |
| **Official `Exposure` Challenge (Mode 2)** | **`PENDING_OFFICIAL_INPUTS`** | `harness/` and official `Exposure` stage specs are not yet in workspace (`run_official_challenge.py --dry-run`: `AWAITING_USER_AUTHORIZATION`). |
| **Public Submission Bundle** | **`PENDING_MANUAL_INPUTS`** | `.forgezero/submission_package/` (`18` files, `verified: true`, `CLEAN`) and `.forgezero/public_repo_ready/` (`8` files, `fresh_clone_audit.passed: true`, `CLEAN`). Remaining manual items: `LICENSE` holder wording, Mode 2 official run, BAND Desktop `room.json` export, PDF (`<= 50 MB`), YouTube demo (`<= 5:00`), zero-history push, form submit. |
| **Deadline / Target Wrap** | `2026-12-22T17:00:00Z` (**10:30 PM IST**) | Target publish wrap: **~9:30 PM IST** |
| **Hard Stop Respected** | **YES** | No `git push`, `git remote add`, `gh repo create`, uploads, remote BAND agent mutations, destructive Git rewrites, or form submissions were performed. |

---

## 2. Critical Antigravity Skill Triage

### Skills Read & Applied

| Skill | Concrete Impact on This Pass |
| --- | --- |
| `systematic-debugging` | Root-caused `reh-live-19`'s 4x `finish_reason="error"` (`input_tokens: 0`) inside installed `pydantic_ai/models/groq.py` lines 346–365 (Groq HTTP 400 `tool_use_failed` truncation at `max_output_tokens=2048`) and fixed `existing_list.get('files', [])` -> `'entries'`. |
| `test-driven-development` | Added focused regression tests covering `finish_reason="error"` / HTTP `408` retry, `audit_candidate_dockerfile`, all `21` reserved rooms, `LICENSE` placeholder detection, `harness_usage_json`, and categorized security-scan counts. |
| `architecture` | Preserved strict architecture & workflow freeze; kept all new options (`allow_audited_dockerfile`, `pricing_config`, `use_repo_map`, `tool_caps`, `harness_usage_json`) strictly additive and opt-in. |
| `security-audit`, `code-audit`, `sast-scanning`, `codebase-audit-pre-push` | Reduced `ruff check --select S src scripts` from `63` to `56` (`S110`: `4 -> 0`, `S108`: `3 -> 0`), identified the `2` skipped binary files as `.forgezero/releases/*.tar.gz`, verified `0` real secrets and `0` tracked ignored files. |
| `stride-analysis-patterns`, `threat-mitigation-mapping`, `ai-agent-security`, `ai-security-hardening`, `api-security-testing`, `python` | Applied earlier in this same session for `SEC-01`–`SEC-16` (see [SECURITY_AUDIT_HARDENING.md](../SECURITY_AUDIT_HARDENING.md)) and carried forward into `audit_candidate_dockerfile()` and Python 3.13 typing. |

### Skills Excluded
- **Unavailable due to `<skills>` context-budget limits (not read/claimed):** `python-resilience`, `error-handling-patterns`, `container-security-hardening`, `secrets-management`, `verification-before-completion`, `git-advanced-workflows`, `python-testing-patterns`, `python-code-style`, `python-type-safety`, `python-anti-patterns`, `python-error-handling`.
- **Irrelevant to local Python backend consolidation:** UI/UX, mobile, ML fine-tuning, cloud/K8s, marketing/SEO, PPTX/video, game, and platform-specific (`cloudflare`/`laravel`/`aws`) skills.

---

## 3. Architecture & Workflow Freeze Confirmation

- **Workflow preserved verbatim:** `OPERATOR -> ATLAS (plan/delegate) -> FORGE (implement/commit) -> SENTINEL (independent tests + exact-commit Docker snapshot verification) -> [DEFECT_REPORT -> FORGE repair -> SENTINEL re-verify + regressions] -> ATLAS (post-run audit -> HANDOVER_READY)`.
- **Locks verified intact:**
  - Canonical 3 remote BAND seats verified live (`only_three_remote_agents_verified: true`): `forgezero_atlas`, `forgezero_forge`, `forgezero_sentinel`.
  - Inference lock: `provider="groq"`, `model="openai/gpt-oss-20b"`, `api_base_url="https://api.groq.com"`.
  - `SandboxPolicy().allow_execution` defaults to `False`.
  - `TaskTracker.record_verification` restricted strictly to `AgentRole.SENTINEL`.
  - `uv.lock` untouched (`55` packages); zero new PyPI dependencies added.
  - `.env` API key note: user confirmed `.env` keys are already the latest (`.env` file contents were never opened, printed, or modified; BAND UI revocation was not independently audited by agent).

---

## 4. Defects Fixed, SAST Cleanup & Reconciled Contradictions

### A1–A5 Engineering Fixes
1. **A1 — Transient incomplete-response & HTTP `408` retry (`src/forgezero/inference/gateway.py`):**
   - `finish_reason == "error"` now raises `TransientInferenceError` (retried within `max_retries` and `RunBudgetTracker`, zero provider/model fallback), while `length`/`content_filter` still raise `ResponseValidationError` immediately.
   - Added HTTP `408` alongside `5xx` as retryable; `400` (non-`output_parse_failed`), `401`, `403` never retry.
2. **A2 — Opt-in Audited Candidate `Dockerfile` Support (`src/forgezero/verification/service_verifier.py`):**
   - Added `DockerfileAuditResult`, `audit_candidate_dockerfile()`, and opt-in `allow_audited_dockerfile: bool = False` (default `False` keeps existing fail-closed behavior!).
   - Rejects `--privileged`, `ADD http(s)://`, `curl|wget | sh`, secret `ENV`/`ARG`, `COPY .env`/keys, `/var/run/docker.sock`, `/etc/shadow`, disallowed base images, and root/unspecified final `USER`.
   - Builds with `docker build --pull=false`, runs `--network=none --cap-drop=ALL --security-opt=no-new-privileges:true --read-only`, probes loopback `127.0.0.1` (`<= 1.0s`), and cleans both container (`docker rm -f`) and image (`docker rmi -f`).
3. **A3 — Live Token-Survival & Pricing Wiring (`orchestrator.py`, `run_rehearsal.py`, `run_official_challenge.py`):**
   - Wired opt-in `pricing_config=GROQ_GPT_OSS_20B_ESTIMATE_PRICING`, `use_repo_map=True` (`build_repo_map(..., max_chars=4000)` on `ATLAS` planning & `FORGE` repair), `tool_caps=default_tpm_safe_tool_caps()`, and `tpm_limit=7200` across both runners.
   - Fixed `existing_list.get('files', [])` -> `'entries'` bug and raised `FORGE` compact single-turn `max_output_tokens` from `2048` to `4096` after diagnosing Groq's `tool_use_failed` wrapper in `pydantic_ai/models/groq.py`.
4. **A4 — SAST Cleanup & Categorized Scanner Output:**
   - Replaced all `4` `S110` (`try-except-pass`) blocks in `band/transport.py` and `band/provisioning.py` with `logger.debug(...)` (`type(exc).__name__` only, zero secrets!).
   - Annotated the `3` container-internal `/tmp` lines (`sandbox.py:250,265`, `service_verifier.py:527`) with `# noqa: S108`.
   - `ruff check --select S --statistics src scripts`: dropped from `63` to **`56`** (`32 S101`, `12 S607`, `12 S603`; `0 S110`, `0 S108`).
   - Added `real_secret_findings`, `synthetic_test_fixtures`, `scanner_rule_definitions`, `doc_pattern_references`, and `skipped_binaries_list` to `scripts/security/scan_security.py`.
   - **Identified the `2` skipped binary files:** `.forgezero/releases/p12-rel-smoke/p12-rel-smoke_app.tar.gz` (`185` bytes) and `.forgezero/releases/reh-live-10/reh-live-10_app.tar.gz` (`1,953` bytes).
5. **A5 — Submission, Room-Lock & `LICENSE` Contradictions Closed:**
   - Expanded `RESERVED_ROOM_NAMES` in `scripts/submission/run_official_challenge.py` to block **all prior rooms** (`ForgeZero Diagnostic`, `ForgeZero Factory`, `ForgeZero Rehearsal`, `ForgeZero readiness rehearsal 20261221`, `ForgeZero Rehearsal Phase D`, and `ForgeZero Rehearsal Live 02` through `20`).
   - Updated `scripts/submission/finalize_release.py` so parenthetical `verify copyright holder` / `to be confirmed` / `[COPYRIGHT HOLDER]` / `todo` notices in `LICENSE` honestly return `license_status: "MANUAL_REQUIRED"`.
   - Added opt-in `--harness-usage-json` validation on `finalize_release.py` (never fabricating harness usage output).
   - **Deleted top-level docs noted:** `docs/PHASE_0_PROJECT_FOUNDATION.md`–`docs/PHASE_11.md` remain `D` in `git status --short` (externally deleted prior to this pass; left untouched). `PHASE_11.md` contains `2` links pointing to those deleted files (`../PHASE_0_PROJECT_FOUNDATION.md`, `../PHASE_9.md`); `#L` anchors in `PHASE_A_PREFLIGHT.md` / `PHASE_B_HARDENING_SECURITY.md` are valid file links with GitHub-style line fragments.

### Reconciled Inventory of All Prior Rehearsal Runs on Disk (`21` total incl. `reh-live-19` & `reh-live-20`)

| Run ID | Room Name | Room UUID | Final State | Req / Tok |
| --- | --- | --- | --- | --- |
| `reh-8d771daa` | `ForgeZero readiness rehearsal 20261221` | `df207bdd-53bc-4f5a-921e-2a35e28196f0` | `FAILED` | `1 / 1984` |
| `reh-live-01` | `ForgeZero Rehearsal` | `d604b721-4065-437b-88bb-3945b10a9f16` | `EXECUTION_UNAVAILABLE` | `0 / None` |
| `reh-live-02` | `ForgeZero Rehearsal Live 02` | `d715b7c0-b513-4e8c-9467-a74a51b7bda5` | `EXECUTION_UNAVAILABLE` | `0 / None` |
| `reh-live-03` | `ForgeZero Rehearsal Live 03` | `87cd0b63-02b6-432f-99e7-9680c0e7029d` | `PARTIAL_OR_FAILED` | `1 / 1469` |
| `reh-live-04` | `ForgeZero Rehearsal Live 04` | `472f1c47-7782-4e65-aa6a-67fcd983928f` | `FAILED` | `5 / 3905` |
| `reh-live-05` | `ForgeZero Rehearsal Live 05` | `e30aef9a-63db-4889-8dd7-6845026d21fb` | `FAILED` | `2 / 3539` |
| `reh-live-06` | `ForgeZero Rehearsal Live 06` | `5b9b9e92-ae62-4539-9d8b-146ce89488bf` | `FAILED` | `6 / 1826` |
| `reh-live-07` | `ForgeZero Rehearsal Live 07` | `c5c8fc2b-18a0-4d9f-8e9b-f6f240d95c40` | `FAILED` | `2 / 1912` |
| `reh-live-08` | `ForgeZero Rehearsal Live 08` | `9b4996b6-6714-4a4e-9388-e1bb7701a9cc` | `FAILED` | `11 / 4474` |
| `reh-live-09` | `ForgeZero Rehearsal Live 09` | `37c282be-d52d-4dd4-ba54-a39dbd2f4ce7` | `REPAIR_EXHAUSTED` | `9 / 11397` |
| `reh-live-10` | `ForgeZero Rehearsal Live 10` | `c0252c1c-9b31-4efb-b2ad-1df9c34be448` | `FAILED` *(prior release manifest `PASSED`)* | `5 / 4192` |
| `reh-live-11` | `ForgeZero Rehearsal Live 11` | `e6005960-917b-43ac-8ce5-c184799ae141` | `FAILED` | `1 / None` |
| `reh-live-12` | `ForgeZero Rehearsal Live 12` | `2f9e59aa-5449-4826-9fbb-eba7a916a148` | `FAILED` | `6 / 7936` |
| `reh-live-13` | `ForgeZero Rehearsal Live 13` | `89d2f699-c6dc-45ea-bc37-d88586eb8b38` | `FAILED` | `3 / 6624` |
| `reh-live-14` | `ForgeZero Rehearsal Live 14` | `d1002775-64c2-492e-9d50-4eefec57e991` | `FAILED` | `6 / 9600` |
| `reh-live-15` | `ForgeZero Rehearsal Live 15` | `56d04578-1266-4c08-a811-1424713caedd` | `FAILED` | `5 / 7206` |
| `reh-live-16` | `ForgeZero Rehearsal Live 16` | `48db2121-c72b-4b5d-946e-f1546e7b3f97` | `FAILED` | `4 / 10488` |
| `reh-live-17` | `ForgeZero Rehearsal Live 17` | `210dd474-6a0e-4827-bc47-c266e1c374b8` | `TIMED_OUT` | `0 / None` |
| `reh-live-18` | `ForgeZero Rehearsal Live 18` | `60fe1a59-514a-4367-9696-9b8be0f72fa2` | `FAILED` | `2 / 1466` |
| `reh-live-19` | `ForgeZero Rehearsal Live 19` | `6f4c72da-c59b-47af-bf54-f91f3f4b31a9` | `FAILED` (`tool_use_failed` @ 2048) | `6 / 4128` |
| `reh-live-20` | `ForgeZero Rehearsal Live 20` | `e346e064-eff6-4d33-904f-f01ba4142f2d` | `REPAIR_EXHAUSTED` (full 3-agent loop) | `6 / 12333` |

*(Historical release proof on disk: `phase10_release_manifest.json` — `reh-live-10`, commit `0b7a552964bbe8848b4f1ec1d7888cfdd55575a2`, `clean_room_status: "PASSED"`, `reproducible_double_build_match: true`, `archive_sha256: c90e2f648e088a1e35a4f4dc5c68515f394000db3b9d7b3a6295d79660f4f391`.)*

---

## 5. Live Proofs (`reh-live-19`, `reh-live-20` & Audited `Dockerfile` Smoke)

### `reh-live-19` (First Run After A1–A5)
- **Room:** `ForgeZero Rehearsal Live 19` (`6f4c72da-c59b-47af-bf54-f91f3f4b31a9`)
- **Result:** `FAILED` (`autonomous_clean: false`, `interventions: 0`, `clean_shutdown: true`, `85.714s`)
- **Usage:** `ATLAS` `2/2` (`2409` in / `1719` out = `4128` tok); `FORGE` `4` req (`0/0` tok, `finish_reason="error"` x4 -> root-caused to Groq HTTP 400 `tool_use_failed` at `max_output_tokens=2048`).
- **Pricing Proof:** `estimated_list_price_usd: 0.000696375`, `actual_billed_usd: null`.
- **Integrity:** Manifest `3/3` SHA-256 valid, `band_desktop_export: false`, `scan_security.py`: `CLEAN` (`0` findings).

### `reh-live-20` (Clean Retry After `max_output_tokens=4096` + `'entries'` Fix)
- **Room:** `ForgeZero Rehearsal Live 20` (`e346e064-eff6-4d33-904f-f01ba4142f2d`)
- **Result:** `REPAIR_EXHAUSTED` (`autonomous_clean: false`, `interventions: 0`, `clean_shutdown: true`, `322.718s`, `0` orphan Docker containers)
- **Full 3-Agent Live Trace (`7` transcript entries):**
  `OPERATOR -> ATLAS (TASK_ASSIGNMENT) -> FORGE (IMPLEMENTATION_SUBMISSION) -> SENTINEL (DEFECT_REPORT) -> FORGE (REPAIR_SUBMISSION) -> SENTINEL (DEFECT_REPORT) -> FORGE (REPAIR_SUBMISSION)`
- **Usage:**
  - `ATLAS`: `1/1` req (`988` in / `1029` out = `2017` tok, `usage_complete: true`)
  - `FORGE`: `4` req (`3` succeeded, `1` failed `output_parse_failed` recovered cleanly; `2829` in / `4887` out = `7716` tok, `usage_complete: false`)
  - `SENTINEL`: `1/1` req (`920` in / `1680` out = `2600` tok, `usage_complete: true`)
  - **Total measured:** `6` requests (`5` succeeded), `4737` in / `7596` out = `12,333` tokens (`usage_complete: false` -> `submission_package/usage.json` honestly records `total_tokens: null`, `estimated_list_price_usd: null`, `actual_billed_usd: null`).
- **Commits & Deliverable:** `T-001` `VERIFIED` (`92cfe3f47767f4d65a9bdef7a0a9aab4e677f4af`); final `T-002` candidate commit `0a2a8bee5d10ad1a4f004351bc165bc45bfca251`; `git status --porcelain` clean (`.gitkeep`, `ledger.py`).
- **Organic QA:** `SENTINEL` caught `3` organic defects and drove `2` bounded autonomous repair rounds.
- **Integrity:** Manifest `3/3` SHA-256 verified (`bad=[]`), `band_desktop_export: false`, `scan_security.py`: `CLEAN` (`0` findings) across `phase9_reh-live-20`, `.forgezero/logs`, and deliverable repo.
- **Clean-room release packager:** Not run on `reh-live-20` because it ended at `REPAIR_EXHAUSTED` rather than `HANDOVER_READY`.

### Live Audited Candidate `Dockerfile` Smoke (`.forgezero/reports/final_service_dockerfile_smoke.json`)
- **Audit:** `passed: true`, pinned `python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7`, `final_user: "65532:65532"`, `issues: []`, `warnings: []`.
- **Result:** **`PASSED`**, `approved: true`, `cleanup_ok: true`, `leftover_containers: []`.
- **Probes (`--network=none`, `127.0.0.1`):**
  - `/health`: `200`, `min=0.299ms`, `max=8.54ms`, `p95=8.54ms`, `latency_ok: true`.
  - `/`: `200`, `min=0.382ms`, `max=9.007ms`, `p95=9.007ms`, `latency_ok: true`, `html_ok: true`.

---

## 6. Final Validation Outputs

| Command | Exit | Result |
| --- | --- | --- |
| `uv lock --check` | `0` | `Resolved 55 packages in 1ms` |
| `uv run --no-sync python --version` | `0` | `Python 3.13.18` |
| `uv run --no-sync ruff check src tests scripts` | `0` | `All checks passed!` |
| `uv run --no-sync ruff format --check src tests scripts` | `0` | `141 files already formatted` |
| `uv run --no-sync ruff check --select S --statistics src scripts` | `0` | `56` (`32 S101`, `12 S607`, `12 S603`; `0 S110`, `0 S108`) |
| `git ls-files -c -i --exclude-standard` | `0` | Empty (`0` tracked ignored files) |
| `preflight_phase10.py --check-all-live --dotenv .env --prefer-dotenv` | `0` | `GO` (`only_three_remote_agents_verified: true`, Docker `linux 29.10.2`, `66` Groq RPD at pre-flight, `0` orphans, `0` env shadows; `.env` `utf8_bom=true` & `non_canonical_keys: ["GROQ_API_Key"]` noted) |
| `scan_security.py --mode all --allowed-public-handle "@sakthixenium"` | `1` (synthetic `tests/` hits) | **`real_secret_findings: 0`**, `rotation_banner: null`, `synthetic_test_fixtures: 48`, `scanner_rule_definitions: 2`, `doc_pattern_references: 2`, `2` skipped binaries confirmed as `.forgezero/releases/*.tar.gz` |
| `prepare_submission.py --verify-bundle --fresh-clone-check` | `0` | `verified: true`, `issues: []`, `files_verified: 18`, `security_findings_count: 0`, `harness_check_status: "SKIPPED_NO_HARNESS"` |
| `finalize_release.py --allowed-public-handle "@sakthixenium"` | `0` | `final_status: "PENDING_MANUAL_INPUTS"`, `license_status: "MANUAL_REQUIRED"`, `fresh_clone_audit.passed: true`, `temp_cleaned: true`, `files_verified: 8`, `link_issues: []`, `hard_blockers: []` |
| `scan_security.py --target .forgezero/submission_package` & `public_repo_ready` | `0` | Both `CLEAN`, `real_secret_findings: 0`, `total_findings: 0` |
| `run_official_challenge.py --dry-run` | `0` | `AWAITING_USER_AUTHORIZATION` |
| `uv run --no-sync pytest -q -rs --basetemp=.pytest_tmp` | `0` | **`414 passed, 3 skipped in 78.61s (0:01:18)`** |

**Exact skipped tests (`3`):** `tests/test_sandbox.py:103` (`WinError 1314` symlink privilege), `tests/test_sandbox.py:137` (NTFS junction), `tests/test_tools_workspace.py:80` (NTFS junction). *(WSL2 `Ubuntu` v2 is available on the host if you wish to run symlink tests inside Linux.)*

---

## 7. Exact Remaining Manual Steps Before 10:30 PM IST (Target ~9:30 PM IST)

1. **Optional cleanup:** Update line 3 of [LICENSE](../../LICENSE) with the final legal/team copyright holder name (and optionally save `.env` as UTF-8 without BOM and canonicalize `GROQ_API_Key` -> `GROQ_API_KEY`).
2. **Place official `Exposure` inputs & run Mode 2** (once specs + `harness/` exist in the workspace):
   ```powershell
   $env:UV_CACHE_DIR = ".uv_cache"
   uv run --no-sync python scripts/submission/run_official_challenge.py `
     --confirm-official-challenge `
     --spec-dir <official_specs_dir> `
     --harness-dir <harness_dir> `
     --harness-cmd python -m harness run --track <TRACK> `
     --fresh-room-name "ForgeZero Official Exposure Run" `
     --result-repo-dir .forgezero\official_repo `
     --dotenv .env --prefer-dotenv
   ```
3. **Export genuine `room.json` from BAND Desktop** (never substitute SDK transcript) and capture real `python -m harness usage` JSON if produced, then re-stage Mode 3:
   ```powershell
   $env:UV_CACHE_DIR = ".uv_cache"
   uv run --no-sync python scripts/submission/prepare_submission.py --stage-bundle `
     --room-json <path_to_desktop_room.json> --confirm-desktop-export `
     --official-stages-dir <official_stages_dir> `
     --use-groq-list-pricing --fresh-clone-check `
     --allowed-public-handle "<your_handle>" `
     --write-report .forgezero/reports/phase14_readiness.json
   ```
4. **Export PDF (`<= 50 MB`):** Open `.forgezero/submission_package/presentation/ForgeZero_Deck.html` in Chromium -> Print -> Save as PDF (Landscape, Background graphics ON, Margins: None), and validate:
   ```powershell
   $env:UV_CACHE_DIR = ".uv_cache"
   uv run --no-sync python scripts/submission/finalize_release.py `
     --pdf-path .forgezero/submission_package/presentation/ForgeZero_Deck.pdf `
     --harness-usage-json <optional_real_harness_usage.json> `
     --public-repo-url "https://github.com/<org>/<repo>" `
     --youtube-url "https://youtu.be/<id>" `
     --allowed-public-handle "<your_handle>" `
     --write-report .forgezero/reports/phase15_final_qa.json
   ```
5. **Record & upload demo video (`<= 5:00`):** Follow `.forgezero/submission_package/demo/DEMO_VIDEO_RUNBOOK.txt` (complete privacy checklist; confirm only the 3 canonical `forgezero_*` seats appear in BAND).
6. **Clean zero-history public GitHub push (manual only):**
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
7. **Incognito verify & submit form:** Open GitHub repo, PDF (`<= 50 MB`), and YouTube (`<= 5:00`) incognito; paste fields from `.forgezero/submission_package/SUBMISSION_FORM_READY.txt` and submit before **10:30 PM IST**.

*(Related docs: [SECURITY_AUDIT_HARDENING.md](../SECURITY_AUDIT_HARDENING.md), [PHASE_15.md](PHASE_15.md), [PHASE_14.md](PHASE_14.md), [PHASE_13.md](PHASE_13.md), [PHASE_12.md](PHASE_12.md), [PHASE_10.md](PHASE_10.md).)*
