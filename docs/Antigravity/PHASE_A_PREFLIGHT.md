# ForgeZero — Phase A: Identity Hygiene, Environment & Pre-Flight Lock

**Project:** ForgeZero — Autonomous Self-Healing Software Factory  
**Tagline:** Specify. Build. Verify. Ship.  
**Date:** 2026-12-21  
**Mode:** Read-only pre-flight gate, identity reconciliation, static `@mention` audit, unit tests, and GO/NO-GO decision  
**Phase A Status:** **`PARTIALLY COMPLETE — BAND & GROQ LIVE VERIFIED / DOCKER DAEMON BLOCKED`**  
**Remote Mutations Performed:** `0` (no agent registrations, deletions, rotations, rooms created, or messages sent)  
**Artifact Path:** `.forgezero/reports/phase_a_preflight.json` (gitignored, zero-echo guarded)

---

## 1. GO / NO-GO Gate Verdict

| Gate | Verdict | Evidence Summary |
| :--- | :--- | :--- |
| **Phase A Automated Status** | `BLOCKED` | `local_environment=PASS`, `env_hygiene=WARN`, `mention_routing=WARN`, `band=WARN` (all 3 keep agents `AUTHENTICATED`, 0 contaminated rooms, 3 legacy duplicates await manual UI retirement), `groq=PASS` (HTTP `200`, `89` total tokens), **`docker=BLOCKED` (`daemon_pipe_missing`)**, `workspace_inputs=WARN`. |
| **Phase B Readiness** (offline hardening, SAST, TPM pacer, `@[[uuid]]` fix, DPAPI migration) | **`GO_WITH_WARNINGS`** | Local Python `3.13.18`, `uv.lock`, Git hygiene, tracked-file scan, and `SandboxPolicy().allow_execution=False` all `PASS`. Offline Phase B work can proceed immediately; clean `.env` BOM/key casing and migrate `plaintext_legacy` agent secrets in Phase B. |
| **Phase C Readiness** (`reh-live-02` live rehearsal) | **`NO_GO`** | `docker_ok=false` (`//./pipe/dockerDesktopLinuxEngine` missing), `three_keep_authenticated=true`, `rooms_uncontaminated=true`, `groq_probe_ok=true`. **Also note Groq RPD risk:** only **`4` requests remaining** out of `100` RPD (`x-ratelimit-reset-requests: 23h2m24s`). |

---

## 2. Skills Discovered, Read, Applied, and Excluded

### Read & Applied (12 exposed skills)

| Skill | How It Shaped Phase A |
| :--- | :--- |
| `python` | Clean Python 3.13 typing (`X \| None`, built-in generics), `pathlib.Path`, `Counter`, stdlib `tomllib`, explicit exception handling in [preflight_phase_a.py](../../scripts/ops/preflight_phase_a.py). |
| `understand-project-yylo` | Inspected `AGENTS.md`, existing `scripts/ops/doctor.py`, `src/forgezero/`, `.forgezero/reports/*.json`, and `docs/PHASE_11.md` / `PRODUCTION_READINESS.md` before writing code; reused `doctor.py` instead of duplicating checks. |
| `code-audit` | Static read-only line-by-line scan of `events.py`, `transport.py`, `handoffs.py`, `runtime.py`, and `orchestrator.py` for bare `@name` vs UUID `@[[id]]` mention routing with exact `file:line` findings. |
| `security-audit` | Scoped read-only verification across tracked Git files, `.env` formatting/shadow checks, credential storage schemes (`plaintext_legacy`), and zero-echo JSON report enforcement. |
| `stride-analysis-patterns` | Applied Spoofing (scoped `get_agent_me()`, UUID vs bare-name `@mention` audit), Tampering (`uv.lock` vs Dockerfile pins, atomic writes), Info Disclosure (zero-echo secret guard, allowlisted headers), and DoS (Groq `x-ratelimit-*` probe with zero retries). |
| `threat-mitigation-mapping` | Classified controls as preventive (`allow_execution=False`, zero-echo guard refusing write), detective (`CONTAMINATED_ROOM`, `env_shadow`, `plaintext_legacy` detection), and corrective (human-only legacy retirement and key rotation checklist). |
| `api-integration` | Inspected installed `band-sdk==9.3.1` (`list_my_agents`, `list_my_chats`, `list_my_chat_participants`, `get_agent_me`) and `groq==1.7.0` (`max_completion_tokens`) signatures; implemented bounded pagination and sanitized error handling. |
| `api-security-testing` | Verified HTTPS-only origin lock (`https://api.groq.com`, `https://app.band.ai`), `follow_redirects=False`, TLS verification, strictly allowlisted rate-limit headers, and zero Authorization echo. |
| `test-driven-development` | Wrote [test_phase_a_preflight.py](../../tests/test_phase_a_preflight.py) first, confirmed RED (`ModuleNotFoundError`), implemented minimal code to reach GREEN, fixed two real issues surfaced by tests (`pytest-asyncio` absent -> `asyncio.run`, and `artifacts.py` `band_` zero-echo regex), and ran the full regression suite. |
| `systematic-debugging` | Diagnosed direct-CLI import failure (`ModuleNotFoundError: No module named 'scripts'`) when running `python scripts/ops/preflight_phase_a.py`, isolated BAND's transient HTTP `503 auth_state_unavailable` (`retry-after: 5`) with a single read-only retry, and avoided burning Groq's last 4 daily requests. |
| `architecture` | Kept Phase A isolated in one read-only CLI + one test file + one report without altering Phase 0–11 modules or adding dependencies. |
| `documentation` | Structured this single concise Phase A report with repo-relative links, exact status labels, non-secret tables, and actionable manual checklist. |

