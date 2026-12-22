# ForgeZero — Full-Codebase Security Audit, Leak Scan, Hardening & `.gitignore` Update

## 1. Security Posture, Scope & Blind Spots

| Field | Value |
| --- | --- |
| **Posture Verdict** | **`HARDENED — RESIDUAL RISKS DOCUMENTED`** |
| **Real Secrets Found (Tracked / History / Public Staging)** | **`0`** (`rotation_banner: null`) |
| **Tracked Files Matching `.gitignore`** | **`0`** (`git ls-files -c -i --exclude-standard` empty) |
| **Audit Date** | `2026-12-22` |
| **Core Stack (Locked)** | Python `3.13.18`, `uv.lock` (`55` pkgs), `band-sdk==9.3.1`, `pydantic-ai-slim==2.82.0`, `groq==1.7.0` (`openai/gpt-oss-20b` at `https://api.groq.com`), `pytest==9.2.0`, `ruff==0.17.7`, CPU-only local Docker |
| **Default Execution Lock** | `SandboxPolicy().allow_execution is False` |
| **Prior `.env` Keys Note** | User confirmed `.env` API keys are already the latest; `.env` file contents were **not** opened, read, modified, or echoed. |

### Exact Scope Scanned
- Working tree (`305` files scanned, `2` binary skipped, `0` large skipped): `src/`, `tests/`, `scripts/`, `docker/`, `docs/`, `security-audit/`, `.env.example`, `LICENSE`, `README.md`, `pyproject.toml`, `uv.lock`, `AGENTS.md`, `main.py`, root-level credential filename checks (excluding `.env`), and non-secret `.forgezero/` output subdirectories (`reports/`, `logs/`, `releases/`, `submission_package/`, `public_repo_ready/`).
- Tracked Git index: `155` tracked files (`git ls-files`).
- Full Git history: `3` commits across all refs (`1,455,984` diff bytes scanned, `0` truncated) via `scan_security.py`, plus `gitleaks 8.30.1` (`2` non-merge commits, `1.39 MB`).
- AST static audit across all `.py` files in `src/` and `scripts/` (including `scripts/security/scan_security.py`).
- Supply-chain inspection of `pyproject.toml`, `uv.lock`, and `docker/sandbox/Dockerfile`.

### Explicit Blind Spots
- Binary files (`2` skipped) and intentionally excluded runtime secret stores (`.env`, `.forgezero/band/secrets/` contents, `.venv/`, `.uv_cache/`).
- Arbitrarily obfuscated, compressed, or custom-encoded secret formats.
- Offline CVE/advisory database (`pip-audit` and `bandit` are not installed locally; see Section 9 for the manual command).
- Live remote service posture (Groq Cloud, BAND Cloud) and host OS/Docker Desktop VM kernel boundary.
- External symlink/junction OS test coverage (`3` skipped tests in Windows sandbox due to OS privileges).

---

## 2. Critical Antigravity Skill Triage

### Skills Read & Applied

| Skill | Concrete Control / Fix Driven |
| --- | --- |
| `security-audit` | Structured reconnaissance, scanning, layer-by-layer review, hardening, and redacted reporting. |
| `code-audit` | Manual reachability and exploitability verification across every SAST hit and trust boundary (`SEC-01`–`SEC-16`). |
| `sast-scanning` | Executed `ruff check --select S`, AST audit (`eval`/`exec`/`extractall`/`subprocess` timeout/`os.environ`/`random`), and local `gitleaks`. |
| `stride-analysis-patterns` | Evaluated Spoofing (`urlsplit`/userinfo), Tampering (`.gitignore`/checksums/Windows path traps), Info Disclosure (`_clean_host_env()`/redaction), DoS (archive/timeout caps), and Elevation (`SandboxPolicy`, `ruff --config`). |
| `threat-mitigation-mapping` | Paired preventive (env scrub, path blocks, no-redirect), detective (`scan_security.py`, `git check-ignore` tests), and corrective (atomic unlink, deterministic cleanup) controls. |
| `codebase-audit-pre-push` | Hardened `.gitignore`, audited `git ls-files` and `public_repo_ready/`, verified zero junk/credential files tracked. |
| `ai-agent-security` | Confirmed RBAC (`ROLE_PERMISSIONS`), `SENTINEL`-only `record_verification`, tool allowlists, and `allow_execution=False` default. |
| `ai-security-hardening` | Audited redaction pipelines, prompt-as-data framing, and pinned `Dockerfile` base digest. |
| `api-security-testing` | Audited HTTPS/WSS origin pinning, `verify=True`, `follow_redirects=False`, userinfo/redirect blocking in `service_verifier.py`, and error sanitization. |
| `python` | Kept all patches surgical, Python 3.13-typed, stdlib-only, and Ruff-clean (`141` files formatted). |

