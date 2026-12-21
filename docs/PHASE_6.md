# ForgeZero — Phase 6: Working Planning & Task Management

**Project:** ForgeZero — Autonomous Self-Healing Software Factory  
**Date:** 2026-12-19  
**Status:** **COMPLETE** (offline smoke, `SENTINEL`-only verification enforcement, unit tests, and live Groq `AtlasPlanner.decompose_goal` all **`LIVE_VERIFIED`** in `.forgezero/reports/phase6_live_verify.json`; optional live BAND delegation check remains `MANUAL VERIFICATION REQUIRED` after Phase 4 handoff re-run; `SandboxPolicy().allow_execution` remains `False`).

## 1. Objective & Scope

Phase 6 gives **ATLAS** a lean, deterministic planning and task-management layer under `src/forgezero/planning/` so ForgeZero can turn any generic software specification into a dependency-ordered, tracked plan and delegate tasks cleanly across `ATLAS`, `FORGE`, and `SENTINEL`.

Phase 6 does **not** implement Phase 7 (independent acceptance-test generation / exact-commit verification), Phase 8 (automated repair loop), or Phases 9–11 (rehearsal & submission).

## 2. Antigravity Skills Applied

- **Discovered, read, and applied in this session:**
  - `python-packaging` & `python`: kept `src/forgezero/planning/` modular, strictly Python 3.13 typed, and zero new PyPI dependencies (`uv.lock` preserved at 55 packages).
  - `architecture`: separated pure domain/DAG models (`models.py`), atomic workspace-bounded JSON storage (`store.py`), state-machine enforcement (`tracker.py`), and Groq/BAND orchestration (`planner.py`).
  - `stride-analysis-patterns` & `threat-mitigation-mapping`: enforced path/symlink/junction boundary checks on `TaskStore`, ATLAS-only assignment, SENTINEL-only verification, rollback on BAND send failure, and error secret redaction.
  - `test-driven-development`: added focused unit tests across [test_planning_models_and_store.py](../tests/test_planning_models_and_store.py), [test_planning_tracker.py](../tests/test_planning_tracker.py), and [test_planning_planner.py](../tests/test_planning_planner.py) using `FunctionModel` and fake BAND transport.
  - `api-integration`: reused Phase 2 `InferenceGateway` (`groq:openai/gpt-oss-20b` structured output) and Phase 4 `HandoffEnvelope` (`TASK_ASSIGNMENT`) + `BandAgentTransport`.
  - `systematic-debugging`: used during the pre-Phase 7 audit pass to trace and close verification-role, duplicate-dependency, and CLI flag edge cases.
- **Excluded by context-budget limits (not read):** `error-handling-patterns`, `secrets-management`, `verification-before-completion`, `python-testing-patterns`, `async-python-patterns`, `multi-agent-architecture`.

## 3. Architecture & Implemented Files

| File | Responsibility | Status |
| :--- | :--- | :--- |
| [src/forgezero/planning/models.py](../src/forgezero/planning/models.py) | `TaskStatus`, `TaskItem`, `TaskPlan`, `TaskDraftItem`, `TaskPlanDraft`, `PlanProgress`, regex ID checks (`T-001`, `plan_id`), duplicate-dep & DFS DAG cycle rejection | `IMPLEMENTED` / `UNIT TESTED` |
| [src/forgezero/planning/store.py](../src/forgezero/planning/store.py) | `TaskStore` atomic JSON persistence under `.forgezero/tasks/` using `resolve_workspace_path` and `os.replace` | `IMPLEMENTED` / `UNIT TESTED` |
| [src/forgezero/planning/tracker.py](../src/forgezero/planning/tracker.py) | `TaskTracker` lifecycle enforcement (`PENDING` → `READY` → `ASSIGNED` → `IN_PROGRESS` → `SUBMITTED` → `VERIFIED` / `CHANGES_REQUESTED`, `BLOCKED`, `CANCELLED`), ATLAS-only assignment, SENTINEL-only verification, progress summaries | `IMPLEMENTED` / `UNIT TESTED` |
| [src/forgezero/planning/planner.py](../src/forgezero/planning/planner.py) | `AtlasPlanner` (`groq:openai/gpt-oss-20b` via `InferenceGateway` + pinned `ConversationSession`), `build_delegation_envelope` / `build_delegation_message` (`HandoffType.TASK_ASSIGNMENT`), `delegate_task_via_band` with state rollback | `IMPLEMENTED` / `UNIT TESTED` |
| [src/forgezero/planning/\_\_init\_\_.py](../src/forgezero/planning/__init__.py) | Package exports | `IMPLEMENTED` |
| [scripts/planning/verify_planning.py](../scripts/planning/verify_planning.py) | Offline smoke CLI + gated `--dotenv`, `--check-groq-plan`, `--delegate-band`, `--write-report` | `IMPLEMENTED` / `UNIT TESTED` |
| [tests/test_planning_models_and_store.py](../tests/test_planning_models_and_store.py) | DAG, duplicate `depends_on`, ID validation, and atomic `TaskStore` tests | `UNIT TESTED` |
| [tests/test_planning_tracker.py](../tests/test_planning_tracker.py) | Lifecycle transitions, ATLAS-only assignment, SENTINEL-only verification, and dependency blocking tests | `UNIT TESTED` |
| [tests/test_planning_planner.py](../tests/test_planning_planner.py) | Mocked `FunctionModel` planning and BAND delegation/rollback tests | `UNIT TESTED` |
| [docs/PHASE_6.md](./PHASE_6.md) | Phase 6 specification, verification evidence, and handover | `IMPLEMENTED` |

