# ForgeZero — Phase 8: Working Self-Healing & Recovery

**Project:** ForgeZero — Autonomous Self-Healing Software Factory  
**Date:** 2026-12-19  
**Status:** **COMPLETE** (`IMPLEMENTED`, `UNIT TESTED`, and **`LIVE_VERIFIED`** in `.forgezero/reports/phase8_live_verify.json`: autonomous Groq `FORGE` repaired buggy Commit A -> fixed Commit B in 1 attempt inside real Docker, passing both acceptance and `T-000` regression suites; `SandboxPolicy().allow_execution` remains `False`).

---

## 1. Objective & Phase Status

Phase 8 connects Phase 5 coding tools, Phase 6 task tracking, and Phase 7 independent exact-commit verification into a bounded, crash-recoverable self-healing repair loop under `src/forgezero/repair/`.

- **Repair & Checkpoint Models (`src/forgezero/repair/models.py`):** `IMPLEMENTED` / `UNIT TESTED`
- **Atomic Checkpoint Store (`src/forgezero/repair/store.py`):** `IMPLEMENTED` / `UNIT TESTED`
- **FORGE Repair Worker (`src/forgezero/repair/repairer.py`):** `IMPLEMENTED` / `UNIT TESTED` (mocked `FunctionModel` + real temp Git repo)
- **Self-Healing & Recovery Loop (`src/forgezero/repair/loop.py`):** `IMPLEMENTED` / `UNIT TESTED` (acceptance + regression checks, retry/stall/budget bounds, crash `resume()`)
- **Proof Script (`scripts/repair/verify_repair.py`):** `IMPLEMENTED`, `UNIT TESTED`, and `LIVE_VERIFIED` (`--confirm-live-docker --check-groq-repair` passed in `.forgezero/reports/phase8_live_verify.json`; uses `include_exec_tools=False` on `FORGE` tool registry to fit Groq's 8,000 TPM free-tier limit, with `max_tool_calls_per_request=10` and `max_output_tokens=1024`).

---

## 2. Skills Discovered, Read, and Applied

| Skill | Status | How It Influenced Phase 8 |
| :--- | :--- | :--- |
| `python` / `python-packaging` | Read & Applied | Kept `src/forgezero/repair/` Python 3.13 typed with zero new PyPI dependencies (`uv.lock` preserved). |
| `architecture` | Read & Applied | Separated checkpoint models (`models.py`), atomic JSON store (`store.py`), FORGE repair worker (`repairer.py`), and loop orchestrator (`loop.py`). |
| `stride-analysis-patterns` / `threat-mitigation-mapping` | Read & Applied | Enforced separation of duties (FORGE cannot touch SENTINEL tests or self-verify), Git `HEAD` verification, unchanged-SHA stall detection, and secret redaction. |
| `test-driven-development` | Read & Applied | Added 8 focused unit tests covering regression catches, retry exhaustion, stall detection, `EXECUTION_BLOCKED` honesty, and crash/restart `resume()`. |
| `api-integration` | Read & Applied | Reused Phase 2 `InferenceGateway` (`groq:openai/gpt-oss-20b`), Phase 5 `FORGE` tools, Phase 6 `TaskTracker`, and Phase 7 `SentinelVerifier`. |
| `systematic-debugging` | Read & Applied | Guided deterministic defect-signature hashing (`_defect_signature`) and checkpoint-before-repair ordering. |

**Excluded by context-budget limits (not read):** `error-handling-patterns`, `secrets-management`, `verification-before-completion`, `python-testing-patterns`, `async-python-patterns`, `multi-agent-architecture`, `container-security-hardening`, `git-advanced-workflows`.

---

## 3. Step 0 Workspace & Prerequisite State

- **Phases 0–7 on disk:** Verified `src/forgezero/` modules (`paths.py`, `sandbox.py`, `sandbox_policy.py`, `env.py`, `inference/`, `band/`, `agents/`, `tools/`, `planning/`, `verification/`) and `.forgezero/reports/phase1_live_verify.json` through `phase6_live_verify.json`.
- **Baseline suite:** `164 passed, 3 skipped`, `All checks passed!`, `76 files already formatted`, `uv lock --check` clean.
- **3 Prerequisite Checks:** Confirmed fixed on disk (`ruff --cache-dir` after subcommand in `sandbox.py`, `SENTINEL`-only `record_verification` in `tracker.py`, `git_repo_workspace` / snapshot handling in `registry.py`).

---

## 4. Lean Self-Healing Design & State Machine

```text
  INIT ──(initial check)──> APPROVED ──> REPAIRED_AND_VERIFIED
   │                          │
   │ (EXECUTION_BLOCKED)      ▼ (REJECTED + DefectReport)
   ▼                    WAITING_FOR_REPAIR <──────────────────────┐
EXECUTION_BLOCKED             │                                   │
                              ├─(attempts_used >= max_attempts)──> REPAIR_EXHAUSTED
                              ├─(ForgeRepairer no_change / same SHA)──> STALLED_NO_CHANGE
                              ▼ (new commit SHA)
                        REPAIR_COMMITTED ──(resume skips repairer)──> VERIFYING
                                                                          │
                                          ┌──(acceptance + regressions ok)┼──(failed)──┐
                                          ▼                                            ▼
                                REPAIRED_AND_VERIFIED                    repeated sig? -> STALLED_NO_CHANGE
                                                                         else -> WAITING_FOR_REPAIR
```

- **Atomic Checkpointing (`RepairStore`):** Persists `RepairRunState` JSON under `.forgezero/repairs/<run_id>.json` via `tempfile.mkstemp` + `os.fsync` + `os.replace`, saving **before** calling `ForgeRepairer` so crashes never reset `attempts_used`.
- **Restart Recovery (`SelfHealingLoop.resume`):** Terminal states return idempotently; `REPAIR_COMMITTED` and `VERIFYING` skip `attempt_repair` and jump straight to SENTINEL verification on `current_commit_sha`; `INTERRUPTED` requires explicit `retry_interrupted=True`.
- **Regression Gate:** Every candidate repair commit is verified against both `acceptance_suite` and all `regression_suites` on the exact same `commit_sha` snapshot before `TaskTracker.record_verification(..., verifier=SENTINEL)` is called.

---

## 5. Security & Honesty Controls

- **Separation of Duties:** FORGE's `ToolRegistry` cannot access SENTINEL's `.sentinel_tests/` or call `TaskTracker.record_verification`.
- **No Fake Retries:** `EXECUTION_BLOCKED` and `EXECUTION_UNAVAILABLE` stop immediately with 0 repair attempts and leave `TaskTracker` as `SUBMITTED`.
- **SHA & Secret Hygiene:** `ForgeRepairer` verifies actual Git `HEAD` advanced and rejects mismatched claimed SHAs; all summaries, errors, and checkpoints are redacted via `sanitize_error_message`.
- **Fail-Closed Gate:** `SandboxPolicy().allow_execution` remains `False` by default.

---

## 6. Validation & Test Results

| Check | Outcome | Evidence |
| :--- | :--- | :--- |
| `uv lock --check` | `PASS` | `Resolved 55 packages in 1ms` |
| `uv run --no-sync python --version` | `PASS` | `Python 3.13.18` |
| `uv run --no-sync ruff check src tests scripts` | `PASS` | `All checks passed!` |
| `uv run --no-sync ruff format --check src tests scripts` | `PASS` | `85 files already formatted` |
| `uv run --no-sync pytest -q -rs --basetemp=.pytest_tmp` | `PASS` | `172 passed, 3 skipped in 19.32s` (includes 8 new Phase 8 tests) |
| `uv run --no-sync python scripts/repair/verify_repair.py` | `PASS` | Offline default `EXECUTION_BLOCKED` + `UNIT/LOCAL_SMOKE_ONLY` recovery `REPAIRED_AND_VERIFIED` (`repairer_calls_on_resume=0`) |
| Live Autonomous Groq Repair (`--confirm-live-docker --check-groq-repair`) | `LIVE_VERIFIED` | `.forgezero/reports/phase8_live_verify.json`: `state="REPAIRED_AND_VERIFIED"`, Commit A `d9a34e55e3c9` -> Commit B `9c9126f96173`, `attempts_used=1`, `task_status="VERIFIED"`, `handoff_count=3`, regression `T-000` `APPROVED`, Groq `1` req / `6672` tokens / `9.083s`; offline recovery smoke `REPAIRED_AND_VERIFIED` (`repairer_calls_on_resume=0`) |

Skipped tests (pre-existing Windows sandbox permissions):
1. `tests/test_sandbox.py:103` (`WinError 1314` symlink privilege)
2. `tests/test_sandbox.py:137` (NTFS junction permission/target exists)
3. `tests/test_tools_workspace.py:80` (NTFS junction permission/target exists)

---

## 7. Files Created

- [src/forgezero/repair/\_\_init\_\_.py](../src/forgezero/repair/__init__.py)
- [src/forgezero/repair/models.py](../src/forgezero/repair/models.py)
- [src/forgezero/repair/store.py](../src/forgezero/repair/store.py)
- [src/forgezero/repair/repairer.py](../src/forgezero/repair/repairer.py)
- [src/forgezero/repair/loop.py](../src/forgezero/repair/loop.py)
- [scripts/repair/verify_repair.py](../scripts/repair/verify_repair.py)
- [tests/test_repair_models_and_store.py](../tests/test_repair_models_and_store.py)
- [tests/test_repair_repairer.py](../tests/test_repair_repairer.py)
- [tests/test_repair_loop.py](../tests/test_repair_loop.py)
- [docs/PHASE_8.md](./PHASE_8.md) (only new Markdown file)

---

## 8. Live Verification Commands (Outside Sandbox) & Phase 9 Handover

Run from the workspace root in a normal PowerShell terminal:

```powershell
$env:UV_CACHE_DIR = ".uv_cache"
uv run --no-sync python scripts/repair/verify_repair.py --confirm-live-docker --write-report .forgezero/reports/phase8_live_verify.json
uv run --no-sync python scripts/repair/verify_repair.py --confirm-live-docker --check-groq-repair --dotenv .env --write-report .forgezero/reports/phase8_live_verify.json
```

**Status (2026-12-21):** **`LIVE_VERIFIED`** in `.forgezero/reports/phase8_live_verify.json` (`repair_mode: groq_autonomous`, `REPAIRED_AND_VERIFIED`, `attempts_used: 1`, `task_status: VERIFIED`, `6672` tokens, `9.083s`). Added `tpm_tier` configuration support on `ForgeRepairer`, `dirty_working_tree` tracking on stalled attempts in `SelfHealingLoop`, and expanded `tests/test_repair_loop.py` to explicitly test `retry_interrupted`, repeated-defect `STALLED_NO_CHANGE`, dirty-tree preservation, and secret redaction. Latest full suite: **`217 passed, 3 skipped`**.
