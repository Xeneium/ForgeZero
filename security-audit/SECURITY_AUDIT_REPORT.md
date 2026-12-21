# Security Audit Report

**Assessment Date:** 2026-12-21  
**Verdict: NOT SAFE FOR PRODUCTION.** This is a source-based remediation and verification report, not an exhaustive audit or penetration test. Four findings (`FZ-02`, `FZ-03`, `FZ-04`, `FZ-06`) have code-level fixes verified by unit/mocked regression tests; four findings (`FZ-01`, `FZ-05`, `FZ-07`, `FZ-08`) are **PARTIALLY FIXED** due to architectural, environment, or live-verification boundaries. The previously exposed BAND user API key must be treated as compromised; revocation and replacement remain **unconfirmed**.

---

## 1. Scope, Method, and Skill Usage

- **Authorized workspace:** Local ForgeZero repository root only (canonicalized before edits). No parent/sibling directories, home folders, global configs, or external services were accessed.
- **No live provider calls or attacks:** Neither BAND nor Groq was called; no destructive, DoS, persistence, or arbitrary host execution tests were run.
- **Skills actually used (via native Antigravity skill interface):**
  - `code-audit` — manual verification of static findings, trust-boundary review, and fix verification.
  - `codebase-audit-pre-push` — `.gitignore` hygiene, secret-exposure checks, and pre-commit review.
  - `python` — typed Python 3.13 idioms, dataclasses, error handling, and `pathlib`.
  - `systematic-debugging` — root-cause tracing on `assert_no_raw_secrets` false positive (`band_desktop_export`) and CLI flag verification.
  - `documentation` — structured README and audit-report updates grounded in verified code.
  - `security-audit` — threat-surface review checklist and remediation categorization.
- **Discovery limitations:** No separate Codex skill interface exists in this environment. Context-budget-excluded skills (including `verification-before-completion`, `container-security-hardening`, `secrets-management`, `python-testing-patterns`, and `git-advanced-workflows`) were unavailable and not read.

---

## 2. Architecture and Threat Model

ForgeZero is a Python 3.13 CLI that coordinates autonomous agent roles through BAND, calls Groq-hosted `openai/gpt-oss-20b` for inference, stores local Git and SQLite state inside `.forgezero/`, and runs verification inside Linux Docker containers when explicitly enabled. Trust boundaries include BAND room messages, model outputs, candidate repositories, Git archives, the Docker daemon, local credentials, and external providers (BAND and Groq). No application-owned HTTP server or payment flow was identified in examined code.

---

## 3. Finding Status Summary (`FZ-01` – `FZ-08`)

| ID | Title | Prior Baseline (at start of task) | Current Status | Verification Basis |
| :--- | :--- | :--- | :--- | :--- |
| **FZ-01** | Untrusted Docker build network | Partially fixed (root `Dockerfile` blocked) | **PARTIALLY FIXED** | Code hardened + mocked unit tests; live Docker **unverified** (daemon denied in sandbox) |
| **FZ-02** | Unbounded inbound message queues | Partially fixed (`maxsize=64` present) | **FIXED** | Unit tests (filter, rate limit, overflow fail-closed, cancellation) |
| **FZ-03** | Handoff wait does not bind correlation | Partially fixed (`envelope == expected` present) | **FIXED** | Unit tests (cross-run, cross-task, wrong-sender, wrong-commit, wrong-msg-id, tampered body, replay) |
| **FZ-04** | Budget reservations omit projected consumption | Confirmed present | **FIXED** | Unit tests (concurrent token/cost reservation, TPM in-flight, unknown/partial usage) |
| **FZ-05** | Plaintext agent credential storage | Confirmed present | **PARTIALLY FIXED** | Unit tests (Windows DPAPI roundtrip, tamper, fail-closed, explicit migration); legacy files untouched, NTFS ACLs **unverified** |
| **FZ-06** | Unbounded Git archive buffering | Confirmed present | **FIXED** | Unit tests (streaming caps, disk check, traversal/links/FIFO/dup, malformed, timeout cleanup) |
| **FZ-07** | Task context leaves the local machine | Partially fixed (extended team sanitized) | **PARTIALLY FIXED** | Unit tests (expanded patterns, PEM detection, route allowlist); pattern redaction incomplete by nature |
| **FZ-08** | Dependency gate uses a fixed filename list | Partially fixed (fixed list blocked release) | **PARTIALLY FIXED** | Unit tests (`VERIFIED`/`FAILED`/`UNKNOWN`, 15 ecosystems, unsupported artifacts, AST imports); finite inventory & no CVE feed |

