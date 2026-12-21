# ForgeZero — Phase 5: Working Controlled Coding Tools

**Project:** ForgeZero — Autonomous Self-Healing Software Factory  
**Date:** 2026-12-19  
**Status:** **COMPLETE** (workspace file tools, Git tools with exact-commit snapshot export, fail-closed `ExecutionTools`, role-scoped `ToolRegistry` helper with optional `include_exec_tools`, live Docker execution of `python_version`/`ruff`/`pytest`, and live Groq tool calling all **`LIVE_VERIFIED`** in `.forgezero/reports/phase5_live_verify.json`).

---

## 1. Phase Status

- **Workspace & Git Tools (`WorkspaceTools`, `GitTools`):** `IMPLEMENTED`, `UNIT TESTED`, and `LIVE VERIFIED` (`.forgezero/reports/phase5_live_verify.json`: `commit_sha: 997c22bb0d93534ddd68d07d2f0b4ec1b26d42a1`, `snapshot_excludes_dirty_edit: true`, `snapshot_file_count: 2`).
- **Sandbox Execution Tools (`ExecutionTools`):** `IMPLEMENTED`, `UNIT TESTED`, and `LIVE VERIFIED` (default gate returns `execution_blocked` when `allow_execution=False`; live Docker `python_version`, `ruff`, and `pytest` all returned `exit_code: 0`, `timed_out: false`, `cleanup_ok: true`).
- **Groq Tool-Call Probe (`--check-groq-tool-call`):** `LIVE VERIFIED` (`tool_calls_made: 2`, `tools_invoked: ["list_files", "read_file"]`, `total_tokens: 1491`).

---

## 2. Skills Discovered, Read, and Applied

| Skill | Status | How It Influenced Phase 5 |
| :--- | :--- | :--- |
| `python` | Read & Applied | Guided clean Python 3.13 typing, JSON-serializable tool dict returns, and signature binding. |
| `architecture` | Read & Applied | Kept `src/forgezero/tools/` lean and practical without plugin/abstraction bloat. |
| `test-driven-development` | Read & Applied | Guided focused unit tests for workspace, Git, execution, and role registries. |
| `stride-analysis-patterns` / `threat-mitigation-mapping` | Read & Applied | Guided blocked-path rules, Git flag-injection regex, tar extraction checks, and env scrubbing. |

**Discovery Limitations:** `container-security-hardening`, `git-advanced-workflows`, `error-handling-patterns`, `secrets-management`, `verification-before-completion`, and `python-testing-patterns` were listed in the `<skills>` exclusion notice without accessible paths.

---

## 3. Existing Implementation State Preserved

- Preserved Phases 0–4 (`docs/PHASE_0_PROJECT_FOUNDATION.md`, `docs/PHASE_1.md`, `docs/PHASE_2.md`, `docs/PHASE_3.md`, `docs/PHASE_4.md`), `SandboxPolicy().allow_execution is False`, `src/forgezero/paths.py`, `src/forgezero/sandbox.py`, and `src/forgezero/agents/`.
- Minimally extended [src/forgezero/inference/tools.py](../src/forgezero/inference/tools.py) (`ToolRegistry.tool_names` property + `inspect.Signature` binding for Pydantic AI tool schemas) while keeping all Phase 2 tests passing.

---

## 4. Role-Scoped Tool Inventory

| Role | Allowed Tools |
| :--- | :--- |
| `ATLAS` | `list_files`, `read_file`, `git_status`, `git_diff`, `git_log`, `git_show_commit` |
| `FORGE` | `list_files`, `read_file`, `write_file`, `replace_in_file`, `git_status`, `git_diff`, `git_log`, `git_commit`, `run_python_version`, `run_pytest`, `run_ruff` |
| `SENTINEL` | `list_files`, `read_file`, `run_python_version`, `run_pytest`, `run_ruff` on `snapshot_dir`; plus `git_status`, `git_diff`, `git_log`, `git_show_commit` when `git_repo_workspace` (or a `.git/` dir) is supplied |

---

## 5. Essential Safety Controls