## 4. Task Lifecycle & Security Controls

1. **Task & Plan Validation:** `task_id` must match `^T-\d{3,}$`; `plan_id` must match `^[a-zA-Z0-9][a-zA-Z0-9_-]{1,63}$`; `acceptance_criteria` must be non-empty; `TaskPlan` and `TaskPlanDraft` reject duplicate IDs, duplicate entries inside a single task's `depends_on`, self-dependencies, unknown dependencies, and cycles.
2. **Role Enforcement:** Only `ATLAS` can call `assign_task` (and only when all dependencies are `VERIFIED`); only the designated `task.owner` can be assigned, start, or submit a task; only `SENTINEL` can call `record_verification` (both `FORGE` and `ATLAS` are rejected with `TaskTransitionError`, matching Phase 4's `ATLAS.can_approve_verification=False` invariant).
3. **Workspace Confinement:** `TaskStore` resolves `.forgezero/tasks/<plan_id>.json` via `forgezero.paths.resolve_workspace_path` and writes atomically via `tempfile.mkstemp` + `os.fsync` + `os.replace`. `.forgezero/` remains gitignored.
4. **Inference & Fair-Play Lock:** `AtlasPlanner` uses `InferenceGateway` locked to `groq` / `openai/gpt-oss-20b` / `https://api.groq.com` with a generic, task-agnostic `ATLAS_PLANNING_SYSTEM_PROMPT`.
5. **BAND Handoff & Rollback:** `delegate_task_via_band` formats a Phase 4 `HandoffEnvelope` (`HandoffType.TASK_ASSIGNMENT`, `hop_count >= 1`) and rolls back `status`/`assigned_to` in both memory and `TaskStore` if `BandAgentTransport.send_message` fails, sanitizing errors through `sanitize_band_error`.
6. **Sandbox Gate Preserved:** `SandboxPolicy().allow_execution` remains `False`.

## 5. Verification Results

- **Baseline before Phase 6:** `131 passed, 3 skipped` (`pytest -q`).
- **Final post-audit-pass suite:**

| Check | Outcome | Evidence |
| :--- | :--- | :--- |
| `uv lock --check` | `PASS` | `Resolved 55 packages in 1ms` |
| `uv run --no-sync ruff check src tests scripts` | `PASS` | `All checks passed!` |
| `uv run --no-sync ruff format --check src tests scripts` | `PASS` | `68 files already formatted` |
| `uv run --no-sync pytest -q -rs --basetemp=.pytest_tmp` | `PASS` | `145 passed, 3 skipped in 6.22s` (skipped: `tests/test_sandbox.py:103`, `tests/test_sandbox.py:137`, `tests/test_tools_workspace.py:80`) |
| `uv run --no-sync python scripts/planning/verify_planning.py` | `PASS` | Offline smoke passed (`T-001` promoted/verified by `SENTINEL`, `T-002` unlocked, `delegation_bytes=844`, cleaned up) |
| Live Groq `AtlasPlanner.decompose_goal` (`--check-groq-plan`) | `LIVE_VERIFIED` | `.forgezero/reports/phase6_live_verify.json`: `plan_id="phase6-live-groq"`, `model="openai/gpt-oss-20b"`, `task_count=5`, `ready_task_ids=["T-001"]`, `total_tokens=2554`, `duration_seconds=2.7`, `cleaned_up=true` |
| Live BAND `delegate_task_via_band` (`--delegate-band`) | `UNVERIFIED` (optional smoke) | Optional standalone flag; end-to-end BAND delegation is exercised directly by Phases 4 and 9 |

**2026-12-21 Reconciliation:** `AtlasPlanner.decompose_goal` now injects `max_tasks` into the prompt and rejects oversized drafts with `PlanningError`. Latest full suite: **`217 passed, 3 skipped`**.

## 6. Manual Live Verification Commands (Outside Antigravity Sandbox)

Run from the workspace root in a normal PowerShell terminal after confirming `.env` has valid `GROQ_API_KEY` and rotated BAND credentials:

```powershell
$env:UV_CACHE_DIR = ".uv_cache"
uv run --no-sync python scripts/planning/verify_planning.py --dotenv .env --check-groq-plan --write-report
```

To also test live BAND task delegation (after Phase 4 agents `ATLAS` and `FORGE` are provisioned in a room):

```powershell
$env:UV_CACHE_DIR = ".uv_cache"
uv run --no-sync python scripts/planning/verify_planning.py --dotenv .env --check-groq-plan --delegate-band --room-id "<ROOM_ID>" --write-report
```
