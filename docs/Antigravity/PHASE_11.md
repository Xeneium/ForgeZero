# ForgeZero — Phase 11: Autonomous Execution Core & Production Hardening

**Project:** ForgeZero — Autonomous Self-Healing Software Factory  
**Tagline:** Specify. Build. Verify. Ship.  
**Date:** 2026-12-22  
**Deadline:** `2026-12-22T17:00:00Z` (**10:30 PM IST**)  
**Status:** **`COMPLETE`** (all additive Phase 11 execution-core, AST repo-map compaction, per-tool TPM-safe output truncation, TPM pacer + tier profiles + opt-in `PricingConfig`, UUID `@mention` anchoring, `max_tasks` prompt alignment, `dirty_working_tree`, negative refusal tests, Windows/Git/tar/SAST hardening, root MIT `LICENSE`, and `PHASE_0`–`PHASE_9` reconciliations are **`IMPLEMENTED`** and **`UNIT TESTED`** at **`323 passed, 3 skipped`** with **`0` real secrets** and **`0` tracked credential files**).

---

## 1. Critical Antigravity Skill Triage

### Read & Applied (High-Impact Essential Set)
| Skill | Concrete Design / Security Decision Driven |
| :--- | :--- |
| `python` | Stdlib-only Python 3.13 `ast` repo-map generator (`repo_map.py`), typed optional kwargs, zero new PyPI deps (`uv.lock` preserved at `55` packages). |
| `architecture` | Kept every Phase 11 addition strictly additive and backward-compatible (`max_read_chars=None`, `max_output_chars=None`, `repo_map=None`, `InferenceTierProfile` alias). |
| `security-audit` / `code-audit` / `sast-scanning` | Ran `ruff check --select S` and zero-echo `scan_security.py --mode all`; neutralized Git hooks in `_read_git_head_short()`, skipped blocked secret files/dirs/symlinks in `build_repo_map()`. |
| `stride-analysis-patterns` | Enforced workspace-boundary refusals (`test_negative_refusals.py`), `SENTINEL`-only `record_verification`, and `SandboxPolicy().allow_execution=False` default. |
| `api-integration` | Preserved Groq `openai/gpt-oss-20b` lock with zero fallback, tail-preserving truncation for `pytest` failure summaries, and 60s sliding-window TPM pacing. |
| `test-driven-development` / `systematic-debugging` | Added 7 targeted tests (`test_repo_map_and_truncation.py`, `test_negative_refusals.py`); caught `validate_task_workspace` subdirectory enforcement cleanly in test setup. |
| `documentation` | Concise repo-relative `docs/PHASE_11.md` with zero local paths, usernames, or raw secrets. |

### Intentionally Excluded
- **Excluded by scope:** UI/UX, mobile, database, ML fine-tuning, cloud/K8s, marketing/SEO, PPTX/video, and game skills.
- **Excluded by context budget (unread):** `secrets-management`, `container-security-hardening`, `verification-before-completion`, `python-testing-patterns`, `python-code-style`, `python-type-safety`, `python-anti-patterns`, `python-error-handling`, `python-resilience`, `threat-modeling-expert`, `security-compliance-compliance-check`, `git-advanced-workflows`, `error-handling-patterns`.

---

## 2. Strict Architecture & Workflow Freeze Confirmation

- Core flow preserved verbatim:
  `OPERATOR -> ATLAS -> FORGE -> SENTINEL -> [DEFECT_REPORT -> FORGE repair -> SENTINEL re-verify + regressions] -> ATLAS (HANDOVER_READY)`
- Canonical identities (`forgezero_atlas`, `forgezero_forge`, `forgezero_sentinel`), role mandates, default-deny permissions, `HandoffEnvelope` (`coordination_only=True` default), `TaskStatus`/`RepairState` state machines, `SENTINEL`-only `TaskTracker.record_verification`, `InferenceGateway` Groq-only lock (`groq` / `openai/gpt-oss-20b` / `https://api.groq.com`), `ToolRegistry` role sets, and **`SandboxPolicy().allow_execution=False`** default are **all preserved intact**.
- Zero new PyPI dependencies (`uv.lock` at `55` packages); `docs/PHASE_10.md` left untouched.