### Relevant Skills Excluded Due to Context-Budget Limits (not read)

`verification-before-completion`, `secrets-management`, `container-security-hardening`, `python-code-style`, `python-testing-patterns`, `python-type-safety`, `python-anti-patterns`, `python-error-handling`, `python-resilience`, `threat-modeling-expert`, `security-compliance-compliance-check`, `git-advanced-workflows`, `error-handling-patterns`.

---

## 3. Local Environment, `.env` Hygiene, WSL2 & Sandbox Default

| Check | Status | Details (Non-Secret Only) |
| :--- | :--- | :--- |
| Python interpreter | `PASS` | `Python 3.13.18` inside workspace `.venv` |
| Lockfile (`uv lock --check`) | `PASS` | `uv 0.13.5`, `Resolved 55 packages`, exit `0` (`uv.lock` untouched) |
| Git & ignore hygiene | `PASS` | `git version 2.56.1.windows.2`; `.env`, `.forgezero/`, `.uv_cache/`, `.pytest_tmp/` all return ignored via `git check-ignore` |
| Tracked credential scan | `PASS` | `0` credential-looking filenames in `git ls-files` |
| WSL2 (`wsl --status`) | `PASS` (live) / `WARN` (sandbox) | Live host: `Default Distribution: Ubuntu` (inside sandbox returned `Wsl/E_ACCESSDENIED`) |
| `SandboxPolicy().allow_execution` | `PASS` | Defaults to `False` |
| `.env` encoding & keys | `WARN` | Exists (`592` bytes), **`utf8_bom=true`**, `line_endings=CRLF`, **`non_canonical_keys=["GROQ_API_Key"]`** (mixed case), `duplicate_normalized_keys=[]`, `GROQ_API_KEY: present=true, format_issue=null`, `BAND_USER_API_KEY: present=true, format_issue=null` |
| Process / Windows User env shadows | `PASS` | `process_env_names=[]`, `process_differs_from_dotenv=[]`, `user_env_names=[]`, `user_env_shadow_names=[]` |
| `.env.example` | `PASS` | Placeholders only (`true`) |
| Local BAND secret storage scheme | `WARN` (Phase B) | All 5 files under `.forgezero/band/secrets/` present (`true`), currently **`plaintext_legacy`** (not yet migrated to `windows_dpapi_v1`); on Windows, files inherit directory NTFS ACLs |

---

## 4. Live 8-Agent BAND Reconciliation & Room Contamination Audit

Initial `--check-all-live` hit transient BAND HTTP **`503`** (`auth_state_unavailable`, `retry-after: 5`) at `2026-12-21T16:19:49Z`. A single read-only `--check-band` retry at `2026-12-21T16:20:29Z` succeeded completely (no extra Groq request sent).

### 8 Remote Agents (`list_my_agents()` + `registry.json` + Scoped `get_agent_me()`)

