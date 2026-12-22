# ForgeZero — Phase 10: BAND Agent Cleanup, Zero-Echo Security Scan & Pre-Flight Lock

**Project:** ForgeZero — Autonomous Self-Healing Software Factory  
**Tagline:** Specify. Build. Verify. Ship.  
**Date:** 2026-12-22  
**Confirmed Deadline:** `2026-12-22T17:00:00Z` (**10:30 PM IST**)  
**Status:** **`PARTIALLY COMPLETE — PRE-FLIGHT LOCKED / 5 UNWANTED BAND AGENTS RETURNED HTTP 422 (USER ACTION REQUIRED)`**

| Gate | Verdict | Reason |
| :--- | :--- | :--- |
| **`phase11_readiness`** | **`GO`** | Local Python `3.13.18`, `uv.lock` (`55` pkgs), `.gitignore`, WSL2, and `SandboxPolicy().allow_execution=False` all `PASS`; `.env` has non-blocking BOM/key-casing warning. |
| **`phase13_live_rehearsal_readiness`** | **`NO_GO`** | Single blocker: `expected_3_remote_agents_got_8` (all 5 unwanted agents returned HTTP `422` because they have execution history; `--force-delete` is irreversible so it was not auto-run). **Docker (`linux 29.10.2`, `forgezero-sandbox:phase1`, `0` orphans) and Groq (`63/100` RPD remaining, `8000` TPM) are both live and healthy!** |

---

## 1. Critical Antigravity Skill Triage

### Read & Applied (High-Impact Essential Set Only)
| Skill | Concrete Control / Decision Driven |
| :--- | :--- |
| `python` | Strict Python 3.13 typing, stdlib-first additive CLIs, zero new PyPI dependencies (`uv.lock` untouched at `55` packages). |
| `api-integration` / `api-security-testing` | Inspected exact installed `band-sdk==9.3.1` (`AsyncHumanApiAgentsClient.delete_my_agent`), honored HTTP `422` safety semantics instead of blindly forcing irreversible deletion, and captured only allowlisted Groq `x-ratelimit-*` headers. |
| `security-audit` / `code-audit` / `sast-scanning` | Reused zero-echo `scripts/security/scan_security.py` across `263` working-tree files + `3` Git commits; verified `0` real secrets, `0` AST hits, `0` tracked credential files. |
| `stride-analysis-patterns` | Hard-blocked deletion of the 3 canonical `forgezero_*` names & UUIDs (`PROTECTED_NAMES` / `PROTECTED_UUIDS` + registry UUIDs), restricted deletion strictly to `ALLOWED_DELETE_NAMES`, and skipped unknown remote agents (`SKIPPED_UNKNOWN`). |
| `test-driven-development` | Added 8 focused unit tests in `tests/test_phase10_{band_cleanup,security_scan,preflight}.py` covering dry-run, hard blocks, probe pruning, zero-echo scanning, and fail-closed GO/NO-GO verdicts. |
| `documentation` | Kept `docs/PHASE_10.md` concise, repo-relative, zero-disclosure, and strictly aligned with live tool output. |

### Intentionally Excluded / Non-Essential for Phase 10
- **Excluded by scope (not needed here):** frontend/UI/UX, mobile, database, ML fine-tuning, cloud/K8s, marketing/SEO, PPTX/video, and game skills — irrelevant to BAND REST cleanup, secret scanning, and pre-flight verification.
- **Excluded by context budget (unread):** `secrets-management`, `container-security-hardening`, `verification-before-completion`, `python-testing-patterns`, `python-code-style`, `python-type-safety`, `python-anti-patterns`, `python-error-handling`, `python-resilience`, `threat-modeling-expert`, `security-compliance-compliance-check`, `git-advanced-workflows`, `error-handling-patterns`.

---

## 2. Architecture & Workflow Freeze Confirmation

- **Zero edits to `src/forgezero/`** were made in this Phase 10 pass.
- **Zero existing Phase 0–9 modules or tests were modified or deleted.**
- **100% additive deliverables:**
  - [scripts/band/cleanup_agents.py](../../scripts/band/cleanup_agents.py) (new)
  - [scripts/ops/preflight_phase10.py](../../scripts/ops/preflight_phase10.py) (new — reuses `scripts/ops/preflight_phase_a.py` helpers directly)
  - [scripts/security/scan_security.py](../../scripts/security/scan_security.py) (reused untouched from earlier hardening pass)
  - [tests/test_phase10_band_cleanup.py](../../tests/test_phase10_band_cleanup.py) (new)
  - [tests/test_phase10_security_scan.py](../../tests/test_phase10_security_scan.py) (new)
  - [tests/test_phase10_preflight.py](../../tests/test_phase10_preflight.py) (new)
  - [docs/PHASE_10.md](PHASE_10.md) (this file)