---

## 4. Detailed Findings, Fixes, and Residual Limitations

### FZ-01 — Untrusted Docker build network (`PARTIALLY FIXED`)

- **Priority / Severity:** P1 / HIGH. **Location:** `src/forgezero/verification/service_verifier.py`.
- **Verified baseline:** Current code had already removed `docker build` and blocked root `Dockerfile` when `base_image is None`, returning `SECURITY_BLOCKED`. Remaining gaps included case/nested/variant Dockerfile detection, `base_image` flag injection validation, symlinks/junctions and unbounded reads in build-context scanning, missing runtime parity flags (`--init`, `--platform`, `--read-only`, `--tmpfs`, `--user`, `--memory-swap`), unscrubbed Docker CLI subprocess env, and uncaught probe execution timeouts.
- **Fix implemented:**
  - Explicitly separated build-time and runtime isolation; untrusted `Dockerfile`, `Dockerfile.*`, `*.dockerfile`, `Containerfile`, `Containerfile.*`, and `*.containerfile` anywhere under `snapshot_dir` return `SECURITY_BLOCKED` when `base_image is None` (zero `docker build` invocations).
  - Enforced `validate_policy(self.policy)`, validated `base_image` against `_IMAGE_REF_RE` (rejecting flag-like references), and rejected NUL bytes in `start_command`.
  - Rejected symlinks/junctions and escaping paths inside `snapshot_dir`, added credential filenames (`.forgezero`, `credentials.json`, `.npmrc`, `.netrc`, `.p12`, `.pfx`, `.jks`, `.keystore`), and capped scanned file size at 2 MB.
  - Added runtime container parity flags (`--init`, `--platform`, `--read-only`, `--tmpfs`, `--user`, `--memory-swap`) and passed `_clean_host_env()` to the Docker CLI subprocess.
  - Handled `OSError` / `subprocess.TimeoutExpired` on `docker exec` probes cleanly while retaining `docker rm -f` cleanup in `finally`; removed dead `built_image`/`docker rmi` code.
- **Tests:** `tests/test_verification_service.py` (mocked).
- **Remaining limitations:** No isolated ephemeral build worker exists yet (`--network=none` alone does not prevent base-image pulls or all BuildKit network paths). Live Docker verification was blocked in this sandbox (`permission denied` on `npipe:////./pipe/docker_engine`). `docker/sandbox/Dockerfile` installs pinned `pytest`/`ruff` without `--require-hashes`.

### FZ-02 — Unbounded inbound message queues (`FIXED`)

- **Priority / Severity:** P2 / MEDIUM. **Location:** `src/forgezero/rehearsal/orchestrator.py`, `src/forgezero/band/events.py`.
- **Verified baseline:** `asyncio.Queue(maxsize=64)` was already present, but `_make_inbound_handler` enqueued unmentioned peer chatter, had no per-sender rate limiter, poisoned deduplication before checking queue capacity, and `_wait_for_operator_spec` did not check `_inbox_overflow`.
- **Fix implemented:**
  - Added `BoundedDeduplicator.contains()` to check duplicates without mutating state before admission.
  - Added configurable `max_inbox_size` (default `64`), `sender_rate_limit` (default `20`), and `sender_rate_window_seconds` (default `10.0`).
  - Filtered room, self-echo, extended-team non-queuing route, allowed sender, and exact `@mention` (regex word boundary preventing `@name_evil` spoofing) before dedup check and per-sender sliding-window rate limiting.
  - Marked `dedup.seen_or_add` only after `put_nowait` succeeds; rate-limited bursts drop excess events and increment diagnostic counters without poisoning dedup or blocking legitimate peers; `QueueFull` sets `_inbox_overflow = True` and fails closed in both `_wait_for_operator_spec` and `_wait_for_handoff`.
- **Tests:** `tests/test_rehearsal_orchestrator.py::test_inbound_queue_bounds_rate_limit_cancellation_and_recovery`.
- **Remaining limitations:** Server-side rate limiting on BAND infrastructure is outside application control; queue overflow aborts the active run fail-closed rather than silently reporting delivery.