### Skills Excluded (Non-Essential or Budget-Excluded)
- **Intentionally excluded as non-essential for this local Python audit:** `cloudflare-security-audit`, `laravel-security-audit`, `aws-security-audit`, `aws-compliance-checker` (wrong target platform).
- **Unavailable due to `<skills>` context-budget limits (not read/claimed):** `secrets-management`, `container-security-hardening`, `verification-before-completion`, `python-testing-patterns`, `python-code-style`, `python-type-safety`, `python-anti-patterns`, `python-error-handling`, `python-resilience`, `threat-modeling-expert`, `security-compliance-compliance-check`, `git-advanced-workflows`, `error-handling-patterns`.

---

## 3. Architecture & Workflow Freeze Confirmation

- **Workflow preserved verbatim:** `OPERATOR -> ATLAS (plan/delegate) -> FORGE (implement/commit) -> SENTINEL (independent tests + exact-commit Docker snapshot verification) -> [DEFECT_REPORT -> FORGE repair -> SENTINEL re-verify + regressions] -> ATLAS (post-run audit -> HANDOVER_READY)`.
- **Hard locks verified intact:**
  - `SandboxPolicy().allow_execution` defaults to `False`.
  - Groq-only inference lock (`provider="groq"`, `model="openai/gpt-oss-20b"`, `api_base_url="https://api.groq.com"`).
  - Official BAND SDK transport only; UUID-anchored `@[[<agent_id>]]` mention routing preserved.
  - `TaskTracker.record_verification` restricted strictly to `AgentRole.SENTINEL`.
  - Zero `git push`, `git remote add`, `gh repo create`, `gh release`, `force-push`, or `filter-repo` code anywhere in `src/` or `scripts/`.
  - All `4` SQLite queries in `src/forgezero/band/events.py` use parameterized `?` placeholders; zero dynamic SQL anywhere in `src/` or `scripts/`.
  - Zero new PyPI dependencies added (`uv.lock` untouched at `55` packages).
  - Existing `docs/PHASE_*.md` files were not altered. *(Note: top-level `docs/PHASE_0_PROJECT_FOUNDATION.md`–`docs/PHASE_11.md` already showed `D` from an external deletion prior to this audit and were left untouched.)*

---

## 4. `.gitignore` Hardening & Index Audit

Hardened [.gitignore](../.gitignore) into clearly commented sections while keeping every legitimate rule and negation order (`!.env.example` immediately after `.env`, `.env.*`, `*.env`):
- **Added rules:** `*.secrets.json`, `*credential*.json`, `*token*.json`, `*.kdbx`, `id_rsa*`, `id_ed25519*`, `.docker/config.json`, `*.ovpn`, `.sentinel_tests/`, `*.so`, `*.egg`, `wheels/`, `*.jsonl`, `audit_reqs.txt`, `*.tar.gz`, `*.tgz`, `*.zip`, `*.orig`, `*.rej`, `ehthumbs.db`, `Desktop.ini`, `$RECYCLE.BIN/`, `*.code-workspace`, `*.iml`.
- **Preserved existing rules:** `.env`, `.forgezero/`, `secrets/`, ML weight extensions (`*.safetensors`, `*.gguf`, etc.), Python/uv/pytest/ruff/mypy caches, SQLite WAL/SHM/journal files, `.vscode/`, `.idea/`, `.serena/`, `tmp/`, `logs/`.
- **Index audit (`git ls-files -c -i --exclude-standard`):** **Empty (`0` tracked files match `.gitignore`).**
- **Forbidden-name check across all `155` tracked files:** **`0` matches.**
- **Automated regression test:** [test_gitignore_security.py](../tests/test_gitignore_security.py) verifies `48` ignored paths, `10` allowed project paths, `.env.example` placeholder hygiene, and a clean Git index using `git check-ignore --no-index`.

