# ForgeZero — Phase 4: Three-Agent Production Team (ATLAS, FORGE, SENTINEL)

**Project:** ForgeZero — Autonomous Self-Healing Software Factory  
**Date:** 2026-12-21  
**Status:** **COMPLETE** (`REGISTERED`, `AUTHENTICATED`, `CONNECTED`, and **`LIVE_VERIFIED`** (`HANDOVER_READY`) in `"ForgeZero Factory"` room `9fc4990c-1d34-4847-ba8f-249d4e820af8`; `.forgezero/reports/phase4_connections.json` and `.forgezero/reports/phase4_live_verify.json`).

---

## 1. Phase Status

- **Code & Protocol:** `IMPLEMENTED` and `UNIT TESTED` (latest full suite: **176 passed, 3 skipped**).
- **Live Production BAND Registration & Authentication (`bootstrap_team.py --register --ensure-room`):** `REGISTERED` & `AUTHENTICATED` (8 total remote agents: 5 pre-existing untouched + 3 new production agents).
  - Room `"ForgeZero Factory"`: `9fc4990c-1d34-4847-ba8f-249d4e820af8`
  - `ATLAS` (`forgezero_atlas`): `058108d8-1835-4069-90f9-f7a70c25d429` (`READY`)
  - `FORGE` (`forgezero_forge`): `a23366c9-1134-4fef-a2e9-34601e17f681` (`READY`)
  - `SENTINEL` (`forgezero_sentinel`): `5f6f36e1-23b9-4005-815c-68504ec1ed2a` (`READY`)
- **Live WebSocket Connections (`verify_team.py --verify-connections`):** `CONNECTED` (`clean_shutdown: true`, saved to `.forgezero/reports/phase4_connections.json`).
- **Live 3-Agent Coordination Handoff (`verify_team.py --verify-handoff`):** **`LIVE_VERIFIED`** (`HANDOVER_READY`, `clean_shutdown: true`, `.forgezero/reports/phase4_live_verify.json`):
  1. `ATLAS -> FORGE`: `TASK_ASSIGNMENT` (hop 1)
  2. `FORGE -> ATLAS`: `IMPLEMENTATION_SUBMISSION` (hop 2; recovered from 1 Groq 429 retry)
  3. `ATLAS -> SENTINEL`: `VERIFICATION_REQUEST` (hop 3)
  4. `SENTINEL -> ATLAS`: `VERIFICATION_APPROVED` (hop 4, `sentinel_approvals: {"corr-2b575a8d": "hoff-5b811a7289"}`)
  5. `ATLAS -> FORGE`: `HANDOVER_READY` (hop 5)

---

## 2. Skills Discovered, Read, and Applied

| Skill | Status | How It Influenced Phase 4 |
| :--- | :--- | :--- |
| `architecture` | Read & Applied | Kept production `src/forgezero/agents/` modular with zero local message bus. |
| `python` | Read & Applied | Guided `StrEnum`, frozen dataclasses, `Protocol` transport abstraction, and Python 3.13 typing. |
| `api-integration` | Read & Applied | Guided `human_api_profile` + `human_api_messages` operator trigger and BAND event handling. |
| `test-driven-development` | Read & Applied | Guided isolated unit tests and test-only `InMemoryBandTransport` strictly inside `tests/`. |
| `stride-analysis-patterns` / `threat-mitigation-mapping` | Read & Applied | Guided default-deny permission matrix, anti-spoofing checks, ATLAS approval invariant, and cross-layer redaction. |

**Discovery Limitations:** `async-python-patterns`, `error-handling-patterns`, `python-error-handling`, `python-resilience`, `secrets-management`, `verification-before-completion`, `python-testing-patterns`, and `multi-agent-architecture` were listed in the `<skills>` exclusion notice without accessible paths.

---

## 3. Baseline Phases 0–3 State & Reports