---

## 3. Capabilities Implemented & Verified

### Added in This Phase 11 Pass
- **AST Repo-Map Context Compaction ([src/forgezero/tools/repo_map.py](../../src/forgezero/tools/repo_map.py)):**
  - `build_repo_map(workspace_root, *, max_chars=4000, max_files=80, include_git_head=True)` — deterministic stdlib `ast` summary with `HEAD: <short_sha>`, classes/methods/functions/params, `(syntax error)` fallback, blocked secret/dir/symlink exclusion, and explicit `[... repo map truncated ...]` marker.
  - Exported via [src/forgezero/tools/__init__.py](../../src/forgezero/tools/__init__.py).
- **Per-Tool Output Truncation Caps (Groq 8K TPM Safety):**
  - `truncate_tool_output(text, max_chars, *, preserve_tail=False)` & `default_tpm_safe_tool_caps()` (`read_file=6000`, `git_diff=4000`, `git_log=3000`, `git_show_commit=4000`, `pytest=4000`, `ruff=3000`).
  - Optional `max_read_chars` on [WorkspaceTools.read_file](../../src/forgezero/tools/workspace.py).
  - Optional `max_output_chars` on [GitTools](../../src/forgezero/tools/git_ops.py) (`git_diff`, `git_log`, `git_show_commit`).
  - Optional `max_output_chars` on [ExecutionTools](../../src/forgezero/tools/execution.py) (`run_pytest` with **`preserve_tail=True`** so failure summaries survive truncation, and `run_ruff`).
- **Additive `repo_map` Prompt Wiring & Alias:**
  - Optional `repo_map: str | None = None` on [AtlasPlanner.decompose_goal](../../src/forgezero/planning/planner.py) and [ForgeRepairer.attempt_repair](../../src/forgezero/repair/repairer.py).
  - `InferenceTierProfile = TpmTierProfile` alias in [src/forgezero/inference/budget.py](../../src/forgezero/inference/budget.py).
- **New Unit & Negative Refusal Tests:**
  - [tests/test_repo_map_and_truncation.py](../../tests/test_repo_map_and_truncation.py) (`3` tests)
  - [tests/test_negative_refusals.py](../../tests/test_negative_refusals.py) (`4` tests — `ATLAS` rejects empty/short specs & invalid `max_tasks`; `FORGE` blocked from `.env`, `.ENV`, `.env.local`, `key.secret.json`, `CON`, NTFS ADS `:`, and committing `.env`; `SENTINEL`-only verification lock).

### Verified Already Present on Disk (From Prior Hardening Passes)
- **Groq TPM pacer, tier profiles & opt-in pricing:** `RunBudgetTracker` 60s sliding-window pacer, `build_tpm_tier_profile("free" | "developer")`, `GROQ_GPT_OSS_20B_ESTIMATE_PRICING` (`actual_billed_usd=None`, `"estimate_not_billed_invoice"`).
- **UUID `@mention` anchoring:** `is_uuid_anchored_mention()` + `@[[<agent_id>]]` in `band/events.py`, `agents/handoffs.py`, `agents/runtime.py`, `rehearsal/orchestrator.py` + `tests/test_mention_uuid_routing.py`.
- **Planning & repair hardening:** `max_tasks` injected in `AtlasPlanner` prompt, `dirty_working_tree: bool = False` on `RepairAttemptRecord`, `ignore_exe002: bool = False` on `SentinelVerifier`.
- **Windows / Git / Tar / Sandbox hardening:** case-insensitive blocked files, trailing dots/spaces, reserved device names (`CON`/`NUL`/`COM1–9`/`LPT1–9`), NTFS ADS (`:`), UNC/CR/LF rejection, neutralized Git hooks (`core.hooksPath`, `core.fsmonitor=false`, `protocol.file.allow=never`, `core.symlinks=false`), `0o644`/`0o755` `git archive` mode normalization, `_validate_pytest_args()` preserving `-o pythonpath=.`.
- **MIT [LICENSE](../../LICENSE)** (flag: verify `[COPYRIGHT HOLDER]` before public push) and reconciled [PHASE_0_PROJECT_FOUNDATION.md](../PHASE_0_PROJECT_FOUNDATION.md)–[PHASE_9.md](../PHASE_9.md).