### FZ-03 — Handoff wait does not bind correlation (`FIXED`)

- **Priority / Severity:** P1 / HIGH. **Location:** `src/forgezero/rehearsal/orchestrator.py`.
- **Verified baseline:** `_wait_for_handoff` already compared `envelope == expected`, but did not include `run_id` in `correlation_id`, did not bind acknowledged BAND `message_id` or exact rendered content, did not track consumed `handoff_id` values against replays, and line 964 fell back to `head_sha` if `commit_sha` were missing. `_wait_for_operator_spec` only verified `message_id`/`content` when `extended_team` was active.
- **Fix implemented:**
  - Generated run-scoped correlation IDs via `_build_correlation_id(run_id, task_id)`.
  - Required non-empty `msg_id` from `send_message`, recorded `(msg_id, rendered)` in `_sent_handoffs`, and tracked consumed IDs in `_consumed_handoff_ids`.
  - Verified room, sender ID, acknowledged `message_id`, exact rendered content, `handoff_id` non-replay, `handoff_type`, `to_role`, active `run_id` correlation prefix, `task_id`, exact `commit_sha` (including `commit:<sha>` ref matching for `coordination_only=False`), and full `envelope == expected`.
  - Removed `or head_sha` fallback; enforced operator `message_id` and content binding for both 3-role and 6-role runs.
- **Tests:** `tests/test_rehearsal_orchestrator.py::test_wait_for_handoff_binds_run_task_sender_commit_message_and_replay`.
- **Remaining limitations:** Local dedup and `handoff_id` consumption do **not** guarantee platform-wide exactly-once delivery. `ProductionAgentRuntime`'s separate secondary approval-correlation callback remains outside the rehearsal orchestrator path.

### FZ-04 — Budget reservations omit projected consumption (`FIXED`)

- **Priority / Severity:** P2 / MEDIUM. **Location:** `src/forgezero/inference/budget.py`, `src/forgezero/inference/gateway.py`.
- **Verified baseline:** `reserve_request` checked only `_known_total_tokens` and partial known cost without reserving in-flight or projected token/cost/TPM consumption, and unknown/failed usage did not advance conservative reservations.
- **Fix implemented:**
  - Added per-request `_InFlightReservation` tracking with unique `reservation_id` (preserving backward compatibility with callers omitting `reservation_id` via FIFO deque).
  - Atomically reserved projected requests, input/output tokens, TPM window usage (including `wait_for_tpm_headroom`), and conservative estimated cost (using `max(input_rate, output_rate)` when input/output split is unavailable) when pricing is configured.
  - Updated `_BudgetedModel.request()` in `gateway.py` to estimate input tokens conservatively from actual serialized `messages` plus `max_output_tokens`, and reconcile/release exact `reservation_id` across all shared budgets.
  - Reconciled unknown or partial usage by retaining conservative reserved tokens/cost (and TPM window entries) while preserving `None` / `usage_complete=False` in `UsageSnapshot`.
- **Tests:** `tests/test_groq_budget.py::test_projected_token_cost_and_unknown_usage_reservations`.
- **Remaining limitations:** Application-side cost limits activate only when pricing rates are supplied, remain list-price estimates, and **cannot guarantee a provider-side billing ceiling**.

### FZ-05 — Plaintext agent credential storage (`PARTIALLY FIXED`)

- **Priority / Severity:** P2 / MEDIUM. **Location:** `src/forgezero/band/credentials.py`, `scripts/ops/doctor.py`.
- **Verified baseline:** Agent API keys were written as plaintext JSON in `.forgezero/band/secrets/<agent>.secret.json` with best-effort `os.chmod(0o600)` (ineffective for Windows NTFS ACLs).
- **Fix implemented:**
  - On Windows (`os.name == "nt"`), newly saved credentials are encrypted with current-user Windows DPAPI (`CryptProtectData` / `CryptUnprotectData`, `CRYPTPROTECT_UI_FORBIDDEN = 0x01`, agent-scoped domain-separation entropy) under `storage_scheme: "windows_dpapi_v1"` with **no** silent plaintext fallback (`allow_plaintext_fallback=False` by default).
  - On POSIX, files are created via `fchmod`/`chmod` `0o600` (`posix_file_0600_v1`), and group/other-accessible files are rejected on load.
  - Rejected symlinks/junctions at credential directories and files and rejected unknown `storage_scheme` values.
  - Preserved backward-compatible reads of legacy plaintext records without automatic modification, rotation, or deletion; added `inspect_storage_scheme()` (non-secret) and explicit `migrate_agent_credential(name, confirm_migrate=True)`.
  - Updated `scripts/ops/doctor.py` to report storage schemes and warn on `plaintext_legacy` without exposing values.