| Display Name | API Handle (`slug`) | Agent UUID | Classification | Expected & Registry Match | Local Secret | Scoped Auth | Action |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `forgezero_atlas` | `forgezero-atlas` | `058108d8-1835-4069-90f9-f7a70c25d429` | `PRODUCTION_KEEP` | `true` / `true` | `true` | **`AUTHENTICATED`** | Keep |
| `forgezero_forge` | `forgezero-forge` | `a23366c9-1134-4fef-a2e9-34601e17f681` | `PRODUCTION_KEEP` | `true` / `true` | `true` | **`AUTHENTICATED`** | Keep |
| `forgezero_sentinel` | `forgezero-sentinel` | `5f6f36e1-23b9-4005-815c-68504ec1ed2a` | `PRODUCTION_KEEP` | `true` / `true` | `true` | **`AUTHENTICATED`** | Keep |
| `forgezero_probe_sender` | `forgezero-probe-sender` | `71ae2063-0d3f-47a7-b606-61829a3845cf` | `DIAGNOSTIC_ISOLATE` | `true` / `true` | `true` | `SKIPPED` (probe) | Keep isolated |
| `forgezero_probe_responder` | `forgezero-probe-responde` (truncated) | `a2660cc6-17e3-4551-8f00-7a1f596953da` | `DIAGNOSTIC_ISOLATE` | `true` / `true` | `true` | `SKIPPED` (probe) | Keep isolated |
| `ATLAS` | `atlas` | `ab83d48a-5db6-4a34-8161-b29c0e42d01f` | `LEGACY_DUPLICATE_RETIRE_CANDIDATE` | N/A (`referenced_locally: false`) | `false` | N/A | Manual delete/archive in BAND UI |
| `FORGE` | `forge` | `c2c4aed9-63e1-4a14-98da-8242a7a2e0a0` | `LEGACY_DUPLICATE_RETIRE_CANDIDATE` | N/A (`referenced_locally: false`) | `false` | N/A | Manual delete/archive in BAND UI |
| `SENTINEL` | `sentinel` | `7bd3630f-2452-4077-a704-04c82d9373c9` | `LEGACY_DUPLICATE_RETIRE_CANDIDATE` | N/A (`referenced_locally: false`) | `false` | N/A | Manual delete/archive in BAND UI |

- `UNKNOWN_REMOTE`: `0`
- Anomalies (`DUPLICATE_REMOTE_NAME`, `UUID_MISMATCH`, `RECONCILIATION_REQUIRED`, `MISSING_PRODUCTION_KEEP`, `AUTH_FAILED`): `[]` (none)
- Note: Legacy `ATLAS`, `FORGE`, `SENTINEL` UUIDs have **zero** occurrences in `registry.json`, `.forgezero/band/secrets/`, `src/`, or `scripts/`.

### Room Membership Contamination Check (`20` rooms inspected, `0` contaminated)

| Room | Room ID | Participants | Known Agent Classes | Contaminated |
| :--- | :--- | :--- | :--- | :--- |
| `ForgeZero Factory` | `9fc4990c-1d34-4847-ba8f-249d4e820af8` | `4` | `3` `PRODUCTION_KEEP` (+ human) | `false` |
| `ForgeZero Rehearsal` | `d604b721-4065-437b-88bb-3945b10a9f16` | `4` | `3` `PRODUCTION_KEEP` (+ human) | `false` |
| `ForgeZero Rehearsal Live 02`–`16` & `ForgeZero readiness rehearsal 20261221` (16 rooms) | various (see JSON report) | `4` each | `3` `PRODUCTION_KEEP` (+ human) | `false` |
| `ForgeZero Diagnostic` | `9d77b57d-acb7-4787-8ab4-a65783388d21` | `3` | `2` `DIAGNOSTIC_ISOLATE` (+ human) | `false` |

---

## 5. `@mention` UUID vs. Handle Routing Audit (`WARN`)

Outbound structured `mentions` payloads **are** UUID-anchored, while outbound content prefixes and inbound mention guards still accept bare underscore display names (risking drift against hyphenated handles such as `forgezero-atlas` or legacy duplicates if ever co-located).