- **Workspace Confinement ([src/forgezero/tools/workspace.py](../src/forgezero/tools/workspace.py)):** Validates `task_workspace` via `validate_task_workspace`, rejects absolute paths, NUL bytes, `..` traversal, escaping Windows junctions/symlinks, `.git/`, `.env`, `.env.*`, `.venv/`, `.forgezero/band/`, `*.secret.json`, `*.pem`, `*.key`, and enforces `max_file_bytes=200_000`.
- **SENTINEL Repo-vs-Snapshot Wiring ([src/forgezero/tools/registry.py](../src/forgezero/tools/registry.py)):** Because `git archive --format=tar` omits `.git/`, `build_role_tool_registry` accepts `git_repo_workspace` so `SENTINEL` inspects committed snapshot files via `WorkspaceTools`/`ExecutionTools` on `snapshot_dir` while `GitTools` targets the actual task repo (or omits `GitTools` when only a `.git`-less `snapshot_dir` is provided).
- **Git Safety ([src/forgezero/tools/git_ops.py](../src/forgezero/tools/git_ops.py)):** Uses `shell=False` with scrubbed host env (`PATH`, `SYSTEMROOT`, `WINDIR`, `COMSPEC`, `TEMP`, `TMP` only), validates refs (`^(?:HEAD|[0-9a-fA-F]{7,40})$`), uses `--` before pathspecs, ignores `__pycache__`/`.pytest_cache`/`.ruff_cache`/`.venv` on `git_commit(paths=None)` while refusing blocked secret files (`.env`, `*.secret.json`, etc.), and exports exact committed snapshots via `git archive --format=tar` with safe tar-member validation (rejecting `..`, symlinks, hardlinks, and device nodes).
- **Fail-Closed Execution ([src/forgezero/tools/execution.py](../src/forgezero/tools/execution.py)):** Wraps Phase 1 `SandboxController` for `python_version`, `pytest`, and `ruff` only; returns `execution_blocked` when `allow_execution=False` with zero host fallback.

---

## 6. Unit Test & Local Smoke Results

Executed after the pre-Phase 7 audit pass:
- `uv lock --check` → **PASS** (`Resolved 55 packages in 1ms`)
- `uv run --no-sync ruff check src tests scripts` → **PASS** (`All checks passed!`)
- `uv run --no-sync ruff format --check src tests scripts` → **PASS** (`68 files already formatted`)
- `uv run --no-sync pytest -q -rs --basetemp=.pytest_tmp` → **PASS** (**145 passed, 3 skipped in 6.22s**; symlink `tests/test_sandbox.py:103` and NTFS junction `tests/test_sandbox.py:137`, `tests/test_tools_workspace.py:80` skipped inside Antigravity's sandbox).
- `uv run --no-sync python scripts/tools/verify_tools.py` → **PASS** (`local_workspace_and_git: LIVE_VERIFIED`, `snapshot_excludes_dirty_edit: true`, `default_gate: execution_blocked`, `default_allow_execution: false`).

---

## 7. Files Created and Modified

- Modified: [.gitignore](../.gitignore) (added `.pytest_tmp/`), [src/forgezero/inference/tools.py](../src/forgezero/inference/tools.py)
- Created:
  - [src/forgezero/tools/\_\_init\_\_.py](../src/forgezero/tools/__init__.py)
  - [src/forgezero/tools/workspace.py](../src/forgezero/tools/workspace.py)
  - [src/forgezero/tools/git_ops.py](../src/forgezero/tools/git_ops.py)
  - [src/forgezero/tools/execution.py](../src/forgezero/tools/execution.py)
  - [src/forgezero/tools/registry.py](../src/forgezero/tools/registry.py)
  - [scripts/tools/verify_tools.py](../scripts/tools/verify_tools.py)
  - [tests/test_tools_workspace.py](../tests/test_tools_workspace.py)
  - [tests/test_tools_git.py](../tests/test_tools_git.py)
  - [tests/test_tools_execution_and_roles.py](../tests/test_tools_execution_and_roles.py)
  - [docs/PHASE_5.md](./PHASE_5.md) (only new Phase 5 Markdown document)

---

## 8. Limitations and Next Step

- **Live Docker & Groq Tool-Call Checks (Outside Antigravity Sandbox):**

```powershell
$env:UV_CACHE_DIR = ".uv_cache"
uv run --no-sync python scripts/tools/verify_tools.py --confirm-live-docker --check-groq-tool-call --dotenv .env --write-report .forgezero/reports/phase5_live_verify.json
```

- **Status (2026-12-21):** **`LIVE_VERIFIED`** in `.forgezero/reports/phase5_live_verify.json` (`local_workspace_and_git: LIVE_VERIFIED`, `default_gate: execution_blocked`, Docker `python_version`/`ruff`/`pytest` all `passed`, `groq_tool_probe: LIVE_VERIFIED` with `2` tool calls and `1491` total tokens). Latest full suite: **`217 passed, 3 skipped`**.