- **Tests:** `tests/test_band_credentials.py::test_credential_store_protection_migration_and_fail_closed` (synthetic keys only; verified live DPAPI roundtrip on Windows).
- **Remaining limitations:** Existing local `.forgezero/band/secrets/*.secret.json` files were intentionally left untouched (still `plaintext_legacy` until explicitly migrated by the user). Windows NTFS ACLs were **not** independently verified. DPAPI does not defend against malicious processes executing as the same Windows user. POSIX uses `0o600` plaintext without an external OS keyring dependency.

### FZ-06 — Unbounded Git archive buffering (`FIXED`)

- **Priority / Severity:** P2 / MEDIUM. **Location:** `src/forgezero/tools/git_ops.py`.
- **Verified baseline:** `export_commit_snapshot` used `capture_output=True`, `io.BytesIO`, `tf.getmembers()`, and `extracted.read()` with no archive, member, extracted, file-count, or disk-space caps.
- **Fix implemented:**
  - Replaced buffered archive handling with streaming `subprocess.Popen` (`env=_scrubbed_git_env()`), watchdog timeout killing stalled `git archive`, bounded stderr draining thread, `_BoundedArchiveReader`, and `tarfile.open(..., mode="r|")`.
  - Enforced configurable defaults: `max_archive_bytes=50_000_000`, `max_member_bytes=10_000_000`, `max_extracted_bytes=50_000_000`, `max_archive_files=1000`, `min_free_disk_bytes=16 MiB`.
  - Rejected traversal across `/` and `\`, absolute and drive-letter paths, symlinks, hardlinks, devices, FIFOs, duplicate member shadowing, blocked secret/internal paths, truncated members, and non-empty target directories.
  - Extracted via chunked streaming into a temporary sibling staging directory and atomically renamed into `dest` only after `git archive` exits `0`; cleaned up staging dir on every error/timeout.
  - Drained trailing archive padding within `max_archive_bytes` and deadline to prevent pipe deadlocks.
- **Tests:** `tests/test_tools_git.py` (traversal, backslash, absolute, drive, symlink, hardlink, FIFO, archive cap, member cap, total cap, file-count cap, duplicate shadowing, low disk, malformed tar, timeout cleanup).
- **Remaining limitations:** Other non-archive Git helper commands (`git_status`, `git_diff`, `git_log`, `git_show_commit`) still use `capture_output=True` with post-hoc `_decode_bounded`. Host-level disk/memory quotas remain outside app control.

### FZ-07 — Task context leaves the local machine (`PARTIALLY FIXED`)

- **Priority / Severity:** P2 / MEDIUM. **Location:** `src/forgezero/rehearsal/extended_team.py`, `src/forgezero/rehearsal/orchestrator.py`, `src/forgezero/rehearsal/artifacts.py`, `src/forgezero/inference/errors.py`.
- **Verified baseline:** `extended_team.py` sanitized payloads with narrow regexes; `orchestrator.py` only sanitized `operator_text` when `extended_team` was set and sent raw `spec_text`, task fields, handoff `details`, and repair `file_blobs` without redaction.
- **Fix implemented:**
  - Expanded redaction/detection patterns in `inference/errors.py` and `rehearsal/artifacts.py` (with word-boundary guards and known transcript schema-field exclusions) to cover `sk-`, `gh*`/`github_pat_`, `xox*`, `AKIA`/`ASIA`, JWTs, PEM private key blocks, URL-embedded credentials, and secret key-value assignments, plus `band_` tokens in artifacts.
  - Added `has_private_key_material()` and fail-closed `ReleaseBlocked` on PEM private keys or surviving known secrets in `ExtendedTeam._sanitize()` and `ProductionRehearsalRunner._sanitize_outbound_text()`.
  - Enforced `_ALLOWED_EXTENDED_ROUTES` on `ExtendedTeam._deliver()`.
  - Applied outbound sanitization unconditionally to `operator_text`, handoff `details`/`evidence_refs`, Groq implementation/test/repair prompts, and repair `file_blobs` (skipping `is_blocked_relative_path`).
- **Tests:** `tests/test_rehearsal_models_and_artifacts.py::test_expanded_secret_redaction_and_private_key_detection`.
- **Remaining limitations:** Task context **still leaves the local machine** to BAND and Groq as required by the factory design. Pattern-based redaction is fundamentally **incomplete** and cannot detect arbitrary unknown secret formats or confidential prose.

### FZ-08 — Dependency gate uses a fixed filename list (`PARTIALLY FIXED`)

- **Priority / Severity:** P2 / MEDIUM. **Location:** `src/forgezero/rehearsal/extended_team.py`.
- **Verified baseline:** Release checks used a small fixed filename list and free-text strings.
- **Fix implemented:**
  - Added `SUPPORTED_ECOSYSTEM_MANIFESTS` covering 15 ecosystems (`python`, `javascript`, `go`, `rust`, `jvm`, `ruby`, `dotnet`, `php`, `cpp`, `dart`, `elixir`, `swift`, `containers`, `nix`, `terraform`), plus vendored directory / binary artifact hints and bounded Python AST non-stdlib import checks.
  - Added typed `DependencyEvidence` and `DependencyGateResult` with explicit `VERIFIED` / `FAILED` / `UNKNOWN` status, commit SHA matching, and per-manifest SHA-256 hash verification.
  - Updated `ExtendedTeam.approve_release` to record structured `dependency_review` (including `coverage_boundary`) and raise `ReleaseBlocked` whenever status is not `VERIFIED`.
- **Tests:** `tests/test_rehearsal_orchestrator.py::test_dependency_gate_supported_unsupported_missing_and_clean`.
- **Remaining limitations:** Finite filename lists and Python AST import inspection cannot detect dynamic imports, subprocess installs, compiled code, or arbitrary custom manifest formats. No live SCA/CVE vulnerability feed is integrated.

---

## 5. Git Exposure, Secret Scan, and `.gitignore` Results

- **Git tracking & history exposure (before commit):**
  - Current branch `master` has **0 commits**, **0 tracked files**, **0 staged changes**, **0 Git objects**, and **0 configured remotes**.
  - Local-history exposure: none (no commits exist).
  - Remote exposure: unknown/none configured (no remotes configured; no remote contacted).
- **Sensitive local files (names only, contents NOT read):**
  - `.env` exists and is ignored by `.gitignore`.
  - `.forgezero/band/registry.json`, 5 files under `.forgezero/band/secrets/`, and 4 SQLite `.db` files under `.forgezero/band/state/` exist and are ignored by `.gitignore`.
- **Redacted local secret scan results (zero secret values printed):**
  - Baseline custom Python redacted pattern scan (`158` files, skipped `.git`, `.venv`, caches, `.forgezero`, `tmp`, `.env`): `114` raw hits across docs, config, lockfile, and tests. Verified non-test hits were known identifiers/placeholders (e.g., `.env.example`, `band_desktop_export`, `band_client_rest` URLs in `uv.lock`); test hits are synthetic fixtures (e.g., `gsk_test_*`, `band_dummy_*`).
  - Baseline `gitleaks dir --no-banner --redact=100 --max-target-megabytes 2` per target: `src`, `scripts`, `docker`, `security-audit`, `main.py`, `pyproject.toml`, `uv.lock`, `README.md`, `AGENTS.md`, `.env.example`, `.gitignore` reported `0` findings. `tests/test_groq_config.py:97` (`generic-api-key`, classified synthetic `gsk_` fixture) and `docs/PHASE_3.md:187` (`generic-api-key`, masked inspection confirmed diagnostic challenge-token echo, not an API key).
  - Post-edit `gitleaks dir --no-banner --redact=100` on the 21 intended commit files: `0` findings in 20 files; `2` `generic-api-key` findings in `tests/test_band_credentials.py:76,124` (synthetic canary strings verifying DPAPI protection and explicit legacy migration).
  - **Scan limitation:** A clean scan does **not** prove zero secrets exist.
- **`.gitignore` updates:** Preserved all existing rules and comments; added `*.env` (while keeping `!.env.example`), `*.dpapi`, `credentials.json`, `serviceAccountKey.json`, `service-account*.json`, `.npmrc`, `.netrc`, `.pypirc`, `id_rsa`, `id_ed25519`, `.hypothesis/`, `.tox/`, `.nox/`, `venv/`, `*.temp`, `*.bak`, `*.swp`, `*.swo`, `.coverage.*`, `coverage.xml`, `.serena/cache/`, `.serena/project.local.yml`, `.DS_Store`, `Thumbs.db`, `desktop.ini`, `*.pt`, `*.pth`, `*.ckpt`, `*.h5`, `*.tflite`, `*.mlmodel`, `*.db-wal`, `*.db-shm`, `*.db-journal`. Verified representative paths via `git check-ignore -v` (confirmed `.env.example`, `uv.lock`, `pyproject.toml`, `README.md`, `src/forgezero/env.py`, and `tests/test_foundation.py` remain trackable).
  - **`.gitignore` limitation:** `.gitignore` does not untrack already-tracked files or rewrite history.

---

## 6. Dependency & Tooling Status

- `uv lock --check --offline`: exit `0` (`55` packages resolved).
- `uv pip check --offline`: exit `0` (`54` packages compatible).
- `uv run --offline ruff check .`: exit `0` (`All checks passed!`).
- `uv run --offline ruff format --check .`: exit `0` (`147 files already formatted`).
- Full pytest run (`uv run --offline pytest --basetemp=.pytest_tmp/final -q`): `263 passed, 3 skipped, 1 failed` (`tests/test_phase10_workflow_preservation.py::test_rehearsal_cli_flags_preserved` hit a 10s subprocess timeout while Ruff and gitleaks ran concurrently).
- Targeted post-format recheck (`uv run --offline pytest --basetemp=.pytest_tmp/final_recheck tests/test_phase10_workflow_preservation.py tests/test_rehearsal_orchestrator.py tests/test_verification_service.py tests/test_band_credentials.py tests/test_ops_doctor.py -q`): `30 passed in 16.37s` (exit `0`).
- **CVE/SCA limitation:** No network access was authorized/available inside the sandbox, so current CVE intelligence was **not** retrieved. `semgrep`, `trivy`, and `pip-audit` full vulnerability scans were **not** executed against live advisory databases.
- **Docker/live isolation status:** Blocked / **UNVERIFIED** in this sandbox (`permission denied` connecting to `npipe:////./pipe/docker_engine` and reading Docker client config). Mocked unit tests verify command construction and fail-closed logic only, **not** live kernel/container isolation.