---

## 5. Credential, PII & Git-History Leak Scan Results (Zero-Echo)

### Enhanced Zero-Echo Scanner ([scan_security.py](../scripts/security/scan_security.py))
- Added `--allowed-public-handle` (repeatable), expanded credential-file regexes (`*.secrets.json`, `*credential*.json`, `serviceAccountKey.json`, `service-account*.json`, `.netrc`, `.pypirc`, `.npmrc`, `*.ovpn`, `*.dpapi`), added root-level credential-file checks (excluding `.env`), added Shannon high-entropy heuristic (`SEC_HIGH_ENTROPY_TOKEN`, labeling SHA-256 hex digest fields as `SEC_REVIEWED_SHA256_HEX` / `status="reviewed_hash"`), added `security-audit/`, `uv.lock`, and `.forgezero/public_repo_ready/` to default scan roots, added `AST_ARCHIVE_EXTRACT`, `AST_ENV_DUMP`, `AST_SUBPROCESS_NO_TIMEOUT`, and `AST_INSECURE_RANDOM`, ran AST checks on `scan_security.py` itself, and added `rotation_banner`.

### Scan Results Summary

| Tool / Target | Scope | Status | Triage |
| --- | --- | --- | --- |
| `scan_security.py --mode all --allowed-public-handle "@sakthixenium"` | `305` files + `3` commits (`1,455,984` diff bytes) | **`CONFIRMED CLEAN (SCANNED SCOPE)`** (`0` real secrets; `54` benign/synthetic/rule hits) | `CRITICAL: 32`, `HIGH: 16` — all synthetic test fixtures in `tests/` (working tree + commit `eacb4894ffb6`). `MEDIUM: 4` — `2` regex definitions in `src/forgezero/submission/validator.py` (L113, L116) + `2` doc mentions in `docs/Antigravity/PHASE_B_HARDENING_SECURITY.md` (L45). `LOW: 2` — non-crypto backoff jitter `random.uniform()` in `band/transport.py:112` and `inference/gateway.py:97`. **`rotation_banner: null`.** |
| `scan_security.py --mode working-tree --target .forgezero/public_repo_ready` | `8` staged public files | **`CLEAN`** (`0` findings) | Safe for clean zero-history push once manual inputs are finalized. |
| `prepare_submission.py --verify-bundle --fresh-clone-check` | `18` staged bundle files | **`verified: true`** (`0` issues, `0` findings) | Bundle checksums and fresh-clone audit intact post-hardening. |
| `gitleaks detect --redact --no-banner` | `2` non-merge commits (`1.39 MB`) | `4` `generic-api-key` hits (`0` real secrets) | `docs/PHASE_3.md:187` (Phase 3 probe nonce), `tests/test_band_credentials.py:76,124` (synthetic canary), `tests/test_groq_config.py:97` (synthetic fixture) — all in commit `eacb4894ffb6`. |
| `gitleaks dir . --redact --no-banner` | Full disk (`162.13 MB`, incl. `.env`, `.venv`, `.uv_cache`) | `21` `generic-api-key` hits (`0` unexpected real leaks) | `.env` (2) and `.forgezero/band/secrets/*.secret.json` (3) are expected gitignored runtime credential files; `.forgezero/reports/phase3_live_verify.json:5,28,32` are Phase 3 probe nonce metadata; `.forgezero/challenge/kickoff-manifest.json:55` is a 64-char SHA-256 hex digest; `.pytest_tmp/` (3) are test fixtures; `.venv/`+`.uv_cache/` (6) are upstream `cryptography`/`openai` library sources; `tests/` (3) are synthetic fixtures. |