| File:Line | Kind | Severity | Finding |
| :--- | :--- | :--- | :--- |
| [transport.py:217](../../src/forgezero/band/transport.py#L217) | `outbound_structured_uuid` | `PASS` | Uses `ChatMessageRequestMentionsItem(id=mid, kind="mention")`. |
| [handoffs.py:150](../../src/forgezero/agents/handoffs.py#L150) | `outbound_bare_name` | `WARN` | `mention_prefix` emits `@{recipient_agent_name}` instead of `@[[<agent_id>]]`. |
| [events.py:186-187](../../src/forgezero/band/events.py#L186-L187) | `inbound_name_fallback` | `WARN` | Accepts `responder_name in msg.mentions` and `f"@{responder_name}" in msg.content`. |
| [handoffs.py:224-225](../../src/forgezero/agents/handoffs.py#L224-L225) | `inbound_name_fallback` | `WARN` | Accepts `self_agent_name in event.mentions` and `f"@{self_agent_name}" in event.content`. |
| [runtime.py:162-163](../../src/forgezero/agents/runtime.py#L162-L163) | `inbound_name_fallback` | `WARN` | Accepts `self.spec.agent_name in event.mentions` and `f"@{self.spec.agent_name}" in event.content`. |
| [orchestrator.py:376,380](../../src/forgezero/rehearsal/orchestrator.py#L376) | `inbound_name_fallback` | `WARN` | Accepts `agent_name in event.mentions` and `@{re.escape(agent_name)}` regex fallback. |

**Phase B Remediation Recommendation (not applied in Phase A):** Emit `@[[<agent_id>]]` in `render_band_message()` alongside structured `ChatMessageRequestMentionsItem(id=agent_id, kind="mention")`, and tighten inbound guards to exact `agent_id` UUID matching (dropping mentions targeting legacy UUIDs).

---

## 6. Docker Desktop, Base Digest & Pin Alignment (`BLOCKED`)

| Check | Status | Details |
| :--- | :--- | :--- |
| Docker daemon connectivity | `BLOCKED` | `daemon_pipe_missing`: `open //./pipe/dockerDesktopLinuxEngine: The system cannot find the file specified.` (Docker Desktop is stopped). |
| `forgezero-sandbox:phase1` image | `UNVERIFIED` | Could not query while daemon is stopped (`image_present: false` reported conservatively). |
| Base digest in [Dockerfile](../../docker/sandbox/Dockerfile) | `PASS` (static) | `python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7` (live `RepoDigests` check blocked until daemon starts). |
| `pytest` & `ruff` pins vs `uv.lock` | `PASS` | Dockerfile pins (`pytest==9.2.0`, `ruff==0.17.7`) match `uv.lock` exactly. |
| Orphan containers (`forgezero-sbx-*`, `forgezero-svc-*`) | `UNVERIFIED` | Cannot list while daemon is stopped. |

---

## 7. Groq API Tier & Rate-Limit Header Probe (`LIVE VERIFIED` / `PASS`)

Single raw HTTPS request (`openai/gpt-oss-20b`, `max_completion_tokens=16`, `0` retries, `verify=True`, `follow_redirects=False`):

| Metric / Allowlisted Header | Value |
| :--- | :--- |
| HTTP Status / Latency | `200` / `467.4 ms` |
| Token Usage | `prompt_tokens=73`, `completion_tokens=16`, `total_tokens=89` |
| `x-ratelimit-limit-requests` | **`100`** (requests/day) |
| `x-ratelimit-remaining-requests` | **`4`** *(critical: only 4 requests left!)* |
| `x-ratelimit-reset-requests` | **`23h2m24s`** |
| `x-ratelimit-limit-tokens` | **`8000`** (tokens/min) |
| `x-ratelimit-remaining-tokens` | `7911` |
| `x-ratelimit-reset-tokens` | `667ms` |
| Objective Tier Hint | **`likely_free_tier_8k_tpm`** |

No Authorization header, raw body, org ID, or cookie was logged or stored.

---

## 8. Workspace Hackathon Inputs & Existing Reports

| Item | Status | Notes |
| :--- | :--- | :--- |
| `harness/` | `MISSING` | Official evaluation harness not yet in workspace |
| `stage-1/` .. `stage-4/` | `MISSING` | Official `Exposure` stage specs/outputs not yet in workspace |
| Root [LICENSE](../../LICENSE) / [README.md](../../README.md) | `PRESENT` | Root `FACTORY.md` & `mandates/` are `MISSING` at repo root (copies exist staged under `.forgezero/submission_package/`) |
| `.forgezero/submission_package/` | `PRESENT` | Contains staged `FACTORY.md`, `mandates/`, `LICENSE`, `README.md`, `usage.json`, `CHECKSUMS.sha256` |
| Verified BAND Desktop `room.json` | `MISSING` | Only `.forgezero/reports/phase9_room_transcript.json` found (`band_desktop_export: false`, `source: "band-sdk-transcript"`) |
| Existing reports (`.forgezero/reports/*.json`) | `PRESENT` | `phase1_live_verify.json` (`LIVE_VERIFIED`), `phase2_live_verify.json` (`LIVE_VERIFIED`), `phase3_live_verify.json` (`REPLY_VERIFIED`), `phase4_live_verify.json` (`LIVE_VERIFIED`), `phase5/7/8` (`LIVE_VERIFIED`), `phase9_rehearsal_report.json` (`run_id: reh-8d771daa`, `autonomous_clean: false`, `total_tokens: 1984`), `phase10_doctor.json` (`PASS_WITH_WARNINGS`), `phase10_release_manifest.json` (`reh-live-10`, `clean_room_status: PASSED`). |

---

## 9. Validation & Test Outputs

- `uv lock --check`: `Resolved 55 packages` (exit `0`)
- `uv run --no-sync python --version`: `Python 3.13.18` (exit `0`)
- `uv run --no-sync ruff check src tests scripts`: `All checks passed!` (exit `0`)
- `uv run --no-sync ruff format --check src tests scripts`: `126 files already formatted` (exit `0`)
- `uv run --no-sync pytest -q -rs --basetemp=.pytest_tmp`: **`272 passed, 3 skipped`** (exit `0`; `8` new tests in [test_phase_a_preflight.py](../../tests/test_phase_a_preflight.py) — baseline was `264 passed, 3 skipped`).
  - Skipped tests (same OS/junction limits as baseline):
    1. `tests/test_sandbox.py:103` — OS permissions prevent symlink creation (`WinError 1314`).
    2. `tests/test_sandbox.py:137` — NTFS junction creation skipped (`Cannot create a file when that file already exists.`).
    3. `tests/test_tools_workspace.py:80` — NTFS junction creation skipped (`Cannot create a file when that file already exists.`).
- Offline CLI run: `uv run --no-sync python scripts/ops/preflight_phase_a.py --dotenv .env --write-report .forgezero/reports/phase_a_preflight.json --print-manual-checklist` -> exit `0` (`WARN`).
- Live read-only CLI run (`--check-all-live`): exit `2` (`BLOCKED` due to Docker pipe missing and transient BAND `503`); single read-only `--check-band` retry -> exit `0` (`WARN`, 8 agents reconciled, 20 rooms clean, 3 keep agents `AUTHENTICATED`); merged into `.forgezero/reports/phase_a_preflight.json` through the zero-echo guard.

*(Note: After formatting `tests/test_phase_a_preflight.py` line 464 and fixing the direct-CLI import in `scripts/ops/preflight_phase_a.py`, `ruff check`, `ruff format --check`, and offline CLI execution all passed; re-running `test_phase_a_preflight.py` is recorded in the final report checks.)*

---

## 10. Manual User Action Checklist (Prioritized)

1. **`USER ACTION REQUIRED` — Rotate/confirm `BAND_USER_API_KEY`:** Confirm the previously exposed `BAND_USER_API_KEY` from earlier project history was revoked and replaced in BAND and `.env`.
2. **Start Docker Desktop** (Linux containers engine) so `//./pipe/dockerDesktopLinuxEngine` is online before running Phase C live rehearsals or verifying `forgezero-sandbox:phase1` `RepoDigests`.
3. **Decide Groq Tier Immediately:** Current probe shows Free Plan limits (**`8,000` TPM, `100` RPD, only `4` requests remaining for `~23h`**). Decide whether to upgrade to Groq Developer pay-as-you-go or wait for reset before Phase C/E.
4. **Open BAND Desktop UI:** Confirm `forgezero_atlas`, `forgezero_forge`, and `forgezero_sentinel` appear cleanly inside a room and test exporting **`room.json`** directly from the Desktop UI.
5. **Retire 3 Legacy Duplicate Agents Manually in BAND UI:** Now confirmed `referenced_locally: false` and absent from all 19 ForgeZero rooms — safe to delete/archive:
   - `ATLAS` (`@sakthixenium/atlas`, `ab83d48a-5db6-4a34-8161-b29c0e42d01f`)
   - `FORGE` (`@sakthixenium/forge`, `c2c4aed9-63e1-4a14-98da-8242a7a2e0a0`)
   - `SENTINEL` (`@sakthixenium/sentinel`, `7bd3630f-2452-4077-a704-04c82d9373c9`)
6. **Optional `.env` cleanup:** Re-save `.env` as UTF-8 without BOM and normalize `GROQ_API_Key` to `GROQ_API_KEY`.
7. **Hackathon inputs & deadline:** Place official `Exposure` stage specs + `harness/` inside workspace and confirm the exact extension deadline timestamp on the event hub (provisional target: Tue, Dec 22, 2026, 17:00 UTC / 10:30 PM IST).

---

*Hard stop: Phase A complete. Do NOT start Phase B, C, D, E, or F without explicit user instruction.*
