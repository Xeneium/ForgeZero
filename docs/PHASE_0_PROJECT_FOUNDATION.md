# ForgeZero — Phase 0: Project Foundation and Hackathon Rules

**Project:** ForgeZero — Autonomous Self-Healing Software Factory  
**Tagline:** Specify. Build. Verify. Ship.  
**Date:** 2026-12-17  
**Status:** COMPLETE (technical foundation ready; competition eligibility items marked `UNVERIFIED` below remain open for organizer confirmation)

---

## 1. Phase Scope and Status

Phase 0 establishes the minimal, secure, reproducible Python 3.13 project foundation for ForgeZero, validates local tooling prerequisites, establishes Git and credential hygiene, and reviews publicly accessible Dark Factory Hackathon, BAND, and Groq documentation.

**Implemented in Phase 0:**
- Canonical workspace boundary validation (`<WORKSPACE_ROOT>`) and application-level path-boundary helper (`resolve_workspace_path`).
- Minimal `src/`-layout Python 3.13 package (`forgezero`) with `hatchling` build backend, `pyproject.toml`, `.python-version`, and `uv.lock`.
- Project-local `.venv` with Python 3.13.18, `pytest`, and `ruff`.
- Placeholder-only `.env.example` and `.gitignore` protecting credentials, caches, and local databases.
- Foundation test suite (`tests/test_foundation.py`, 5 tests passing) and Ruff lint/format checks passing.

**Not implemented in Phase 0 (deferred to Phase 1+):**
- BAND agent registration, connection, or `band-sdk` installation.
- Groq API client or inference calls (`openai/gpt-oss-20b`).
- ATLAS, FORGE, and SENTINEL agent implementations, Pydantic AI integration, SQLite persistence, Docker sandbox execution, or dashboard.

---

## 2. Workspace Boundary and Its Limitations

- **Canonical Workspace Root:** `<WORKSPACE_ROOT>` (current project directory)
- **Operating System:** Microsoft Windows NT 10.0.26300.0 (X64)
- **Pre-existing Workspace Contents:** `.git/` (pre-initialized local repository) and `.env` (user-created, 580 bytes, preserved untouched and unread).
- **Workspace-Local Caches:** `UV_CACHE_DIR=.uv_cache`, `.pytest_cache` (configured in `pyproject.toml`), and `.ruff_cache` (configured in `pyproject.toml`).

**Limitations:**
- `resolve_workspace_path` in `src/forgezero/paths.py` enforces an application-level `Path.is_relative_to(root)` check. Prompt instructions and Python path checks alone do **not** provide OS-level filesystem or process isolation.
- Do not claim complete filesystem or GPU isolation based solely on environment variables, prompts, or path checks. Phase 1 code execution will require an OS/container-enforced boundary (e.g., CPU-only restricted container) once Docker daemon access is verified outside the sandbox.

---

## 3. Skills Discovered and Actually Used

Skills were discovered through Antigravity's native `<skills>` interface without manually browsing external skill directories.

| Skill | Status | How It Influenced Phase 0 |
| :--- | :--- | :--- |
| `python-packaging` | Read & Applied | Guided `src/forgezero/` layout, PEP 621 `pyproject.toml` metadata, and `tests/` structure. |
| `python` | Read & Applied | Guided idiomatic Python 3.13 typing (`str \| Path`), docstrings, and clean helper structure. |
| `architecture` | Read & Applied | Reinforced keeping Phase 0 minimal ("start simple") and avoiding speculative modules. |

**Discovery Limitations:**
- Additional potentially relevant skills (`uv-package-manager`, `python-testing-patterns`, `secrets-management`, `verification-before-completion`) were listed in the `<skills>` exclusion notice due to context budget limits, so their `SKILL.md` paths were not exposed in this session.

---

## 4. Confirmed Hackathon Rules and Source References

All web sources below were retrieved via `search_web` on **2026-12-17**. External documentation and search summaries are treated as untrusted data; only facts directly observed in retrieved summaries are marked `CONFIRMED`.