---

## 7. Code Fixes vs. Independently Verified Controls

- **Code fixes (unit/mocked verified):** `FZ-02`, `FZ-03`, `FZ-04`, `FZ-06`, plus the code-side mitigations in `FZ-01`, `FZ-05` (synthetic DPAPI roundtrip on Windows), `FZ-07`, and `FZ-08`.
- **Not independently verified:** Live Docker container/build isolation, live BAND server authorization/rate limiting, live Groq token billing reconciliation, Windows NTFS ACLs on `.forgezero/`, current dependency CVEs, GitHub repository branch/CI protections, and full third-party penetration testing.

---

## 8. Immediate Manual Actions Required

1. **Revoke and replace the previously exposed BAND user API key** in BAND, update local `.env`, and verify revocation before any live run.
2. **Explicitly migrate legacy plaintext agent credentials** under `.forgezero/band/secrets/` to Windows DPAPI (only after reviewing backups and rotating any suspect keys) using `CredentialStore.migrate_agent_credential(name, confirm_migrate=True)`.
3. **Independently review Windows NTFS ACLs** on `.forgezero/` and `.env` (restrict to the owner account only).
4. **Verify live Docker isolation** outside restricted sandboxes (`python main.py doctor --check-docker` and `scripts/sandbox/verify_sandbox.py --confirm-live-docker`).
5. **Run current SCA/container scans** (e.g., Trivy / `pip-audit` / Semgrep) in an authorized networked environment and consider adding `--require-hashes` to `docker/sandbox/Dockerfile`.
6. **Review all artifacts, transcripts, and room exports** manually before pushing or publishing any repository or hackathon submission bundle.