---

## 6. SAST, AST, `# noqa` & Supply-Chain Audit

- **`ruff check --select S --statistics src scripts`:** `63` total (`32 S101`, `12 S607`, `12 S603`, `4 S110`, `3 S108`).
  - `S101`: CLI script assertions (`scripts/`) and internal non-None type narrowing guards.
  - `S603`/`S607`: All subprocess calls use `shell=False`, explicit argv lists, finite `timeout=`, and now scrubbed `_clean_host_env()` on harness/sandbox-evidence hooks too.
  - `S110` (`4`): All justified best-effort teardown/checkpoint handlers (`band/transport.py:261,268,274` WebSocket cleanup; `band/provisioning.py:332` fallback metadata checkpoint inside an already-raising `except`).
  - `S108` (`3`): Container-internal `--tmpfs /tmp:rw,noexec,nosuid,nodev` and `HOME=/tmp` inside isolated `--read-only` Docker containers (`sandbox.py`, `service_verifier.py`).
- **`ruff check --select S --statistics src tests scripts`:** `1,149` total (`1,098 S101` pytest assertions, `26 S607`, `17 S603`, `4 S110`, `3 S108`, `1 S105` synthetic test canary in `tests/test_band_credentials.py:76`).
- **AST Audit:** Zero `eval`, `exec`, `compile`, `pickle.load(s)`, `marshal.load(s)`, `yaml.load`, `tempfile.mktemp`, `shell=True`, `verify=False`, `follow_redirects=True`, `os.environ` dumps, `extractall`, or unparameterized SQL calls in `src/` or `scripts/`. Only `2` `LOW` hits: retry backoff jitter `random.uniform(0.0, 0.25)` (`band/transport.py:112`, `inference/gateway.py:97`).
- **External Security Tools:**
  - `gitleaks 8.30.1`: **Executed** (results above).
  - `bandit`: **Not installed** — `MANUAL VERIFICATION REQUIRED` (optional).
  - `pip-audit`: **Not installed** (and sandbox has no network) — `MANUAL VERIFICATION REQUIRED` (see Section 9).
- **Supply-Chain Review (`pyproject.toml`, `uv.lock`, `docker/sandbox/Dockerfile`):**
  - Base image digest pinned: `python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7`.
  - Tool pins match `uv.lock` verbatim: `pytest==9.2.0`, `ruff==0.17.7`.
  - `uv.lock` check: `GIT_PLUS: 0`, `HTTP_URLS: 0`, `INSECURE_HOST: False`, `DIRECT_WHEELS: 0` (all distributions strictly from `https://files.pythonhosted.org`).
  - Note: `pyproject.toml` uses `band-sdk[pydantic-ai]>=9.3.1` extra; resolved strictly via `uv.lock` (`9.3.1`).

---

## 7. Detailed Findings, Surgical Fixes & Residual Risks