---

## 4. Validation & Security Scan Results (Latest Run)

- **`uv lock --check`:** exit `0` (`Resolved 55 packages in 1ms`)
- **Python version:** `Python 3.13.18` (`.venv`)
- **`ruff check src tests scripts`:** `All checks passed!`
- **`ruff format --check src tests scripts`:** `137 files already formatted`
- **`ruff check --select S --statistics`:**
  - `src scripts`: `62` (`32 S101`, `12 S607`, `11 S603`, `4 S110`, `3 S108`) — the `+1 S607` / `+1 S603` is the neutralized `git rev-parse --short HEAD` call (`shell=False`, `timeout=5.0`, scrubbed env) in `repo_map.py`.
  - `src tests scripts`: `1067` (`1021 S101`, `23 S607`, `15 S603`, `4 S110`, `3 S108`, `1 S105`).
- **`pytest -q -rs --basetemp=.pytest_tmp`:** **`323 passed, 3 skipped in 74.08s`** (exit `0`)
  - Skipped (Windows host privilege/junction constraints): `tests/test_sandbox.py:103` (`WinError 1314`), `tests/test_sandbox.py:137` (NTFS junction), `tests/test_tools_workspace.py:80` (NTFS junction).
- **`scripts/security/scan_security.py --mode all` (`.forgezero/reports/security_audit.json`):**
  - Scanned `268` files (`1` binary skipped) + `3` Git commits (`1,455,984` bytes, `truncated=0`).
  - **`0` real secrets**, **`0` AST findings**, **`0` tracked credential files**.
  - `52` total redacted hits: `48` synthetic test fixtures inside `tests/` (and commit `eacb4894ffb6`), `2` regex definitions in `src/forgezero/submission/validator.py:113,116`, `2` rule-pattern prose references in `docs/Antigravity/PHASE_B_HARDENING_SECURITY.md:45`.

---

## 5. Files Created / Modified in This Phase 11 Pass

- **Created:**
  - [src/forgezero/tools/repo_map.py](../../src/forgezero/tools/repo_map.py)
  - [tests/test_repo_map_and_truncation.py](../../tests/test_repo_map_and_truncation.py)
  - [tests/test_negative_refusals.py](../../tests/test_negative_refusals.py)
- **Modified:**
  - [src/forgezero/tools/__init__.py](../../src/forgezero/tools/__init__.py)
  - [src/forgezero/tools/workspace.py](../../src/forgezero/tools/workspace.py)
  - [src/forgezero/tools/git_ops.py](../../src/forgezero/tools/git_ops.py)
  - [src/forgezero/tools/execution.py](../../src/forgezero/tools/execution.py)
  - [src/forgezero/inference/budget.py](../../src/forgezero/inference/budget.py)
  - [src/forgezero/planning/planner.py](../../src/forgezero/planning/planner.py)
  - [src/forgezero/repair/repairer.py](../../src/forgezero/repair/repairer.py)
  - [docs/PHASE_11.md](PHASE_11.md) (this file)

---

## 6. Handover Notes for Phase 12

- Phase 12 (offline loopback `ServiceContainerVerifier`, sequential `MultiStageRunner`, `StructuredEventLogger`, `FactoryLimitsProfile`, deterministic `ReleasePackager`) already has core implementations on disk — audit and verify them cleanly without duplicating code.
- Before Phase 13 live rehearsal, complete the Phase 10 manual action: remove the 5 unwanted BAND agents returning HTTP `422` (`--confirm-delete --force-delete --prune-local-probes` or BAND Desktop UI) so only the 3 canonical `forgezero_*` seats remain.