- **Phase 0 ([PHASE_0_PROJECT_FOUNDATION.md](./PHASE_0_PROJECT_FOUNDATION.md)):** `COMPLETE` (Python 3.13.18, `uv`, `uv.lock`, `src/forgezero/env.py` present).
- **Phase 1 ([PHASE_1.md](./PHASE_1.md)):** `COMPLETE` (`LIVE_VERIFIED` in `.forgezero/reports/phase1_live_verify.json`; `docker/sandbox/Dockerfile` pins `python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7`, while `phase1_live_verify.json` recorded `base_image_digest: {"status": "UNVERIFIED", "repo_digest": ""}`; `SandboxPolicy().allow_execution` remains `False` by default).
- **Phase 2 ([PHASE_2.md](./PHASE_2.md)):** `COMPLETE` (`LIVE_VERIFIED` all 4 probes in `.forgezero/reports/phase2_live_verify.json`: 4 requests, 1,536 total tokens, 4.100s).
- **Phase 3 ([PHASE_3.md](./PHASE_3.md)):** `COMPLETE` (`REPLY_VERIFIED` in `.forgezero/reports/phase3_live_verify.json`, room `9d77b57d-acb7-4787-8ab4-a65783388d21`, reusing probe sender `forgezero_probe_sender` (`71ae2063-0d3f-47a7-b606-61829a3845cf`) + responder, 731 total tokens, 5.892s, `band-sdk==9.3.1`).

---

## 4. Three-Agent Architecture

```text
Human Operator (BAND_USER_API_KEY via human_api_messages.send_my_chat_message)
        │
        ▼ (BAND Room: "ForgeZero Factory")
┌──────────────────────────────────────────────────────────────────────┐
│  ATLAS (forgezero_atlas)  <── BAND ──>  FORGE (forgezero_forge)      │
│           ▲                                       │                  │
│           └─────── BAND ────> SENTINEL (forgezero_sentinel)          │
└──────────────────────────────────────────────────────────────────────┘
  Each ProductionAgentRuntime owns:
    - Independent ConversationSession (system_prompt=mandate, pin_first_turn=True)
    - Independent RunBudgetTracker + SQLite BoundedDeduplicator
    - Independent BandAgentTransport (agent-scoped key in .forgezero/band/secrets/)
  Shared across all 3 runtimes:
    - Single InferenceGateway (asyncio.Semaphore(1) -> groq:openai/gpt-oss-20b)
    - FactoryTeamCoordinator (room roster, room_budget, max_hops, ATLAS approval invariant)
```

*(Production code contains zero local message bus; `InMemoryBandTransport` exists strictly inside `tests/test_agents_runtime_and_team.py`.)*

---

## 5. Roles, Generic Mandates, and Default-Deny Permissions

| Role | Default Slug | Mandate SHA-256 | Allowed Emit Types | Allowed Recipients |
| :--- | :--- | :--- | :--- | :--- |
| `ATLAS` | `forgezero_atlas` | `8974d7b5c6b4d04a604bc7b6a71a6d4c31fd2ac5c1d418ca6bd5dc09b1422b03` | `TASK_ASSIGNMENT`, `CLARIFICATION_REQUEST`, `VERIFICATION_REQUEST`, `STATUS_UPDATE`, `HANDOVER_READY`, `ESCALATION_BLOCKED` | `FORGE`, `SENTINEL` (plus `None` for terminal) |
| `FORGE` | `forgezero_forge` | `2f811a3ca5e3ebcd2a28fc6609d326c03086c5091f2d99a4cd170c7c1feb3954` | `IMPLEMENTATION_SUBMISSION`, `REPAIR_SUBMISSION`, `CLARIFICATION_REQUEST`, `STATUS_UPDATE`, `ESCALATION_BLOCKED` | `ATLAS`, `SENTINEL` |
| `SENTINEL` | `forgezero_sentinel` | `a3b1d1bae3796ce4e40dd6ecff6500ad4058b6c3316a7602aeb412e6c6b537ee` | `VERIFICATION_APPROVED`, `DEFECT_REPORT`, `CLARIFICATION_REQUEST`, `STATUS_UPDATE`, `ESCALATION_BLOCKED` | `ATLAS`, `FORGE` |

**Phase 4 Hard Tool Lock (all 3 roles):** `allowed_tool_names=frozenset()`, `can_read_workspace=False`, `can_modify_files=False`, `can_run_git=False`, `can_execute_code=False`, `can_access_docker=False`.

---

## 6. Typed Handoff Protocol & Invariants