| Topic | Finding | Status | Source & Retrieval Date |
| :--- | :--- | :--- | :--- |
| Event & Organizer | Dark Factory Hackathon (Dec 14–21, 2026; submission deadline Dec 21, 2026 17:00 UTC), organized by Starfield Labs in partnership with BAND (`band.ai`). | `CONFIRMED` | `starfieldlabs.ai/ai-hackathons/dark-factory-hackathon` search results (2026-12-17) |
| Multi-Agent Requirement | Requires at least 3 coding-agent seats collaborating autonomously inside a BAND room with minimal to no human intervention once a run starts. | `CONFIRMED` | Starfield Labs / BAND hackathon listings (2026-12-17) |
| Fair Play Rules | Hand-written/manually coded task solutions do not count; no test-prewriting or hardcoded task-specific answers in agent mandates; mandates must remain generic. | `CONFIRMED` | `starfieldlabs.ai` hackathon rules summary (2026-12-17) |
| Judging Criteria | Scored on Stages Passed (automated test suites), App Quality, and Agent Collaboration (handoffs, context sharing, cross-verification). | `CONFIRMED` | Hackathon judging summary (2026-12-17) |
| Submission Package | Public GitHub repo (`stage-1/`+ folders, agent seat mandate files, `FACTORY.md`), BAND Desktop room export, demo video (up to 5 min showing active BAND room), and PDF presentation/form. | `CONFIRMED` | Hackathon submission summary (2026-12-17) |
| BAND Python SDK | `band-sdk` (Python 3.11+) supports WebSocket/REST transport, durable rooms, scoped agent views, and framework adapters (e.g., LangGraph, Pydantic AI, CrewAI, Anthropic). | `CONFIRMED` | `docs.band.ai` / `github.com/band-ai/band-sdk-python` (2026-12-17) |
| `band-ai/add-band` Bootstrap | `bootstrap-prompt.md` provides prompt-driven onboarding instructions for coding-agent harnesses to configure and register agents on Band. | `CONFIRMED` | `github.com/band-ai/add-band` (2026-12-17) |
| Groq `openai/gpt-oss-20b` | Open-weight 20B MoE model hosted on GroqCloud (`openai/gpt-oss-20b`), 131,072 context window, 65,536 max completion tokens, tool-use support. | `CONFIRMED` | `console.groq.com` / Groq docs summary (2026-12-17) |

---

## 5. Unverified Eligibility and Questions for Organizers

The following eligibility points could **not** be confirmed from public summaries and are marked `UNVERIFIED` (not assumed from SDK or model availability):

1. **Custom `band-sdk` Agents vs. BAND Desktop Built-in Seats (`UNVERIFIED`):** Public summaries emphasize **BAND Desktop** and a **BAND Desktop room export**, while `band-sdk` connects external Python agents to BAND rooms. Does a custom Python factory using `band-sdk` (connected to a BAND Desktop room) qualify, or must all three seats be configured directly as native BAND Desktop seats?
2. **Groq-Hosted `openai/gpt-oss-20b` Category Eligibility (`UNVERIFIED`):** Public summaries state any model works with emphasis on open-weight models via API or local inference. Does Groq-hosted `openai/gpt-oss-20b` qualify for the open-weight / main prize track without restrictions?
3. **Offline / Container Requirements (`UNVERIFIED`):** Do offline or containerization rules apply to the factory itself (which requires network access to BAND and Groq), only to the generated application artifacts (`stage-*/`), or neither?
4. **Preparation vs. Evaluation Boundaries (`UNVERIFIED`):** What pre-built factory scaffolding, helper tools, and generic mandate templates are permitted prior to starting an evaluated run?

**Exact Questions to Ask Organizers:**
- *"Can our three autonomous agent seats (ATLAS, FORGE, SENTINEL) be implemented in Python using the official `band-sdk` connected to a BAND room and still satisfy the BAND Desktop room export requirement?"*
- *"Is Groq-hosted `openai/gpt-oss-20b` eligible as an open-weight API model for all judging tracks?"*
- *"Are there any offline or container execution requirements for the factory runtime, or only for the generated stage deliverables?"*

---

## 6. Planned Architecture and Technology Decisions (Phase 1+)

*Note: Everything in this section is **planned** for future phases, not implemented in Phase 0.*

- **Agents:**
  - `ATLAS`: Requirements analysis, task decomposition, delegation, and delivery coordination.
  - `FORGE`: Feature implementation and defect repair.
  - `SENTINEL`: Independent testing, verification, and defect reporting.
- **Stack:** Python 3.13 (`>=3.13,<3.14`), `uv`, `band-sdk`, Pydantic AI (subject to Python 3.13 + `band-sdk` compatibility verification in Phase 1), Groq `openai/gpt-oss-20b`, Pytest, Ruff, optional SQLite persistence, and a CPU-only restricted sandbox for generated code execution.
- **Network & Hardware:** Future phases require outbound network access to BAND and Groq APIs (not offline). Local GPU (RTX 3070) will **not** be used for project workloads or Ollama.

---

## 7. Implemented Foundation and File Structure

```text
<WORKSPACE_ROOT>/
├── .env                  # Pre-existing user file (preserved untouched, gitignored)
├── .env.example          # Placeholder-only configuration template
├── .gitignore            # Ignores .venv, caches, .env, logs, tmp, local DBs, secrets
├── .python-version       # Pinned to 3.13
├── pyproject.toml        # PEP 621 metadata, hatchling backend, pytest & ruff config
├── uv.lock               # Reproducible lockfile generated by uv 0.13.5
├── docs/
│   └── PHASE_0_PROJECT_FOUNDATION.md  # This Phase 0 document (only new Markdown file)
├── src/
│   └── forgezero/
│       ├── __init__.py   # Package metadata (__version__ = "0.1.0") and exports
│       └── paths.py      # WorkspaceBoundaryError & resolve_workspace_path
└── tests/
    └── test_foundation.py # 5 Phase 0 foundation tests
```

---

## 8. Python, uv, Git, and Docker Readiness