| ID | Severity | CWE | Component | Issue | Fix Applied | Regression Test | Status |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `SEC-01` | MEDIUM | CWE-22 / CWE-41 | `src/forgezero/paths.py` | Case-sensitive checks in `validate_task_workspace()`, missing trailing dot/space and reserved Windows device names, and NTFS ADS `:` allowed in relative segments. | Added `_check_no_ntfs_ads()`, case-insensitive `rstrip(". ").lower()` normalization, and `_WINDOWS_RESERVED_DEVICE_NAMES` blocking. | `test_security_hardening_ruff_cleanup_mount_and_paths` | `FIXED & UNIT TESTED` |
| `SEC-02` | MEDIUM | CWE-200 | `src/forgezero/sandbox_policy.py` | `validate_mount()` missed `.secrets.json`, `.p12`/`.pfx`/`.jks`/`.kdbx`/`.dpapi`/`.ovpn`, `.netrc`/`.pypirc`/`.npmrc`, `credentials.json`, `id_rsa`/`id_ed25519`. | Expanded `_FORBIDDEN_MOUNT_MARKERS`. | `test_security_hardening_ruff_cleanup_mount_and_paths` | `FIXED & UNIT TESTED` |
| `SEC-03` | MEDIUM | CWE-526 | `src/forgezero/sandbox_evidence.py` | Subprocess calls (`docker image inspect`, `verify_sandbox.py`) inherited full host `os.environ` and omitted explicit `shell=False` / malformed-JSON guard. | Passed `env=_clean_host_env()` and `shell=False`; caught `(ValueError, TypeError)` and non-dict JSON. | `test_verify_sandbox.py` + `ruff` + AST | `FIXED & UNIT TESTED` |
| `SEC-04` | MEDIUM | CWE-88 | `src/forgezero/sandbox.py` | `_cleanup_container()` lacked container-name prefix validation; `ruff` op allowed `--config` and `--stdin-filename` overrides. | Enforced `_SAFE_CONTAINER_NAME_RE` in `_cleanup_container()` and blocked `--config`/`--stdin-filename` (preserving `--cache-dir` compatibility). | `test_security_hardening_ruff_cleanup_mount_and_paths` | `FIXED & UNIT TESTED` |
| `SEC-06` | MEDIUM | CWE-918 / CWE-22 | `src/forgezero/verification/service_verifier.py` | `urlparse` lacked explicit userinfo/control-char/backslash rejection; probe followed HTTP redirects; build-context scan missed `is_blocked_relative_path` traps; unsanitized `parse_error`. | Switched to `urlsplit` with userinfo/control/backslash rejection; added `_NoRedirect` handler; applied `rstrip(". ").lower()` + `is_blocked_relative_path()`; sanitized `parse_error`. | `test_service_probe_blocks_userinfo_backslash_and_trailing_dot_env` | `FIXED & UNIT TESTED` |
| `SEC-07` | LOW/MED | CWE-200 | `src/forgezero/tools/workspace.py` | `BLOCKED_FILE_SUFFIXES` missed `.secrets.json`, `.p12`/`.pfx`/`.jks`/`.kdbx`/`.dpapi`/`.ovpn`, `credentials.json`, `.netrc`/`.pypirc`/`.npmrc`, `id_rsa*`/`id_ed25519*`, `service-account*`. | Expanded `BLOCKED_FILE_SUFFIXES`, added `BLOCKED_EXACT_FILENAMES` & `BLOCKED_NAME_PREFIXES` (also protects `git_ops.py` & `repo_map.py`). | `test_windows_traps_and_case_variants_blocked` | `FIXED & UNIT TESTED` |
| `SEC-09` | LOW/MED | CWE-532 | `src/forgezero/inference/errors.py`, `src/forgezero/band/errors.py` | Redaction missed `AIza`, `hf_`, query-string tokens, and `access_token`/`refresh_token`/`auth_token` assignments. | Added all patterns cleanly to `_SECRET_PATTERNS` and `_URL_TOKEN_PATTERN`. | `test_cross_layer_redaction_credentials_packager_and_harness_env` | `FIXED & UNIT TESTED` |
| `SEC-10` | LOW | CWE-20 | `src/forgezero/band/credentials.py` | `_validate_agent_name()` allowed trailing `.` (stripped silently by Windows). | Rejected `agent_name.endswith(".")`. | `test_cross_layer_redaction_credentials_packager_and_harness_env` | `FIXED & UNIT TESTED` |
| `SEC-11` | LOW/MED | CWE-532 | `src/forgezero/band/provisioning.py` | `register_agent()` persistence error path did not explicitly redact the newly returned agent `api_key`. | Passed `secrets=(user_key, api_key)` into `sanitize_band_error()`. | Full test suite + code review | `FIXED & UNIT TESTED` |
| `SEC-12` | MEDIUM | CWE-526 | `src/forgezero/submission/validator.py`, `scripts/submission/finalize_release.py` | Optional `harness check` subprocess inherited full host `os.environ`. | Passed `env=_clean_host_env()`. | Full suite + `prepare_submission.py --verify-bundle` | `FIXED & UNIT TESTED` |
| `SEC-13` | LOW | CWE-200 | `src/forgezero/submission/validator.py`, `src/forgezero/release/packager.py` | Forbidden-file blocklists missed `.secrets.json`, `.dpapi`, `.ovpn`, `.netrc`, `.pypirc`, `.npmrc`, `id_rsa*`, `id_ed25519*`, and `packager.py` missed trailing dot/space normalization. | Expanded both blocklists and added `rstrip(". ").lower()` in `packager.py`. | `test_cross_layer_redaction_credentials_packager_and_harness_env` | `FIXED & UNIT TESTED` |
| `SEC-14` | LOW | CWE-59 | `src/forgezero/rehearsal/artifacts.py` | `scan_directory_for_secrets()` did not skip symlinks. | Added `or item.is_symlink()`. | Full suite + code review | `FIXED & UNIT TESTED` |
| `SEC-16` | MEDIUM | CWE-526 | `src/forgezero/stages/runner.py` | `_check_harness()` executed subprocesses without `env=_clean_host_env()`. | Passed `env=_clean_host_env()` to both `_harness_runner` and `create_subprocess_exec`. | `test_cross_layer_redaction_credentials_packager_and_harness_env` | `FIXED & UNIT TESTED` |
| `SEC-05` | LOW | CWE-338 | `src/forgezero/band/transport.py:112`, `src/forgezero/inference/gateway.py:97` | `random.uniform(0.0, 0.25)` flagged by AST rule. | Retry backoff jitter only (no tokens/IDs/nonces). | AST audit | `ACCEPTED RISK` |

