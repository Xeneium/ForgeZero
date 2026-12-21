# ForgeZero — Phase 7: Working Independent Verification

**Project:** ForgeZero — Autonomous Self-Healing Software Factory  
**Date:** 2026-12-19  
**Status:** **COMPLETE** (`IMPLEMENTED`, `UNIT TESTED`, and **`LIVE_VERIFIED`** in `.forgezero/reports/phase7_live_verify.json`: Groq generated `test_temp_conv.py`, Docker rejected buggy Commit A with 2 defects and approved fixed Commit B with 0 defects; `SandboxPolicy().allow_execution` remains `False`).

---

## 1. Objective & Phase Status

Phase 7 implements **SENTINEL**'s working independent verification engine under `src/forgezero/verification/` so ForgeZero can test any exact committed candidate snapshot (`commit_sha`), reject buggy commits with structured `DefectReport` evidence, and approve working commits while preserving fail-closed sandbox defaults.

- **Verification Models & Fail-Closed Invariants (`src/forgezero/verification/models.py`):** `IMPLEMENTED` / `UNIT TESTED`
- **Independent Acceptance-Test Generator (`src/forgezero/verification/test_generator.py`):** `IMPLEMENTED` / `UNIT TESTED` (mocked `FunctionModel`)
- **Exact-Commit Verifier & Handoff Helper (`src/forgezero/verification/verifier.py`):** `IMPLEMENTED` / `UNIT TESTED` (mocked `SandboxController` + real Git repos)
- **Proof Script (`scripts/verification/verify_sentinel.py`):** `IMPLEMENTED`, `UNIT TESTED`, and `LIVE_VERIFIED` (offline default `EXECUTION_BLOCKED`; live Docker + Groq run saved to `.forgezero/reports/phase7_live_verify.json`).

---

## 2. Skills Discovered, Read, and Applied

| Skill | Status | How It Influenced Phase 7 |
| :--- | :--- | :--- |
| `python` / `python-packaging` | Read & Applied | Kept `src/forgezero/verification/` Python 3.13 typed with zero new PyPI dependencies (`uv.lock` preserved). |
| `architecture` | Read & Applied | Kept verification lean (`models.py`, `test_generator.py`, `verifier.py`) reusing Phase 1–6 modules directly. |
| `stride-analysis-patterns` / `threat-mitigation-mapping` | Read & Applied | Enforced fail-closed `VerificationVerdict` invariants, exact hex SHA validation, snapshot confinement, AST hygiene, and secret redaction. |
| `test-driven-development` | Read & Applied | Added 17 focused tests covering verdict invariants, AST hygiene, Commit A rejection, Commit B approval, dirty-edit exclusion, timeout/cleanup refusal, and fail-closed `EXECUTION_BLOCKED`. |
| `api-integration` | Read & Applied | Reused Phase 2 `InferenceGateway` (`groq:openai/gpt-oss-20b`), Phase 4 `HandoffEnvelope`, and Phase 6 `TaskTracker.record_verification(..., verifier=SENTINEL)`. |
| `systematic-debugging` | Read & Applied | Guided Step 0 prerequisite verification and `-o pythonpath=.` pytest invocation on `.sentinel_tests/`. |

**Excluded by context-budget limits (not read):** `error-handling-patterns`, `secrets-management`, `verification-before-completion`, `python-testing-patterns`, `async-python-patterns`, `multi-agent-architecture`, `container-security-hardening`, `git-advanced-workflows`.

---

## 3. Step 0 Prerequisite Inspection

- **Phases 0–6 State:** All prior phase docs and `.forgezero/reports/phase1_live_verify.json` through `phase6_live_verify.json` exist on disk; baseline suite passed (`149 passed, 3 skipped`).
- **4 Known Prerequisite Bugs Checked:**
  1. `src/forgezero/sandbox.py` (`_build_operation_argv` for `ruff`): **Already fixed** (`--cache-dir=/tmp/ruff_cache` placed after `check`/`format`). For `.sentinel_tests/`, `SentinelVerifier` passes `-o pythonpath=.` in `exe.run_pytest(...)` so `/workspace` candidate modules import cleanly without modifying `SandboxController`'s base `pytest` argv.
  2. `src/forgezero/planning/tracker.py` (`record_verification`): **Already fixed** (`SENTINEL`-only verification enforced; both `FORGE` and `ATLAS` rejected).
  3. `src/forgezero/tools/registry.py`: **Already fixed** (`git_repo_workspace` supported for `SENTINEL`; `GitTools` omitted if only `.git/`-less `snapshot_dir` is given).
  4. `scripts/planning/verify_planning.py` & `scripts/tools/verify_tools.py`: **Already fixed** (`result.total_tokens`, `result.duration_seconds`, and accurate Phase 5 status classification).
- **Phase 4 `HandoffEnvelope` (`src/forgezero/agents/handoffs.py`):** Enforces `coordination_only=True` and rejects fabricated execution strings in `evidence_refs`. `build_verification_handoff` preserves `coordination_only=True` and uses safe `evidence_refs` (`commit:<sha>`, `verdict:<status>`, `tests:<sha256>`), keeping Phase 4 tests intact.

---

## 4. Lean Verification Architecture