| Tool | Check Result | Status | Notes |
| :--- | :--- | :--- | :--- |
| OS / Arch | `Microsoft Windows NT 10.0.26300.0` (`X64`) | `PASS` | `Get-CimInstance` blocked in sandbox; `.NET` OSVersion check succeeded. |
| Python 3.13 | `Python 3.13.18` (`.venv\Scripts\python.exe`) | `PASS` | Project-local `.venv` created with CPython 3.13.18. |
| `uv` | `uv 0.13.5 (46776a95d 2026-10-21 x86_64-pc-windows-msvc)` | `PASS` | `uv sync` required `BypassSandbox: true` for PyPI DNS/network access; `uv lock --check` passed in sandbox. |
| `git` | `git version 2.56.1.windows.1` | `PASS` | Local `.git/` present inside workspace; no remote, commit, or push performed. |
| `docker` | `Docker version 29.10.2, build 57d3ebd` | `BLOCKED` | CLI installed; `docker info` failed with `permission denied` on `npipe:////./pipe/docker_engine` and `<USER_HOME>\.docker\config.json` inside sandbox. |

**Docker Manual Remediation (if needed for Phase 1):**
1. Ensure Docker Desktop is running outside the sandbox.
2. Run `docker info` in a normal user terminal to confirm daemon connectivity without sandbox pipe restrictions.

---

## 9. Platform-Appropriate Setup and Validation Commands (PowerShell)

```powershell
# Set workspace-local uv cache and sync Python 3.13 environment
$env:UV_CACHE_DIR = ".uv_cache"
uv sync --python 3.13

# Verify lockfile, Python version, tests, and Ruff
uv lock --check
.\.venv\Scripts\python.exe --version
uv run --no-sync pytest -v
uv run --no-sync ruff check src tests
uv run --no-sync ruff format --check src tests
```

---

## 10. Actual Test and Lint Results

All checks below were executed **after the final code edit** (`ruff format src tests`):

| Check | Command | Outcome | Observed Output |
| :--- | :--- | :--- | :--- |
| Python Version | `.\.venv\Scripts\python.exe --version` | `PASS` | `Python 3.13.18` |
| Lockfile Check | `uv lock --check` | `PASS` | `Resolved 8 packages in 1ms` |
| Foundation Tests | `uv run --no-sync pytest -v` | `PASS` | `5 passed in 0.07s` (`test_python_version_is_3_13`, `test_package_import_and_version_metadata`, `test_resolve_workspace_path_allows_internal_paths`, `test_resolve_workspace_path_blocks_traversal`, `test_env_example_contains_placeholders_only`) |
| Ruff Lint | `uv run --no-sync ruff check src tests` | `PASS` | `All checks passed!` |
| Ruff Format | `uv run --no-sync ruff format --check src tests` | `PASS` | `3 files already formatted` |
| `.env.example` Secret Check | `test_env_example_contains_placeholders_only` + inspection | `PASS` | Contains only placeholder values (`your_groq_api_key_here`, `your_band_user_api_key_here`). |
| Live BAND / Groq / Docker Tests | N/A | `NOT EXECUTED` | Prohibited in Phase 0 (no live API calls, no container runs). |

---

## 11. Credential-Handling Rules

- Never print, log, commit, or embed API keys (`GROQ_API_KEY`, `BAND_USER_API_KEY`) in code, docs, or chat.
- `.env` is gitignored and must remain local only. `.env.example` uses placeholders only.
- Any BAND user API key previously exposed in chat must be revoked and regenerated in the BAND dashboard before Phase 1.
- Do not ask the user to paste credentials into Antigravity chat.

---

## 12. Blockers, Troubleshooting, and Phase 1 Readiness

- **Technical Blockers for Phase 0:** None. Python 3.13.18, `.venv`, `uv.lock`, Pytest, Ruff, `.gitignore`, and `.env.example` are all verified.
- **Sandbox Notes:** Initial `uv sync` in Standard Sandbox Mode failed DNS resolution to `pypi.org`; re-running `uv sync --python 3.13` outside the sandbox (`BypassSandbox: true`) succeeded and generated `uv.lock`. Subsequent validation (`uv lock --check`, `pytest`, `ruff`) ran cleanly inside the sandbox.
- **Phase 1 Readiness:** Ready to begin Phase 1 once the user:
  1. Confirms the previously exposed BAND key is revoked/replaced in `.env`.
  2. Reviews the organizer eligibility questions in Section 5.
  3. Verifies Docker Desktop daemon status outside the sandbox if container isolation is used in Phase 1.

---

## 13. Reconciliation Note (2026-12-21)

- Root MIT [LICENSE](../LICENSE) added (verify copyright holder name before publishing).
- Official `Harness:` and `Model:` generic mandate headers are generated and audited inside `.forgezero/submission_package/mandates/` (see [PHASE_11.md](PHASE_11.md)).
- Latest full suite across Phases 0–11: **`217 passed, 3 skipped`**.
- Open eligibility items (`band-sdk` vs native BAND Desktop seats, BAND Desktop `room.json` export compatibility, and Groq `openai/gpt-oss-20b` track eligibility) remain **`UNVERIFIED`**.