### Accepted & Residual Risks
- **Windows NTFS ACL inheritance:** Existing legacy `.forgezero/band/secrets/*.secret.json` files remain `plaintext_legacy` (DPAPI migration via `CredentialStore.migrate_agent_credential(confirm_migrate=True)` is available for opt-in manual use; DPAPI does not defend against same-user malware).
- **TOCTOU races:** Application path/link checks cannot eliminate concurrent host-filesystem race conditions; Docker isolation provides the OS boundary.
- **Prompt injection:** Untrusted specs, repo files, and peer content are framed as data; deterministic validators (`ROLE_PERMISSIONS`, `HandoffEnvelope`, `SENTINEL`-only `record_verification`, `SandboxPolicy`) remain the real enforcement boundary.
- **Docker VM boundary & `conftest.py`:** `pytest` executes task-repo `conftest.py` inside `--network=none --read-only --cap-drop=ALL --user 65532:65532` containers (bounded by Docker Desktop VM/kernel isolation).
- **Windows NTFS bind-mount `EXE002`:** Linux Ruff sees `0777` mode on NTFS bind-mounts; packaged `.tar.gz` archives normalize non-shebang files to `0o644`.

---

## 8. Exact Post-Fix Validation Results

| Command | Exit | Result |
| --- | --- | --- |
| `uv lock --check` | `0` | `Resolved 55 packages in 1ms` |
| `uv run --no-sync python --version` | `0` | `Python 3.13.18` |
| `uv run --no-sync ruff check src tests scripts` | `0` | `All checks passed!` |
| `uv run --no-sync ruff format --check src tests scripts` | `0` | `141 files already formatted` |
| `uv run --no-sync ruff check --select S --statistics src scripts` | `0` | `63` (`32 S101`, `12 S607`, `12 S603`, `4 S110`, `3 S108`) |
| `uv run --no-sync ruff check --select S --statistics src tests scripts` | `0` | `1,149` (`1,098 S101`, `26 S607`, `17 S603`, `4 S110`, `3 S108`, `1 S105`) |
| `git ls-files -c -i --exclude-standard` | `0` | Empty (`0` tracked files match `.gitignore`) |
| `prepare_submission.py --verify-bundle --fresh-clone-check` | `0` | `verified: true`, `issues: []`, `files_verified: 18`, `security_findings_count: 0`, `harness_check_status: "SKIPPED_NO_HARNESS"` |
| `scan_security.py --mode working-tree --target .forgezero/public_repo_ready` | `0` | `CLEAN` (`8` files, `0` findings, `rotation_banner: null`) |
| `scan_security.py --mode all --allowed-public-handle "@sakthixenium" --json-report .forgezero/reports/security_audit.json` | `1` (synthetic `tests/` hits) | `305` files + `3` commits, `0` real secrets, `rotation_banner: null` (`54` total: synthetic fixtures + `2` regex defs + `2` doc mentions + `2` jitter calls) |
| `uv run --no-sync pytest -q -rs --basetemp=.pytest_tmp` | `0` | **`410 passed, 3 skipped in 73.04s (0:01:13)`** |