- **Schema ([src/forgezero/agents/handoffs.py](../src/forgezero/agents/handoffs.py)):** Strict Pydantic v2 `HandoffEnvelope` (`extra="forbid"`, `protocol_version="1.0"`, `coordination_only=True` enforced in Phase 4, bounded `summary`/`details`/`evidence_refs` rejecting fabricated commit/test claims) and `AgentDecision` for Groq `output_type`.
- **Wire Format:** `@<recipient_agent_name> [<FROM> -> <TO> | <TYPE> | hop=<n> | corr=<id>]\n<summary>\n\n\`\`\`forgezero-handoff\n...\n\`\`\`` (readable in BAND Desktop exports and bounded by `max_message_bytes=16384`).
- **Verified-Execution Seam (`coordination_only=False`):** `HandoffEnvelope`, `parse_band_message`, and `validate_incoming_handoff` now accept opt-in `allow_verified_execution: bool = False` (default remains `coordination_only=True` for Phase 4 compatibility). When `allow_verified_execution=True`, `coordination_only=False` is permitted **only** if `evidence_refs` includes a real `commit:<7-40 hex sha>` entry.
- **Anti-Spoofing, Operator Trigger & ATLAS Invariant:** `validate_incoming_handoff` verifies `event.sender_id` in `peer_roster`, `envelope.from_role == authenticated_sender_role`, `to_role == self_role`, explicit `@mention`, permission matrix, and `hop_count <= max_hops`. An explicitly configured `operator_sender_id` targeting `ATLAS` with a plain-text `@mention` spec bypasses `peer_roster` and the fenced-JSON envelope check (`is_operator` path in `ProductionAgentRuntime.handle_raw_event`), while unknown plain-text senders remain dropped. `ProductionAgentRuntime` normalizes nested `AgentDecision.details` values and infers default recipients for standard non-terminal handoff types when `to_role` is omitted, while still enforcing outbound `validate_handoff_permission` and blocking `ATLAS` from emitting `HANDOVER_READY` without an authenticated `SENTINEL` `VERIFICATION_APPROVED`. `scripts/team/verify_team.py --verify-handoff` sets `max_requests_per_run=16`, `max_tokens_per_run=24000`, `max_retries=2`, and `max_hops=6`.

---

## 7. Threat Model & Cross-Layer Security

- **Spoofing / Self-Approval:** Blocked by `peer_roster` lookup, outbound `validate_handoff_permission`, and `sentinel_approvals_by_correlation`.
- **Loops / Flooding / Cost Overruns:** Blocked by `self_agent_id` check, `BoundedDeduplicator` (SQLite-backed), `max_hops=6`, shared `asyncio.Semaphore(1)`, per-agent + room-level `RunBudgetTracker`, and `max_run_seconds=180.0`.
- **Credential Leakage:** All agent keys and `GROQ_API_KEY` are passed via `extra_secrets` to `sanitize_error_message` / `sanitize_band_error`. On Windows, `.forgezero/band/secrets/` uses atomic `mkstemp` + `os.replace` and inherits directory NTFS ACLs rather than enforcing POSIX `0600` mode bits.
- **Residual Risk:** Prompt-injection hygiene in mandates reduces override risk but does not guarantee immunity; deterministic schema, permission, and ATLAS-approval invariants remain the hard enforcement boundary.

---

## 8. Automated vs. Live Verification Results

### Automated (Executed in Sandbox after Final Refactor)
- `uv lock --check` → **PASS** (`Resolved 55 packages in 1ms`)
- `uv run --no-sync ruff check src tests scripts` → **PASS** (`All checks passed!`)
- `uv run --no-sync ruff format --check src tests scripts` → **PASS** (`85 files already formatted`)
- `uv run --no-sync pytest -q -rs --basetemp=.pytest_tmp` → **PASS** (**176 passed, 3 skipped in 14.98s** across Phases 0–8, including `operator_sender_id`, `opt_in_verified_execution_mode`, and `runtime_infers_default_recipient_and_normalizes_details` tests):
  - `SKIPPED [1] tests\test_sandbox.py:103` (`WinError 1314` symlink privilege)
  - `SKIPPED [1] tests\test_sandbox.py:137` (NTFS junction permission/target exists)
  - `SKIPPED [1] tests\test_tools_workspace.py:80` (NTFS junction permission/target exists)