- `SandboxPolicy().allow_execution` remains `False` by default.
- Inference lock remains `groq` / `openai/gpt-oss-20b` / `https://api.groq.com`.

*(Note: prior working-tree edits from earlier Phase A–E passes remain intact and untouched in this pass.)*

---

## 3. BAND Cleanup Audit Table (`.forgezero/reports/phase10_band_cleanup.json`)

| Display Name | Handle | Agent ID | Classification | Result |
| :--- | :--- | :--- | :--- | :--- |
| `forgezero_atlas` | `forgezero-atlas` | `058108d8-1835-4069-90f9-f7a70c25d429` | Production keep | **`PROTECTED`** & **`AUTHENTICATED`** (`local_secret_present: true`) |
| `forgezero_forge` | `forgezero-forge` | `a23366c9-1134-4fef-a2e9-34601e17f681` | Production keep | **`PROTECTED`** & **`AUTHENTICATED`** (`local_secret_present: true`) |
| `forgezero_sentinel` | `forgezero-sentinel` | `5f6f36e1-23b9-4005-815c-68504ec1ed2a` | Production keep | **`PROTECTED`** & **`AUTHENTICATED`** (`local_secret_present: true`) |
| `forgezero_probe_sender` | `forgezero-probe-sender` | `71ae2063-0d3f-47a7-b606-61829a3845cf` | Diagnostic probe | `FAILED_HTTP_422_HAS_HISTORY` (local `.secret.json` pruned; remote needs `--force-delete` or UI) |
| `forgezero_probe_responder` | `forgezero-probe-responde` | `a2660cc6-17e3-4551-8f00-7a1f596953da` | Diagnostic probe | `FAILED_HTTP_422_HAS_HISTORY` (local `.secret.json` pruned; remote needs `--force-delete` or UI) |
| `ATLAS` | `atlas` | `ab83d48a-5db6-4a34-8161-b29c0e42d01f` | Legacy duplicate | `FAILED_HTTP_422_HAS_HISTORY` (needs `--force-delete` or UI) |
| `FORGE` | `forge` | `c2c4aed9-63e1-4a14-98da-8242a7a2e0a0` | Legacy duplicate | `FAILED_HTTP_422_HAS_HISTORY` (needs `--force-delete` or UI) |
| `SENTINEL` | `sentinel` | `7bd3630f-2452-4077-a704-04c82d9373c9` | Legacy duplicate | `FAILED_HTTP_422_HAS_HISTORY` (needs `--force-delete` or UI) |

- **Post-cleanup `total_remote_agents`:** `8` (`0` unknown, `0` room contamination warnings in `ForgeZero Factory` / `ForgeZero Rehearsal`).
- **Local probe cleanup note:** `forgezero_probe_sender.secret.json` and `forgezero_probe_responder.secret.json` were pruned cleanly (all 3 production secrets untouched). A bug in `prune_local_probe_credentials` expecting an `"agents"` wrapper in `registry.json` was fixed afterward so future `--prune-local-probes` runs also prune the 2 top-level `registry.json` keys.
- **Note on `referenced_locally: true` for legacy names:** `preflight_phase_a` matched defensive allowlists/blocklists (`ALLOWED_DELETE_NAMES` / `FORBIDDEN_AGENT_IDS`) in cleanup/submission scripts — zero active routing references exist.
- **Why `--force-delete` was NOT auto-run:** `band_rest`'s `delete_my_agent(force=True)` permanently wipes execution history (`"Use with caution - this is irreversible"`). Run it explicitly only after confirming you want history wiped for those 5 unwanted agents.

---

## 4. Zero-Echo Security & Git-History Scan (`.forgezero/reports/security_audit.json`)

- **Command:** `scripts/security/scan_security.py --mode all --json-report .forgezero/reports/security_audit.json`
- **Scope:** `263` working-tree files (`1` binary skipped, `0` large skipped) + `3` Git commits (`1,455,984` bytes, `truncated=0`).
- **Findings:** **`0` real secrets**, **`0` AST findings**, **`0` tracked credential files**.
- `52` total pattern hits (`32 CRITICAL`, `16 HIGH`, `4 MEDIUM` — zero raw secret strings echoed):
  - `48` synthetic test fixtures inside `tests/` (and commit `eacb4894ffb6`), including `1` new synthetic PEM header in `tests/test_phase10_security_scan.py:27`.
  - `2` regex definitions in `src/forgezero/submission/validator.py:113,116`.
  - `2` rule-pattern prose references in `docs/Antigravity/PHASE_B_HARDENING_SECURITY.md:45`.
- **Credential notice:** **`ROTATION REQUIRED (USER ACTION)`** for previously exposed `BAND_USER_API_KEY`.

---

## 5. Live Pre-Flight Findings (`.forgezero/reports/phase10_preflight.json`)