**Exact skipped tests (`3`):**
1. `tests/test_sandbox.py:103` — OS permissions prevent symlink creation (`WinError 1314`).
2. `tests/test_sandbox.py:137` — Unable to create NTFS junction in this environment.
3. `tests/test_tools_workspace.py:80` — Unable to create NTFS junction in this environment.

---

## 9. Files Created/Modified in This Pass & Manual User Actions

### Created / Modified Files
- Hardened config: [.gitignore](../.gitignore)
- Hardened source modules:
  - [paths.py](../src/forgezero/paths.py)
  - [sandbox_policy.py](../src/forgezero/sandbox_policy.py)
  - [sandbox_evidence.py](../src/forgezero/sandbox_evidence.py)
  - [sandbox.py](../src/forgezero/sandbox.py)
  - [workspace.py](../src/forgezero/tools/workspace.py)
  - [service_verifier.py](../src/forgezero/verification/service_verifier.py)
  - [errors.py (inference)](../src/forgezero/inference/errors.py)
  - [errors.py (band)](../src/forgezero/band/errors.py)
  - [credentials.py](../src/forgezero/band/credentials.py)
  - [provisioning.py](../src/forgezero/band/provisioning.py)
  - [validator.py](../src/forgezero/submission/validator.py)
  - [packager.py (release)](../src/forgezero/release/packager.py)
  - [artifacts.py](../src/forgezero/rehearsal/artifacts.py)
  - [runner.py](../src/forgezero/stages/runner.py)
- Scripts & scanner:
  - [scan_security.py](../scripts/security/scan_security.py)
  - [finalize_release.py](../scripts/submission/finalize_release.py)
- Regression tests:
  - [test_gitignore_security.py](../tests/test_gitignore_security.py) (new)
  - [test_security_scan.py](../tests/test_security_scan.py)
  - [test_sandbox.py](../tests/test_sandbox.py)
  - [test_tools_workspace.py](../tests/test_tools_workspace.py)
  - [test_verification_service.py](../tests/test_verification_service.py)
- Report & docs:
  - [SECURITY_AUDIT_HARDENING.md](SECURITY_AUDIT_HARDENING.md) (this file)
  - `.forgezero/reports/security_audit.json` (gitignored zero-echo JSON report)

### Optional Manual User Actions (No Urgent Key Rotation Found)
1. **Optional dependency CVE scan (requires network outside sandbox):**
   ```powershell
   $env:UV_CACHE_DIR = ".uv_cache"
   uv export --frozen --no-hashes --no-emit-project -o .forgezero\tmp\audit_reqs.txt
   uvx pip-audit -r .forgezero\tmp\audit_reqs.txt
   Remove-Item .forgezero\tmp\audit_reqs.txt -ErrorAction SilentlyContinue
   ```
2. **Optional Windows DPAPI migration** for the 3 legacy local BAND agent secret files via `CredentialStore.migrate_agent_credential(name, confirm_migrate=True)` (do not delete originals without verifying auth first).
3. **Verify before public push:** Confirm `LICENSE` copyright holder wording (line 3 parenthetical note), and push strictly from clean zero-history `.forgezero/public_repo_ready/` (not internal Git history) once Mode 2/3 submission inputs are finalized.
4. **Hard stop respected:** No Git push, history rewrite, official hackathon run, publish/upload, or remote BAND agent change was performed.
