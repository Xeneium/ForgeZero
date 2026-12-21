# ForgeZero Phase 2 six-role factory

**Status: PARTIALLY COMPLETE.** The opt-in rehearsal and release gates are implemented. A live six-seat rehearsal and competition eligibility remain blocked.

## Latest environment and live component checks

The locked `.venv` is installed and the activated `python main.py` command exits
successfully. Current host Docker isolation probes passed and the three original
scoped BAND identities authenticated. Basic Groq text, typed output, and standalone
tool calls passed. The combined tool and typed-output probe was rejected as incomplete
on the bounded retry. The dry run still found no scoped records for CARTOGRAPHER,
WARDEN, or INTEGRATOR. Revocation and replacement of the BAND user key remain
unconfirmed. The six-role rehearsal and Desktop seat verification therefore remain
blocked. The verification notes below describe the earlier implementation session.

## Implementation

- `main.py rehearse --dry-run --extended-team` checks local configuration and credential availability without contacting BAND or running a container. The original three-seat workflow remains the default. The expanded live workflow also requires `--confirm-live-rehearsal`, a fresh explicit `--room-name`, and `--confirm-band-key-replaced`. It verifies the trusted Docker image before opening a room and uses existing scoped registrations.
- CARTOGRAPHER receives the current operator specification from ATLAS over BAND. It extracts requirements, criteria, dependencies, and ambiguities with the existing Groq gateway. The structured reply is delivered through BAND to ATLAS and SENTINEL. These seats use it as advisory context.
- WARDEN receives the audited commit, sandbox image ID, configured limits, check results, dependency manifest findings, and artifact fingerprint. Its structured verdict binds the Git commit and evidence ID. Missing independent review for recognized dependency manifests blocks release. The generic rehearsal supports an offline artifact and does not yet supply an independent dependency review for broader builds.
- INTEGRATOR receives WARDEN's verdict and the audited evidence over BAND. Its separate approval binds the same commit and evidence ID. The coordinator then confirms a clean result HEAD and exports a local artifact from that commit. It compares the export with the audited tracked files before publication. The handover records the artifact path. This practice path uses the existing independent clean-room checks. The official stage and harness workflow stays separate and was not run.
- The three added seat schemas expose structured output only. They have no model tools for reading other files, executing commands, changing Git, weakening policy, or publishing remotely. The fixed local release operation runs only after independent functional and security approvals. Existing ATLAS, FORGE and SENTINEL permissions remain in use.
- The extended gates share the existing runner's task dependencies, repair limits, wall-clock deadline, and Groq room budget. The new seats have separate histories and usage counters. The dated list-rate estimate is distinct from actual billed spend. Inference sends selected task context and review evidence to Groq after redaction.
- Handoffs require the room, expected sender, recipient mention, nonce, acknowledged message ID and matching content. Duplicate or unrelated deliveries do not trigger additional inference. A timeout or ambiguous delivery stops the workflow without replay. A local journal records confirmed message IDs and the release evidence. Reusing a run ID with an existing journal stops before work resumes. This is a safe stop after interruption, with no claim of exactly-once delivery.
- The CLI exposes the local release artifact separately from the working repository. The legacy stage runner and its snapshot tests remain in place. Six-seat operation is a generic rehearsal path and does not dispatch later official specs.

## Verification and blockers