- **Local toolchain:** `PASS` — `Python 3.13.18` (`.venv`), `uv 0.13.5` (`lock_exit=0`, `55` pkgs), `git 2.56.1.windows.2`, WSL2 `Default Distribution: Ubuntu`, `.env`/`.forgezero/`/`.uv_cache/`/`.pytest_tmp/` gitignored, `tracked_credential_files: []`, `SandboxPolicy().allow_execution=False`.
- **`.env` & shadow-env check:** `WARN` — `592` bytes, `utf8_bom=True`, `CRLF`, `non_canonical_keys: ["GROQ_API_Key"]`, `duplicate_normalized_keys: []`, `process_env_names: []`, `user_env_shadow_names: []`, both keys `present=True, format_issue=None`, `.env.example` placeholders only (zero values printed).
- **Docker Desktop:** **`PASS`** — `linux 29.10.2`, `forgezero-sandbox:phase1` present, pinned base digest `168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7`, `pytest==9.2.0` & `ruff==0.17.7` match `uv.lock`, `orphan_containers: []`.
- **Groq live header probe:** **`PASS`** — `200 OK`, `362.5 ms`, `73` in / `16` out / `89` total tokens, `x-ratelimit-limit-tokens=8000` (`likely_free_tier_8k_tpm`), `x-ratelimit-remaining-tokens=7911`, `x-ratelimit-limit-requests=100`, **`x-ratelimit-remaining-requests=63`**, `x-ratelimit-reset-requests=8h38m24s` *(reset refreshed from yesterday's `4/100`!)*.
- **Workspace hackathon inputs inventory:** `harness_dir: MISSING`, `stage-1..4: MISSING`, `has_verified_band_desktop_room_json: false` (only SDK transcript `phase9_room_transcript.json` with `band_desktop_export: false`), root `LICENSE: PRESENT`, root `README.md: PRESENT`, `submission_package_dir: PRESENT` (draft `FACTORY.md` + `mandates/` inside gitignored `.forgezero/submission_package/`).
- **Prior reports note:** `phase1..8_live_verify.json` are `LIVE_VERIFIED`/`REPLY_VERIFIED`/`CONNECTED`; `phase9_rehearsal_report.json` (`reh-8d771daa`) is `FAILED` (`autonomous_clean: false`); `phase10_release_manifest.json` (`reh-live-10`) is historical `clean_room_status: PASSED`.

---

## 6. Validation Results (Latest Run)

- `uv lock --check`: exit `0` (`Resolved 55 packages in 1ms`)
- Python version: `Python 3.13.18`
- `ruff check src tests scripts`: `All checks passed!`
- `ruff format --check src tests scripts`: `134 files already formatted`
- `ruff check --select S --statistics src scripts`: `60` (`32 S101`, `11 S607`, `10 S603`, `4 S110`, `3 S108`)
- `ruff check --select S --statistics src tests scripts`: `1036` (`992 S101`, `22 S607`, `14 S603`, `4 S110`, `3 S108`, `1 S105`)
- `pytest -q -rs --basetemp=.pytest_tmp`: **`316 passed, 3 skipped in 64.99s`** (exit `0`)
  - Skipped: `tests/test_sandbox.py:103` (`WinError 1314`), `tests/test_sandbox.py:137` (NTFS junction), `tests/test_tools_workspace.py:80` (NTFS junction).

---

## 7. Prioritized Manual Actions Before Phase 11 / Live Runs

1. **Delete the 5 unwanted BAND agents** (choose one — irreversible history wipe for those 5 ONLY; the 3 canonical `forgezero_*` agents stay hard-protected):
   ```powershell
   $env:UV_CACHE_DIR = ".uv_cache"
   uv run --no-sync python scripts/band/cleanup_agents.py --confirm-delete --force-delete --prune-local-probes --dotenv .env --write-report .forgezero/reports/phase10_band_cleanup.json
   Remove-Item Env:GROQ_API_KEY -ErrorAction SilentlyContinue
   uv run --no-sync python scripts/ops/preflight_phase10.py --check-all-live --dotenv .env --prefer-dotenv --write-report .forgezero/reports/phase10_preflight.json
   ```
   *(Or delete `ATLAS`, `FORGE`, `SENTINEL`, `forgezero_probe_sender`, `forgezero_probe_responder` manually in BAND Desktop UI.)*
2. **Open BAND Desktop** to verify only the 3 `forgezero_*` seats appear and test exporting `room.json`.
3. **Confirm `BAND_USER_API_KEY` rotation** in BAND UI and optionally fix `.env` UTF-8 BOM / `GROQ_API_Key` casing locally.
4. **Confirm Groq tier headroom** (`63/100` RPD remaining, `8000` TPM free tier — upgrade if running multi-stage `Exposure`).
5. **Drop official `Exposure` specs + `harness/` into the workspace** before Phase 14.
