# ForgeZero — Phase B: Core Hardening, Rate Limits, UUID `@mention` Routing, Security Scan & Doc Reconciliation

**Project:** ForgeZero — Autonomous Self-Healing Software Factory  
**Tagline:** Specify. Build. Verify. Ship.  
**Date:** 2026-12-21  
**Mode:** Skill discovery, zero-echo secret/history scan, SAST, surgical hardening, regression tests, doc reconciliation, and re-scan  
**Security Verdict:** **`HARDENED — RESIDUAL RISKS DOCUMENTED`**  
**Historical Exposure Reminder:** **`ROTATION REQUIRED (USER ACTION)`** — confirm previously exposed `BAND_USER_API_KEY` from earlier project history was revoked and replaced in BAND and `.env`.  
**Remote Mutations / Pushes / History Rewrites:** `0`  
**Saved Under:** `docs/Antigravity/PHASE_B_HARDENING_SECURITY.md` (per user instruction to save Phase A–E under `docs/Antigravity/`)

---

## 1. Executive Summary & Scope Scanned

- **Working-tree & non-secret `.forgezero/` scan ([scan_security.py](../../scripts/security/scan_security.py)):** `257` text files scanned (`1` binary skipped, `0` oversized skipped) across `src/`, `tests/`, `scripts/`, `docker/`, `docs/`, root configs, `.env.example`, `LICENSE`, `.forgezero/reports/`, `.forgezero/logs/`, `.forgezero/releases/`, and `.forgezero/submission_package/`. `.env`, `.venv/`, `.uv_cache/`, `.pytest_tmp/`, and `.forgezero/band/secrets/` contents were excluded from reading (checked untracked/ignored only).
- **Git history scan:** `3` commits (`c98fdfc`, `eacb489`, `3beb01e`), `1,455,984` diff bytes scanned (`truncated=0`), `0` credential files tracked or committed in history.
- **Confirmed real secrets in working tree or Git history:** **`0` (`CONFIRMED CLEAN (SCANNED SCOPE)`)** — all flagged items were verified as either regex definitions in [validator.py](../../src/forgezero/submission/validator.py#L90-L93), benign diagnostic challenge token (`FZ-PROBE` in `docs/PHASE_3.md:187`), or synthetic test fixtures inside `tests/*.py`.
- **Blind spots (honest residual limits):** Binary files, obfuscated/encoded secrets, external SaaS retention (Groq/BAND), Windows NTFS ACL inheritance, TOCTOU filesystem races, and offline vulnerability advisory DBs (`pip-audit` / `bandit` not installed locally). Never claim "zero vulnerabilities" or "100% secure."

---

## 2. Skills Discovered, Read, Applied, and Excluded

### Read & Applied (Phase B additions + prior session skills)

| Skill | Concrete Phase B Impact |
| :--- | :--- |
| `sast-scanning` | Guided `ruff check --select S`, AST SAST checks (`eval`/`exec`/`compile`, `pickle`/`marshal`, `yaml.load`, `shell=True`, `verify=False`, dynamic SQL), and external tool inventory (`gitleaks` found; `bandit`/`pip-audit` absent). |
| `codebase-audit-pre-push` | Guided junk/credential filename scan across `git ls-files` and `.forgezero/submission_package/`, `.gitignore` verification, `.env.example` check, and MIT `LICENSE` check. |
| `ai-security-hardening` / `ai-agent-security` | Drove `pytest` flag allowlisting inside the container boundary, UUID-anchored `@mention` routing against legacy duplicate spoofing, and prompt-injection/untrusted-output residual-risk notes. |
| `code-review-sensei` | Prioritized minimal surgical fixes (`Security > Correctness > Design`) and avoided rewriting already-implemented modules (`budget.py`, `git_ops.py` tar checks, `planner.py`, `repair/`). |
| `python` / `architecture` / `stride-analysis-patterns` / `threat-mitigation-mapping` / `test-driven-development` / `systematic-debugging` / `documentation` | Applied from this session: Python 3.13 stdlib scanner, shared `is_uuid_anchored_mention()` helper, zero-echo redaction, targeted regression tests, and concise doc reconciliation. |

### Relevant Excluded Due to Context-Budget Limits (not read)

`secrets-management`, `container-security-hardening`, `verification-before-completion`, `python-testing-patterns`, `python-code-style`, `python-type-safety`, `python-anti-patterns`, `python-error-handling`, `python-resilience`, `threat-modeling-expert`, `security-compliance-compliance-check`, `git-advanced-workflows`, `error-handling-patterns`.

---

## 3. Secret Scan & Supply-Chain Summary

| Tool / Check | Scope | Result | Notes |
| :--- | :--- | :--- | :--- |
| `scripts/security/scan_security.py --mode all` | `257` files + `3` Git commits (`1.46 MB`) + AST SAST | `48` total hits (`2` non-test, `46` synthetic `tests/` + history commit `eacb4894ffb6`) | **Non-test (`2`):** `src/forgezero/submission/validator.py:90,93` (regex definitions blocking `C:/Users/` and `file:///C:/`). **`0` real secrets**, **`0` AST SAST hits**, **`0` tracked credential files**. |
| `gitleaks detect --source . --redact --no-banner` | `2` commits (`1.39 MB`, `400 ms`) | `4` `generic-api-key` hits (`exit 1`) | All `4` verified benign without echoing values: `docs/PHASE_3.md:187` (`FZ-PROBE` diagnostic token), `tests/test_groq_config.py:97` (synthetic `gsk_`), `tests/test_band_credentials.py:76,124` (synthetic `band_`). |
| `ruff check --select S src tests scripts` | All Python files | `909` total (`52` in `src/`+`scripts/`, `857` in `tests/`) | `src/`+`scripts/`: `31` `S101` (`assert`), `14` `S603`/`S607` (trusted static CLI argv), `4` `S110` (WS/cleanup teardown), `3` `S108` (Docker container `/tmp` path). Zero `eval`/`exec`/`pickle`/`yaml.load`/`verify=False`. |
| `# noqa: S` suppression audit | `src/`, `scripts/` | `2` total | `transport.py:112` & `gateway.py:97` — both `S311` (`random.uniform(0.0, 0.25)` for non-cryptographic retry jitter). |
| `bandit` / `pip-audit` | Advisory / Python SAST | `MANUAL VERIFICATION REQUIRED` | Not installed in environment (no PyPI installs performed in Phase B). |
| Supply chain (`pyproject.toml`, `uv.lock`, [Dockerfile](../../docker/sandbox/Dockerfile)) | `55` locked packages | `PASS` (static) | `uv.lock` preserved untouched (`uv lock --check` exit `0`). Base image pinned to `python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7`; `pytest==9.2.0` and `ruff==0.17.7` match `uv.lock`. Note `band-sdk[pydantic-ai]` extra unchanged. |

*(Report artifact: `.forgezero/reports/security_audit.json`, gitignored, strictly zero-echo.)*

---

## 4. Vulnerability & Hardening Table

| ID | Severity | CWE | Component | Issue / Gap | Fix Applied | Verification Status |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `FZ-B1` | `MEDIUM` | `CWE-22` / `CWE-41` | [paths.py](../../src/forgezero/paths.py), [workspace.py](../../src/forgezero/tools/workspace.py) | Missing checks for CR/LF control bytes, UNC prefixes (`\\`/`//`), NTFS ADS (`:`), trailing dots/spaces (`.env.`, `.env `), and Windows reserved device names (`CON`, `PRN`, `AUX`, `NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`). | Added control-char & UNC checks in `_check_no_nul_bytes()`; hardened `is_blocked_relative_path()` for case-insensitive secrets, trailing dots/spaces, ADS, device names, and UNC paths. | `FIXED & UNIT TESTED` ([test_tools_workspace.py](../../tests/test_tools_workspace.py)) |
| `FZ-B2` | `HIGH` | `CWE-78` / `CWE-59` | [git_ops.py](../../src/forgezero/tools/git_ops.py) | `_run_git()` and `git archive` did not neutralize untrusted `.git/config`, hooks, `fsmonitor`, `file://` protocol, or symlink checkout. | Added `GIT_CONFIG_NOSYSTEM=1`, `GIT_TERMINAL_PROMPT=0` to `_scrubbed_git_env()` and `-c core.hooksPath=<os.devnull>`, `-c core.fsmonitor=false`, `-c protocol.file.allow=never`, `-c core.symlinks=false` via `_safe_git_config_args()`. | `FIXED & UNIT TESTED` ([test_tools_git.py](../../tests/test_tools_git.py)) |
| `FZ-B3` | `HIGH` | `CWE-88` | [sandbox.py](../../src/forgezero/sandbox.py) | `_build_operation_argv()` passed arbitrary `pytest` flags through to container execution (allowing `-c`, `-p`, `--override-ini`, `--rootdir`, `--basetemp`). | Added `_validate_pytest_args()` blocking unsafe flags and restricting `-o` to `pythonpath=`/`cache_dir=` while preserving `SentinelVerifier`'s trusted `-o pythonpath=.`. | `FIXED & UNIT TESTED` ([test_sandbox.py](../../tests/test_sandbox.py)) |
| `FZ-B4` | `HIGH` | `CWE-290` / `CWE-20` | [events.py](../../src/forgezero/band/events.py), [handoffs.py](../../src/forgezero/agents/handoffs.py), [runtime.py](../../src/forgezero/agents/runtime.py), [orchestrator.py](../../src/forgezero/rehearsal/orchestrator.py) | Outbound handoffs emitted bare `@{name}` without `@[[agent_id]]`, and inbound guards accepted bare names even if a message explicitly targeted another UUID (e.g., legacy `ATLAS`/`FORGE`/`SENTINEL`). | Added shared `is_uuid_anchored_mention()` (if any explicit UUID exists, strictly requires `self_agent_id`; drops legacy UUIDs even when display text matches; adds word-boundary check for plain-text fallback). Added optional `recipient_agent_id` to `render_band_message()` and wired it in `runtime.py` and `orchestrator.py`. | `FIXED & UNIT TESTED` ([test_mention_uuid_routing.py](../../tests/test_mention_uuid_routing.py)) |
| `FZ-B5` | `INFO` | `CWE-522` | [scan_security.py](../../scripts/security/scan_security.py) | No reusable repo-wide zero-echo secret/history/AST scanner existed. | Created stdlib-only zero-echo CLI (`--mode working-tree\|git-history\|all`, `--json-report`, `--fail-on`, opt-in-disabled `--install-hook`). | `IMPLEMENTED` & `UNIT TESTED` ([test_security_scan.py](../../tests/test_security_scan.py)) |
| `FZ-B6` | `INFO` | — | Pre-existing Phase B items verified on disk | Tar-slip/size/mode normalization (`0o644` vs `#!` `0o755`), TPM sliding 60s window & `TpmTierProfile`, opt-in `PricingConfig` (`actual_billed_usd=None`), `max_tasks` in `AtlasPlanner`, `ignore_exe002`, `dirty_working_tree`, `verify_sandbox.py` `ARG BASE_IMAGE=` digest check, and `CredentialStore` atomic cleanup. | Verified intact without rewriting working modules; regression suite green. | `UNIT TESTED` |

### Residual / Accepted Risks (`MITIGATED (RESIDUAL RISK)` / `ACCEPTED RISK`)

- **Local credential storage (`plaintext_legacy`):** All 5 `.forgezero/band/secrets/*.secret.json` files remain `plaintext_legacy` (flagged in Phase A); Windows NTFS ACLs inherit directory permissions. Explicit DPAPI migration (`CredentialStore.migrate_agent_credential(..., confirm_migrate=True)`) deferred for user confirmation.
- **Container & host boundary:** Docker Desktop daemon access is privileged; Windows Docker Desktop NTFS bind mounts synthesize `0777` mode bits inside Linux `/workspace` (`ignore_exe002=True` only on Windows; default remains `False`). `pytest` executes task-supplied `conftest.py` inside the CPU-only, network-disabled, read-only-root container.
- **Filesystem TOCTOU & prompt injection:** Python path validation does not substitute for OS isolation against concurrent filesystem races. LLM inputs/defect excerpts remain untrusted data; pattern-based redaction cannot guarantee detection of unknown secret formats or confidential prose.
- **Previously exposed key:** `BAND_USER_API_KEY` rotation remains `ROTATION REQUIRED (USER ACTION)`.

---

## 5. `PHASE_0`–`PHASE_9` Doc Reconciliations & Root `LICENSE`

- Root MIT [LICENSE](../../LICENSE) verified present (contains placeholder note `(verify copyright holder name before publishing)` — confirm before public push).
- Reconciled in place with concise Phase B notes (historical test snapshots preserved honestly):
  - `docs/PHASE_0_PROJECT_FOUNDATION.md`, `docs/PHASE_2.md` (added direct Probe 4 token breakdown: `429` in / `105` out / `534` total / `0.981s`), `docs/PHASE_3.md`, `docs/PHASE_4.md`, `docs/PHASE_7.md` (corrected `17` -> `15` test count typo + Phase B note), `docs/PHASE_8.md`, `docs/PHASE_9.md`.
- `docs/Antigravity/PHASE_A_PREFLIGHT.md` left untouched. Only `docs/Antigravity/PHASE_B_HARDENING_SECURITY.md` was added for Phase B.

---

## 6. Post-Fix Validation Results

- `uv lock --check`: `Resolved 55 packages in 1ms` (exit `0`; `uv.lock` unchanged)
- `uv run --no-sync python --version`: `Python 3.13.18` (exit `0`)
- `uv run --no-sync ruff check src tests scripts`: `All checks passed!` (exit `0`)
- `uv run --no-sync ruff format --check src tests scripts`: `129 files already formatted` (exit `0`)
- `uv run --no-sync pytest -q -rs --basetemp=.pytest_tmp`: **`301 passed, 3 skipped in 61.23s`** (exit `0`; baseline `264` -> Phase A `272` -> Phase B `301`).
  - Skipped (Windows OS/junction limits):
    1. `tests/test_sandbox.py:103` (`WinError 1314` symlink privilege)
    2. `tests/test_sandbox.py:137` (NTFS junction)
    3. `tests/test_tools_workspace.py:80` (NTFS junction)
- `uv run --no-sync python scripts/security/scan_security.py --mode all --json-report .forgezero/reports/security_audit.json`: `257` files + `3` commits scanned, `NON_TEST=2` (regex defs in `validator.py`), `0` real secrets, `0` AST SAST hits, `0` tracked credential files.

---

## 7. Prioritized Manual User Actions Before Phase C

1. **`ROTATION REQUIRED (USER ACTION)`:** Confirm previously exposed `BAND_USER_API_KEY` was revoked and replaced in BAND and `.env`.
2. **Start Docker Desktop** (Linux containers) before Phase C (`reh-live-02`).
3. **Decide Groq Tier:** Free Plan (`8,000` TPM / `100` RPD) showed only **`4` requests remaining** in Phase A — upgrade to Developer pay-as-you-go or wait for reset.
4. **Optional advisory/SAST scans** (outside sandbox, without touching `uv.lock`):
   ```powershell
   uvx pip-audit --local
   uvx bandit -r src/forgezero -ll
   gitleaks detect --source . --redact --no-banner
   ```
5. **Confirm MIT `LICENSE` copyright holder name** and manually retire the 3 legacy duplicate agents (`ATLAS`, `FORGE`, `SENTINEL`) in BAND UI.
6. **Optional:** Migrate the 5 `plaintext_legacy` agent secret files to Windows DPAPI (`CredentialStore.migrate_agent_credential(..., confirm_migrate=True)`), and clean `.env` BOM / `GROQ_API_Key` casing.

---

*Hard stop: Phase B complete. Execution stopped cleanly before Phase C (`reh-live-02`).*