- Baseline was 236 passing tests. The final suite had 241 passing tests. Both runs skipped three tests because this environment could not create Windows symlink or junction fixtures. Ruff lint, Ruff format, and uv lock checks passed. Deterministic integration tests cover legacy repair, the six-seat sequence, stale approvals, missing dependency review, forged and duplicate events, closed execution, and interrupted-state reuse. The test transport and model are fixtures. Git commits and snapshot export in those tests are real local Git operations.
- Docker denied the current session access to the Docker Desktop Linux engine named pipe. Effective mount, network, privilege, GPU, resource and cleanup controls remain unverified. The new live path requires the existing trusted probe, resolves the image by ID before testing, and uses the verified ID for candidate execution. Filesystem races and child process or container cleanup after a force-kill remain risks.
- The local dry run found all three original credential records and no scoped records for CARTOGRAPHER, WARDEN or INTEGRATOR. No remote registration or mutation was performed. Local records do not establish authenticated identities, Desktop eligibility, or room exchange evidence.
- The official guide requires three distinct BAND Desktop coding seats, matching generic mandates and harness/model metadata, and reciprocal mentions in the complete room export. It also requires ordered stages and hands-off work after each dispatch. Verify the existing SDK seats against those requirements before claiming eligibility. [Official participant guide](https://github.com/band-ai/starfield-buildathon-2026/blob/main/docs/participant-guide.md)
- The Phase 1 Groq connection failure remains the latest recorded live provider result. Phase 2 made no provider call because the live prerequisites were unavailable. There are no live Phase 2 handover commits, human interventions, token totals or billing amounts to report.
- Before the live rehearsal, restore authorized Docker access and verify current isolation, restore Groq connectivity, confirm the previously exposed BAND user key was replaced, and reconcile the three additional scoped identities. Use a fresh room and preserve the room export. No new harness or provider was installed.
- The authorized skill catalog was visible by name. No native skill list/read connector was exposed and listed skill files are outside the project workspace. No skill file was read or applied.
- Changes cover the role contracts, extended rehearsal gates, the existing command and BAND room setup, shared sandbox preflight, regression tests and this report. The lockfile and dependencies are unchanged.

## Historical Groq intelligence report, 17 December 2026

The original status and live provider results below apply to that dated Groq implementation.

# ForgeZero — Phase 2: Groq Intelligence Layer

**Project:** ForgeZero — Autonomous Self-Healing Software Factory  
**Date:** 2026-12-17  
**Status:** **COMPLETE** (Groq intelligence layer, unit tests, Ruff checks, and all 4 live Groq probes on `groq:openai/gpt-oss-20b` passed; `.forgezero/reports/phase2_live_verify.json`).

---

## 1. Phase Objective and Status

Phase 2 implements the reusable, secure, asynchronous Groq intelligence layer (`forgezero.inference`) using Pydantic AI and `groq:openai/gpt-oss-20b`.

- **Status:** `COMPLETE` (`UNIT TESTED` and `LIVE VERIFIED` against `https://api.groq.com` using the workspace `.env` `GROQ_*` configuration).

---

## 2. Previous Implementation Preservation

- **Preserved:** `docs/PHASE_0_PROJECT_FOUNDATION.md`, `docs/PHASE_1.md`, `.python-version`, `uv.lock` consistency, `src/forgezero/paths.py`, `src/forgezero/sandbox_policy.py`, `src/forgezero/sandbox.py` (`allow_execution=False`), `docker/sandbox/Dockerfile`, `tests/test_foundation.py`, `tests/test_sandbox.py`, and user-created `.env` (encoding and key names inspected; secret values not printed, logged, or transmitted).
- **Regression Results:** All 5 Phase 0 tests and 34 Phase 1 tests (plus 1 skipped Windows symlink test) pass unchanged.

---

## 3. Antigravity Skills Discovered and Applied

| Skill | Status | How It Influenced Phase 2 |
| :--- | :--- | :--- |
| `test-driven-development` | Read & Applied | Guided clear unit tests for config, budgets, tools, and gateway error/retry paths. |
| `python` | Read & Applied | Guided Python 3.13 generic syntax (`class InferenceResult[T]:`), frozen dataclasses, and typing. |
| `architecture` | Read & Applied | Kept `forgezero.inference` modular and scoped without speculative orchestration or SQLite. |
| `stride-analysis-patterns` / `threat-mitigation-mapping` | Applied (from Phase 1) | Guided secret redaction, endpoint origin pinning, and allowlisted tool boundaries. |

**Discovery Limitations:** Additional relevant skills (`async-python-patterns`, `error-handling-patterns`, `python-error-handling`, `python-resilience`, `secrets-management`, `verification-before-completion`, `python-testing-patterns`) were listed in the `<skills>` context-budget exclusion notice without accessible paths.

---

## 4. Official Documentation References

Retrieved via `search_web` on **2026-12-17**:
- **Groq `openai/gpt-oss-20b`:** `https://console.groq.com/docs/model/openai/gpt-oss-20b` — 21B MoE (3.6B active), 131,072 context window, 65,536 max output tokens, Apache 2.0, tool calling & structured outputs supported.
- **Groq Tool Use / Rate Limits / OpenAI Compatibility:** `https://console.groq.com/docs/tool-use/overview`, `https://console.groq.com/docs/rate-limits`, `https://console.groq.com/docs/openai` — tiered RPM/TPM/RPD/TPD limits depending on account plan; `structured outputs` (`response_format`) not supported simultaneously with streaming/tool use.
- **Pydantic AI Groq Integration:** `https://ai.pydantic.dev/` — `pydantic-ai-slim[groq]`, `GroqModel`, `GroqProvider(groq_client=...)`, `Agent`, `UsageLimits`.

---

## 5. Architecture and Inference Data Flow

```text
Caller -> InferenceGateway.run(prompt, session, output_type, tools)
            ├── RunBudgetTracker.reserve_request() [asyncio.Lock]
            ├── asyncio.Semaphore(max_concurrency=1)
            ├── GroqModelFactory.get_model() -> GroqModel('openai/gpt-oss-20b')
            │     └── GroqProvider(AsyncGroq(base_url='https://api.groq.com', max_retries=0))
            │           └── httpx.AsyncClient(verify=True, follow_redirects=False)
            ├── ToolRegistry (allowlisted in-memory tools only, e.g. multiply)
            └── ConversationSession (isolated ModelMessage history copy)
```

---

## 6. Dependency Decisions

- Added `pydantic-ai-slim[groq]` via `uv add "pydantic-ai-slim[groq]"` (`pydantic-ai-slim==2.82.0`, `groq==1.7.0`, `httpx==0.29.0`, `pydantic==2.14.4`).
- **No** unrelated LLM providers, **no** Ollama, **no** CUDA, and **no** local GPU packages were installed.

---

## 7. Configuration and Credential Handling

- [src/forgezero/inference/config.py](../src/forgezero/inference/config.py) & [src/forgezero/env.py](../src/forgezero/env.py): `GroqInferenceConfig` (`api_key: SecretStr`, `provider="groq"`, `model="openai/gpt-oss-20b"`, `api_base_url="https://api.groq.com"`, `max_concurrency=1`, `request_timeout_seconds=30.0`, `max_retries=2`, `max_requests_per_run=6`, `max_tokens_per_run=8000`, `max_output_tokens=1024`, `max_output_tokens_ceiling=8192`, `max_run_seconds=120.0`, `max_cost_usd=0.50`).
- `validate_inference_config` fails closed on alternative providers/models, non-HTTPS or non-`https://api.groq.com` endpoints, placeholder/missing keys, conflicting `GROQ_*` vs `FORGEZERO_*` aliases, or invalid numeric bounds.
- `load_inference_config` uses the shared `env.py` helper (`utf-8-sig` BOM stripping, case-insensitive normalization, duplicate conflict detection, and process-env-first precedence by default; explicit opt-in `prefer_dotenv=True` via `--prefer-dotenv` on diagnostic scripts).
- Updated [.env.example](../.env.example) with placeholder-only `GROQ_*` settings.

---

## 8. Model Factory Implementation

- [src/forgezero/inference/model_factory.py](../src/forgezero/inference/model_factory.py): `GroqModelFactory` lazily initializes `httpx.AsyncClient(verify=True, follow_redirects=False)` and `groq.AsyncGroq(..., max_retries=0)` on first `get_model()` call (zero network activity on import), supports `model_override` for unit tests, and closes clients via `aclose()`.

---

## 9. Inference Gateway Implementation

- [src/forgezero/inference/gateway.py](../src/forgezero/inference/gateway.py): `InferenceGateway` enforces `asyncio.Semaphore(max_concurrency)` (default `1`), `asyncio.wait_for(..., timeout=request_timeout_seconds)`, optional per-call `max_output_tokens` overrides bounded by `max_output_tokens_ceiling`, `UsageLimits`, monotonic latency timing, structured `InferenceResult[T]`, `asyncio.CancelledError` propagation, and `extra_secrets` redaction.

---

## 10. Conversation Isolation

- [src/forgezero/inference/history.py](../src/forgezero/inference/history.py): `ConversationSession` isolates each session's `ModelMessage` list, returns shallow copies from `get_history()`, preserves `system_prompt`, and supports `pin_first_turn=True` so trimming drops oldest intermediate complete turns without losing the pinned initial requirement or splitting tool-call/result pairs.

---

## 11. Structured Output and Tool Calling

- **Structured Output:** `InferenceGateway.run(..., output_type=Schema)` validates responses via Pydantic AI and maps `UnexpectedModelBehavior` to `ResponseValidationError` (`UNIT TESTED` via `FunctionModel` and `LIVE VERIFIED` on Probe 2).
- **Tool Calling:** [src/forgezero/inference/tools.py](../src/forgezero/inference/tools.py) provides `ToolRegistry` with explicit allowlisting, Pydantic argument validation (`MultiplyArgs`), per-request `max_calls_per_run` limits, and JSON result serialization (`UNIT TESTED` via `FunctionModel` and `LIVE VERIFIED` on Probe 3). Combined `tools` + `output_type` is `UNIT TESTED` via `FunctionModel` and `LIVE VERIFIED` on Probe 4 (`--include-combined-probe`). No shell, Python `eval`/`exec`, file, Docker, or network tools exist.

---

## 12. Retry and Rate-Limit Policies

- `AsyncGroq(..., max_retries=0)` disables SDK-level retries so `InferenceGateway` is the sole retry controller.
- **Non-retryable:** `AuthenticationError` (401/403), `ResponseValidationError`, `BudgetExceededError`, `CancelledError`.
- **Retryable (bounded exponential backoff + jitter):** HTTP 429 (`RateLimitError`, honoring `Retry-After` header), 5xx (`TransientInferenceError`), connection errors (`ModelConnectionError`), and timeouts (`InferenceTimeoutError`). Every attempt reserves and records against `RunBudgetTracker`.

---

## 13. Request, Token, Time, and Spending Budgets

- [src/forgezero/inference/budget.py](../src/forgezero/inference/budget.py): `RunBudgetTracker` uses `asyncio.Lock` to reserve `in_flight` slots before dispatch, preventing concurrent callers from bypassing `max_requests_per_run`.
- Unknown token usage keeps `total_tokens=None` and `usage_complete=False` rather than reporting `0`.
- `estimated_cost_usd` remains `None` unless both pricing and complete token usage are provided. Application-side spending limits are local estimates, not provider-enforced billing caps.

---

## 14. Security Controls and Limitations

- **Secret Redaction:** [src/forgezero/inference/errors.py](../src/forgezero/inference/errors.py) (`sanitize_error_message`) redacts `gsk_...`, `Bearer ...`, `api_key=...`, the active `GROQ_API_KEY`, and any `extra_secrets` (such as BAND keys) from all raised errors.
- **Data Flow:** Only the prompt, session history, registered tool schemas, and tool results are sent to `https://api.groq.com`; unrelated workspace files and `BAND_USER_API_KEY` are never sent.
- **Limitations:** Model outputs remain untrusted data; application-side budgets do not cap Groq account billing. Probe 4 (combined tool calling + structured output) is `LIVE VERIFIED` in `.forgezero/reports/phase2_live_verify.json`; note that Groq free/on-demand tier enforces an 8,000 TPM limit (`_parse_retry_after` now parses `"try again in Xs"` from Groq 429 error bodies, and `output_parse_failed` 400 errors trigger bounded gateway retry).

---

## 15. Automated Test Results

Executed after the final code edit:
- `uv lock --check` → **PASS** (`Resolved 55 packages in 0.91ms`)
- `uv run --no-sync python --version` → **PASS** (`Python 3.13.18`)
- `uv run --no-sync ruff check src tests scripts` → **PASS** (`All checks passed!`)
- `uv run --no-sync ruff format --check src tests scripts` → **PASS** (`38 files already formatted`)
- `uv run --no-sync pytest -v` → **PASS** (**113 passed, 2 skipped in 2.50s** across full suite, `UNIT TESTED`).

---

## 16. Live Validation Results

- **Script:** [scripts/groq/verify_inference.py](../scripts/groq/verify_inference.py) (`--dotenv .env --prefer-dotenv`, plus optional `--include-combined-probe` and `--write-report .forgezero/reports/phase2_live_verify.json`).
- **Configuration Note:** `.env` uses `GROQ_API_Key` (mixed-case), `GROQ_BASE_URL`, `GROQ_MODEL`, `FORGEZERO_LLM_PROVIDER`, `FORGEZERO_MAX_INFERENCE_CONCURRENCY`, and `FORGEZERO_REQUEST_TIMEOUT_SECONDS` with a UTF-8 BOM. `load_inference_config` normalizes `GROQ_*` keys case-insensitively and lets an explicitly passed `--dotenv .env` override a stale process `GROQ_API_KEY`.
- **Authorized Network Run (`.forgezero/reports/phase2_live_verify.json`):**
  - **Probe 1 (Basic Inference):** `LIVE VERIFIED` — `output='FORGEZERO_PROBE_OK'`, `elapsed=0.997s`, `tokens=(in=81, out=60, total=141)`.
  - **Probe 2 (Structured Output):** `LIVE VERIFIED` — `status='ready'`, `value=7` (`ProbeSchema` validated), `elapsed=1.133s`, `tokens=(in=149, out=255, total=404)`.
  - **Probe 3 (Controlled Tool Calling):** `LIVE VERIFIED` — `tool_calls=1`, `call_log=[('multiply', {'a': 6, 'b': 7}, '{"result": 42}')]`, `elapsed=0.987s`, `tokens=(in=339, out=118, total=457)`.
  - **Probe 4 (Combined Tool Calling + Structured Output):** `LIVE VERIFIED` — `tool_calls=1`, `output={'result': 42, 'used_tool': True}`, `elapsed=0.981s`.

---

## 17. Actual Usage and Latency Measurements

- **Total Requests (Probes 1–4):** `4` (`ok=4`, `fail=0`)
- **Total Tokens (provider-reported):** `1536`
- **Total Elapsed Time:** `4.100s` across all 4 probes
- **Estimated Cost:** `None` (pricing not hardcoded)

---

## 18. Files Created and Modified

- Modified: [pyproject.toml](../pyproject.toml), [uv.lock](../uv.lock), [.env.example](../.env.example)
- Created:
  - [src/forgezero/env.py](../src/forgezero/env.py)
  - [src/forgezero/inference/\_\_init\_\_.py](../src/forgezero/inference/__init__.py)
  - [src/forgezero/inference/errors.py](../src/forgezero/inference/errors.py)
  - [src/forgezero/inference/config.py](../src/forgezero/inference/config.py)
  - [src/forgezero/inference/budget.py](../src/forgezero/inference/budget.py)
  - [src/forgezero/inference/model_factory.py](../src/forgezero/inference/model_factory.py)
  - [src/forgezero/inference/history.py](../src/forgezero/inference/history.py)
  - [src/forgezero/inference/tools.py](../src/forgezero/inference/tools.py)
  - [src/forgezero/inference/gateway.py](../src/forgezero/inference/gateway.py)
  - [scripts/groq/verify_inference.py](../scripts/groq/verify_inference.py)
  - [tests/test_env_loader.py](../tests/test_env_loader.py)
  - [tests/test_groq_config.py](../tests/test_groq_config.py)
  - [tests/test_groq_budget.py](../tests/test_groq_budget.py)
  - [tests/test_groq_tools.py](../tests/test_groq_tools.py)
  - [tests/test_groq_gateway.py](../tests/test_groq_gateway.py)
  - [docs/PHASE_2.md](./PHASE_2.md) (only new Phase 2 Markdown file)

---

## 19. Deferred Phase 1 Docker Blocker

- Phase 1 is now `COMPLETE` (`LIVE_VERIFIED` in `.forgezero/reports/phase1_live_verify.json`), while `SandboxPolicy().allow_execution` remains `False` by default. No Docker operations were performed in Phase 2.

---

## 20. Phase 3 Readiness

Phase 2 is **COMPLETE** (`LIVE_VERIFIED`).

- **Reconciliation (2026-12-21):** `env.py` defaults to process-env-first precedence unless `--prefer-dotenv` is passed. Probe 4 combined breakdown (`.forgezero/reports/phase2_live_verify.json`): `input_tokens=429`, `output_tokens=105`, `total_tokens=534`, `elapsed_seconds=0.981` (`usage_summary`: `4` req, `1536` total tokens, `4.100s`, `usage_complete=true`). Added opt-in sliding 60s TPM window pacer (`tpm_limit`), `build_tpm_tier_profile("free" | "developer")`, and opt-in `PricingConfig` (`actual_billed_usd=None`; `estimated_cost_usd` remains `None` by default). Latest full regression suite: **`217 passed, 3 skipped`**.