```text
TaskItem (criteria) + Public Interface
        │
        ▼ (SentinelTestGenerator -> groq:openai/gpt-oss-20b, no tools)
GeneratedAcceptanceSuite (AST hygiene + deterministic SHA-256)
        │
        ▼ (SentinelVerifier.verify_commit(commit_sha))
GitTools.export_commit_snapshot(commit_sha, .forgezero/tmp/sentinel_snapshots/...)
        │  (dirty working-tree edits excluded)
        ├── write .sentinel_tests/test_*.py
        ▼
ExecutionTools(SandboxController, snapshot_dir)
        ├── run_pytest(["-q", "-o", "pythonpath=.", ".sentinel_tests/test_*.py"])
        └── run_ruff(["check", "--exclude", ".sentinel_tests", "--ignore", "EXE002", "."])
        │
        ├── execution_blocked / unavailable -> leave TaskTracker SUBMITTED
        ├── passed + clean -> VerificationVerdict(APPROVED) -> TaskTracker(VERIFIED) -> ATLAS
        └── failed / timeout / cleanup_ok!=True -> VerificationVerdict(REJECTED + DefectReport) -> TaskTracker(CHANGES_REQUESTED) -> FORGE
```

---

## 5. Safety Controls & Honest Limitations

- **AST Sanity Hygiene Is Not a Sandbox:** `validate_generated_test_code` catches syntax errors, missing `test_*` functions, `.env` literals, and obviously unnecessary imports (`socket`, `urllib`, `requests`, `httpx`, `ctypes`, `pickle`, `os.system`, `eval`, `exec`, and `subprocess` unless `allow_subprocess_cli=True`). Phase 1's CPU-only, no-network Docker container remains the real execution security boundary.
- **Fail-Closed Gate:** `SandboxPolicy().allow_execution` remains `False` by default. When disabled or unavailable, `SentinelVerifier` returns `EXECUTION_BLOCKED` / `EXECUTION_UNAVAILABLE` and never calls `TaskTracker.record_verification`.
- **Secret Redaction:** All `stdout`/`stderr` excerpts and `DefectReport` fields are bounded and scrubbed via `sanitize_error_message`.

---

## 6. Validation & Test Results

| Check | Outcome | Evidence |
| :--- | :--- | :--- |
| `uv lock --check` | `PASS` | `Resolved 55 packages in 1ms` |
| `uv run --no-sync python --version` | `PASS` | `Python 3.13.18` |
| `uv run --no-sync ruff check src tests scripts` | `PASS` | `All checks passed!` |
| `uv run --no-sync ruff format --check src tests scripts` | `PASS` | `76 files already formatted` |
| `uv run --no-sync pytest -q -rs --basetemp=.pytest_tmp` | `PASS` | `164 passed, 3 skipped` (see exact skip locations below; includes 15 new Phase 7 tests) |
| `uv run --no-sync python scripts/verification/verify_sentinel.py` | `PASS` | Fail-closed offline smoke returned `status: "EXECUTION_BLOCKED"`, `default_allow_execution: false`, task kept `SUBMITTED` |
| Live Docker Commit A/B Proof (`--confirm-live-docker`) | `LIVE_VERIFIED` | `.forgezero/reports/phase7_live_verify.json`: Commit A `614df0feda6d` -> `REJECTED` (`defect_count=2`, `CHANGES_REQUESTED`); Commit B `7e7b5eacd705` -> `APPROVED` (`defect_count=0`, `VERIFIED`) |
| Live Groq Test Generation (`--check-groq-tests`) | `LIVE_VERIFIED` | `test_temp_conv.py` (`sha256: da65092fabd2...`), `model="openai/gpt-oss-20b"`, `total_tokens=1247`, `duration_seconds=2.403` |

Skipped tests (pre-existing Windows sandbox permissions):
1. `tests/test_sandbox.py:103` (`WinError 1314` symlink privilege)
2. `tests/test_sandbox.py:137` (NTFS junction permission/target exists)
3. `tests/test_tools_workspace.py:80` (NTFS junction permission/target exists)

---

## 7. Files Created

- [src/forgezero/verification/\_\_init\_\_.py](../src/forgezero/verification/__init__.py)
- [src/forgezero/verification/models.py](../src/forgezero/verification/models.py)
- [src/forgezero/verification/test_generator.py](../src/forgezero/verification/test_generator.py)
- [src/forgezero/verification/verifier.py](../src/forgezero/verification/verifier.py)
- [scripts/verification/verify_sentinel.py](../scripts/verification/verify_sentinel.py)
- [tests/test_verification_models.py](../tests/test_verification_models.py)
- [tests/test_verification_test_generator.py](../tests/test_verification_test_generator.py)
- [tests/test_verification_verifier.py](../tests/test_verification_verifier.py)
- [docs/PHASE_7.md](./PHASE_7.md) (only new Markdown file)

---

## 8. Live Verification Commands (Outside Sandbox) & Phase 8 Handover

Run from the workspace root in a normal PowerShell terminal:

```powershell
$env:UV_CACHE_DIR = ".uv_cache"
uv run --no-sync python scripts/verification/verify_sentinel.py --confirm-live-docker --write-report .forgezero/reports/phase7_live_verify.json
uv run --no-sync python scripts/verification/verify_sentinel.py --confirm-live-docker --check-groq-tests --dotenv .env --write-report .forgezero/reports/phase7_live_verify.json
```

**Status (2026-12-21):** **`LIVE_VERIFIED`** in `.forgezero/reports/phase7_live_verify.json` (`commit_a: REJECTED` w/ 2 defects, `commit_b: APPROVED` w/ 0 defects, `groq_test_generation: 1247` tokens). `GitTools.export_commit_snapshot` now normalizes non-shebang file modes to `0o644` (`0o755` for `#!`); empirically confirmed Windows Docker Desktop NTFS bind mounts still synthesize executable bits inside Linux `/workspace`, triggering `EXE002` unless `ignore_exe002=True` is passed specifically on Windows. `SentinelVerifier` defaults to `ignore_exe002=False`. Added opt-in `ServiceContainerVerifier` (`PASSED` live loopback check at `p95=17.746ms`) and `verification_profile="http_service"` AST mode. Latest full suite: **`217 passed, 3 skipped`**.