### Live Production Verification
- `scripts/team/bootstrap_team.py --status / --register --ensure-room --confirm-production-agents`: **`REGISTERED` & `AUTHENTICATED`** (`ATLAS`, `FORGE`, `SENTINEL` in room `9fc4990c-1d34-4847-ba8f-249d4e820af8`)
- `scripts/team/verify_team.py --verify-connections`: **`CONNECTED`** (`.forgezero/reports/phase4_connections.json`)
- `scripts/team/verify_team.py --verify-handoff`: **`LIVE_VERIFIED`** (`HANDOVER_READY`, `clean_shutdown: true`, `.forgezero/reports/phase4_live_verify.json`)

---

## 9. Token Usage, Latency & Remote Identities

- **Production Agent IDs (`ForgeZero Factory`, `9fc4990c-1d34-4847-ba8f-249d4e820af8`):**
  - `forgezero_atlas`: `058108d8-1835-4069-90f9-f7a70c25d429`
  - `forgezero_forge`: `a23366c9-1134-4fef-a2e9-34601e17f681`
  - `forgezero_sentinel`: `5f6f36e1-23b9-4005-815c-68504ec1ed2a`
- **Live Handoff Metrics (`.forgezero/reports/phase4_live_verify.json`, echo token `FZ-TEAM-A39BCB7A`):** `6` requests attempted / `5` succeeded (`1` 429 retry recovered), `input_tokens=5675`, `output_tokens=2074`, `total_tokens=7749`, `elapsed_seconds=12.289s`, `clean_shutdown=true`, `status=LIVE_VERIFIED` (`ATLAS`: `3` req / `4915` tok; `FORGE`: `2` attempted, `1` ok / `1489` tok; `SENTINEL`: `1` req / `1345` tok).

---

## 10. Files Created and Modified

- Modified: [src/forgezero/inference/gateway.py](../src/forgezero/inference/gateway.py) (optional `budgets` sequence for per-agent + room-level tracking)
- Created:
  - [src/forgezero/agents/\_\_init\_\_.py](../src/forgezero/agents/__init__.py)
  - [src/forgezero/agents/roles.py](../src/forgezero/agents/roles.py)
  - [src/forgezero/agents/mandates.py](../src/forgezero/agents/mandates.py)
  - [src/forgezero/agents/permissions.py](../src/forgezero/agents/permissions.py)
  - [src/forgezero/agents/handoffs.py](../src/forgezero/agents/handoffs.py)
  - [src/forgezero/agents/runtime.py](../src/forgezero/agents/runtime.py)
  - [src/forgezero/agents/team.py](../src/forgezero/agents/team.py)
  - [scripts/team/bootstrap_team.py](../scripts/team/bootstrap_team.py)
  - [scripts/team/verify_team.py](../scripts/team/verify_team.py)
  - [tests/test_agents_mandates_permissions.py](../tests/test_agents_mandates_permissions.py)
  - [tests/test_agents_handoffs.py](../tests/test_agents_handoffs.py)
  - [tests/test_agents_runtime_and_team.py](../tests/test_agents_runtime_and_team.py)
  - [docs/PHASE_4.md](./PHASE_4.md) (only new Phase 4 Markdown document)

---

## 11. Blockers, Eligibility, and Phase 5 Prerequisites

- **Remaining Phase 4 Action:** None — all Phase 4 checks (`REGISTERED`, `AUTHENTICATED`, `CONNECTED`, `HANDOVER_READY`) are `LIVE_VERIFIED`.
- **2026-12-21 Code-Doc Reconciliation:** `scripts/team/verify_team.py` configures `max_hops=8`, `max_retries=3`, `max_requests_per_run=18`, `max_tokens_per_run=28000`, `max_run_seconds=180.0`. Latest full suite: **`217 passed, 3 skipped`**.
- **Hackathon Eligibility:** Phase 0 organizer questions (`band-sdk` seats vs. BAND Desktop seats, room export, Groq `openai/gpt-oss-20b` track eligibility) remain `UNVERIFIED`.
- **Phase 5 Readiness:** Completed (`LIVE_VERIFIED` in `.forgezero/reports/phase5_live_verify.json`); `SandboxPolicy().allow_execution` remains `False` by default.
