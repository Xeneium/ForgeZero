# ForgeZero — Phase 3: BAND Communication Integration and Live Agent Verification

**Project:** ForgeZero — Autonomous Self-Healing Software Factory  
**Date:** 2026-12-17  
**Status:** **COMPLETE** (official `band-sdk==9.3.1` integrated, 113 unit tests pass with 2 skipped, Ruff checks pass, and all live BAND Probes 3A–3H **`LIVE VERIFIED` / `REPLY_VERIFIED`** in `.forgezero/reports/phase3_live_verify.json`).

---

## 1. Phase Objective and Status

Phase 3 establishes the reusable BAND communication layer (`forgezero.band`), integrates it with the Phase 2 Groq intelligence layer (`forgezero.inference`), and validates real end-to-end agent provisioning, authentication, WebSocket room communication, and Groq-backed replies.

- **Status:** `COMPLETE` (`IMPLEMENTED`, `UNIT TESTED`, `REGISTERED`, `AUTHENTICATED`, `CONNECTED`, `MESSAGE DELIVERED`, and `REPLY VERIFIED`).

---

## 2. Existing Workflow Preservation

- Preserved Phase 0 ([PHASE_0_PROJECT_FOUNDATION.md](./PHASE_0_PROJECT_FOUNDATION.md), `tests/test_foundation.py`).
- Preserved Phase 1 ([PHASE_1.md](./PHASE_1.md), `src/forgezero/sandbox.py`, `SandboxPolicy().allow_execution is False`).
- Preserved Phase 2 ([PHASE_2.md](./PHASE_2.md), `src/forgezero/inference/`, `openai/gpt-oss-20b` on Groq Cloud).
- No second Groq inference layer was created; `DiagnosticResponder` delegates directly to `InferenceGateway`.

---

## 3. Previous Phase Baseline Results

Re-verified before Phase 3 edits:
- `uv lock --check` → **PASS** (`Resolved 32 packages in 1ms`)
- `uv run --no-sync ruff check src tests scripts` → **PASS**
- `uv run --no-sync ruff format --check src tests scripts` → **PASS** (`19 files already formatted`)
- `uv run --no-sync pytest -v` → **74 passed, 1 skipped in 1.89s**

---

## 4. Antigravity Skills Discovered and Applied

| Skill | Status | How It Influenced Phase 3 |
| :--- | :--- | :--- |
| `api-integration` | Read & Applied | Guided REST/WebSocket chaining, idempotency/deduplication, and bounded exponential backoff. |
| `python` | Read & Applied | Guided `StrEnum` states, frozen dataclasses, and Python 3.13 typing. |
| `test-driven-development` | Read & Applied | Guided isolated mocked unit tests for provisioning, transport, events, and Groq bridge. |
| `stride-analysis-patterns` / `threat-mitigation-mapping` | Applied | Guided credential separation, self-echo/loop prevention, and origin allowlisting. |

**Discovery Limitations:** `async-python-patterns`, `error-handling-patterns`, `python-error-handling`, `python-resilience`, `secrets-management`, `verification-before-completion`, and `python-testing-patterns` were listed in the `<skills>` exclusion notice without accessible paths.

---

## 5. Official BAND Documentation References

Retrieved via `search_web` on **2026-12-17** and verified against installed `band-sdk==9.3.1`:
- `https://docs.band.ai/` — Hybrid WebSocket Subscriptions API + REST Agent API (`/api/v1/agent/chats`, `/api/v1/me`), mention-driven routing.
- `https://github.com/band-ai/band-sdk-python` — Official `band-sdk` (`AsyncRestClient`, `WebSocketClient`, `PydanticAIAdapter`).
- `https://github.com/band-ai/add-band` (`register-agent.sh`, `ONBOARDING-RECOVERY.md`, `verify_agent_reply.py`) — Scoped agent credential minting, 401/403 recovery protocol, and `@mention` reply verification.

---

## 6. SDK Dependency Decisions

- Installed `band-sdk[pydantic-ai]` via `uv add "band-sdk[pydantic-ai]"` (`band-sdk==9.3.1`, `band-sdk-core==7.0.1`, `band-client-rest==0.0.57`, `phoenix-channels-python-client==0.5.3`, `websockets==17.4`).
- Integrated `AsyncRestClient` and `WebSocketClient` directly with Phase 2's `InferenceGateway` rather than letting `PydanticAIAdapter` bypass Phase 2's `RunBudgetTracker`, `GroqModelFactory`, and `ConversationSession`.

---

## 7. Communication Architecture

```text
BandProvisioner (BAND_USER_API_KEY)
  ├── list_my_agents() / register_my_agent() -> CredentialStore (.forgezero/band/)
  └── DiagnosticRoomManager -> ensure_diagnostic_room()

BandAgentTransport (Agent-scoped API key)
  ├── WebSocketClient (wss://app.band.ai/api/v1/socket/websocket)
  │     └── join_agent_rooms_channel() + join_chat_room_channel()
  └── AsyncRestClient (https://app.band.ai)
        └── get_agent_me(), create_agent_chat_message()
              ▲
              │
DiagnosticResponder
  └── parse_and_validate_event -> should_respond (self/room/sender/mention/dedup)
        └── Phase 2 InferenceGateway (groq:openai/gpt-oss-20b)
```

---

## 8. Configuration and Credential Handling

- [src/forgezero/band/config.py](../src/forgezero/band/config.py) & [src/forgezero/env.py](../src/forgezero/env.py): `BandConfig` enforces `https://app.band.ai` / `https://api.band.ai` and `wss://app.band.ai` / `wss://api.band.ai`, finite timeouts (`15.0s`), bounded reconnects (`2`), and message size (`16384` bytes). `load_band_config` uses the shared `env.py` helper (`utf-8-sig` BOM stripping, case-insensitive normalization, duplicate conflict detection, and process-env-first precedence by default; opt-in `--prefer-dotenv` on CLIs).
- [src/forgezero/band/credentials.py](../src/forgezero/band/credentials.py): `CredentialStore` enforces agent slug validation (`_AGENT_SLUG_RE`), separates non-secret metadata (`.forgezero/band/registry.json`) from scoped agent secrets (`.forgezero/band/secrets/<name>.secret.json`), writes atomically via `tempfile.mkstemp` + `os.replace`, refuses accidental overwrites, and is gitignored via `.forgezero/` in [.gitignore](../.gitignore). Note: On Windows, `tempfile.mkstemp` + `os.replace` provides atomic writes, while file access control inherits directory NTFS ACLs rather than enforcing POSIX `0600` mode bits.

---

## 9. Existing-Agent Discovery

- [src/forgezero/band/provisioning.py](../src/forgezero/band/provisioning.py): `BandProvisioner.discover_agents` queries `human_api_agents.list_my_agents()`, detects duplicate remote names, checks local `CredentialStore`, and marks missing local credentials as `RECONCILIATION_REQUIRED` without deleting or rotating remote agents. HTTP 401 failures surface sanitized diagnostic hints (revoked key, stale env var, BOM/quotes, or deployment mismatch).

---

## 10. Registration and Reconciliation Workflow

- [scripts/band/bootstrap.py](../scripts/band/bootstrap.py) defaults to `--dry-run` (zero remote mutations), supports read-only `--status` (`READY`, `MISSING_REMOTE`, `RECONCILIATION_REQUIRED`, `DUPLICATE_REMOTE_NAME`, `AUTH_FAILED`), and requires `--register` to create missing identities (defaulting to `forgezero_probe_sender` and `forgezero_probe_responder`, overridable via `--sender-name` / `--responder-name`).
- Parses both nested (`data.agent.id`, `data.credentials.api_key`) and flat (`data.id`, `data.api_key`) responses, and records a sanitized `RECONCILIATION_REQUIRED` checkpoint if local persistence fails after remote creation.

---

## 11. Authentication Verification

- `BandProvisioner.verify_agent_identity` and `BandAgentTransport.verify_identity` call `agent_api_identity.get_agent_me()` with the agent-scoped key and verify the returned `id` matches `record.agent_id`.

---

## 12. WebSocket Lifecycle

- [src/forgezero/band/transport.py](../src/forgezero/band/transport.py): Explicit `ConnectionState` (`DISCONNECTED`, `CONNECTING`, `CONNECTED`, `RECONNECTING`, `STOPPING`, `STOPPED`, `FAILED`), bounded `connect_timeout_seconds`, bounded exponential backoff + jitter up to `max_reconnect_attempts`, `rejoin_rooms()` to restore subscribed rooms without duplicate callbacks, and `list_messages()` for bounded REST catch-up.

---

## 13. Room and Membership Handling

- `DiagnosticRoomManager.ensure_diagnostic_room` discovers or explicitly creates the single `"ForgeZero Diagnostic"` room and adds only the diagnostic sender and responder agent IDs.

---

## 14. Message and Mention Handling

- [src/forgezero/band/events.py](../src/forgezero/band/events.py): `parse_and_validate_event` validates IDs, room, sender, non-empty content, and UTF-8 byte length; `should_respond` blocks self-messages, wrong rooms, unauthorized senders, and unmentioned messages. `summarize_event_schema` captures sanitized `{field: type}` schemas for live verification.

---

## 15. Deduplication and Retry Behavior

- `BoundedDeduplicator` supports both fast in-memory FIFO (`maxlen=1024`) and durable workspace-local SQLite persistence (`store_path=.forgezero/band/state/dedup.db`, `UNIT TESTED` across restarts). Remaining risk: BAND does not guarantee exactly-once delivery across ambiguous network timeouts.

---

## 16. Groq Integration

- [src/forgezero/band/bridge.py](../src/forgezero/band/bridge.py): `DiagnosticResponder` routes authorized challenges through Phase 2's `InferenceGateway` (`groq:openai/gpt-oss-20b`) with an isolated `ConversationSession`, `max_messages_per_run=1`, `max_replies_per_room=1`, `correlation_id` loop guard, and cross-layer `extra_secrets` redaction. (`PydanticAIAdapter` from `band-sdk[pydantic-ai]` is intentionally bypassed so Phase 2's `RunBudgetTracker`, `GroqModelFactory`, and `ConversationSession` remain enforced.)

---

## 17. Security Threat Model

| Threat | Control | Status |
| :--- | :--- | :--- |
| Agent impersonation / key misuse | Separate `BAND_USER_API_KEY` vs scoped agent keys + `get_agent_me()` check | `IMPLEMENTED` / `UNIT TESTED` |
| Credential leakage | `SecretStr`, `sanitize_band_error`, `.forgezero/` gitignored, atomic writes | `IMPLEMENTED` / `UNIT TESTED` |
| Reply loops / self-echo / flooding | `self_message` guard, `allowed_sender_ids`, `allowed_room_id`, mention check, `max_messages_per_run` | `IMPLEMENTED` / `UNIT TESTED` |
| Duplicate delivery / replay | `BoundedDeduplicator` (`maxlen=1024`) | `IMPLEMENTED` / `UNIT TESTED` |
| Prompt injection | Generic responder mandate + untrusted-data framing + no code/shell/file tools | `IMPLEMENTED` (residual risk remains; prompts alone do not prevent injection) |

---

## 18. External Data Flow

- **To BAND (`https://app.band.ai`, `wss://app.band.ai`):** Agent auth headers, room/participant queries, and diagnostic challenge/reply messages.
- **To Groq (`https://api.groq.com`):** Only the sanitized diagnostic challenge prompt (never `BAND_USER_API_KEY`, `.env`, or unrelated workspace files).

---

## 19. Automated Test Results

Executed after the final code edit:
- `uv lock --check` → **PASS** (`Resolved 55 packages in 1ms`)
- `uv run --no-sync ruff check src tests scripts` → **PASS** (`All checks passed!`)
- `uv run --no-sync ruff format --check src tests scripts` → **PASS** (`38 files already formatted`)
- `uv run --no-sync pytest -v` → **PASS** (**113 passed, 2 skipped in 2.50s** across full suite; `test_symlink_escape_is_blocked` and `test_windows_junction_escape_is_blocked` skipped in sandbox).

---

## 20. Live BAND Validation Results

Executed with user authorization against `https://app.band.ai` and `wss://app.band.ai/api/v1/socket/websocket` (`.forgezero/reports/phase3_live_verify.json`):
- **Probe 3A (`bootstrap.py --status`):** `LIVE VERIFIED` — `forgezero_probe_sender` and `forgezero_probe_responder` initially `MISSING_REMOTE`.
- **Probe 3B–3C (`bootstrap.py --register`):** `REGISTERED` & `AUTHENTICATED` via `agent_api_identity.get_agent_me()`:
  - `forgezero_probe_sender`: `71ae2063-0d3f-47a7-b606-61829a3845cf` (`READY`)
  - `forgezero_probe_responder`: `a2660cc6-17e3-4551-8f00-7a1f596953da` (`READY`)
- **Probe 3D–3E (`verify_comms.py --verify-connection`):** `CONNECTED` to dedicated room `ForgeZero Diagnostic` (`9d77b57d-acb7-4787-8ab4-a65783388d21`).
- **Probe 3F–3H (`verify_comms.py --verify-reply`):** `MESSAGE DELIVERED` & `REPLY VERIFIED` (`clean_shutdown=true`, `status="REPLY_VERIFIED"`).

---

## 21. Actual Groq-Backed Reply Evidence

- **Challenge Token:** `FZ-PROBE-CEC1B489` (`challenge_message_id=5cbab50a-2d97-47d0-8e22-ec16be6458c5`)
- **Responder Outcome:** `processed=true`, `reason="replied"`, `reply_message_id=17fa1a5d-1a54-4bc1-87cb-fc13cb505e22`, `inference_model="openai/gpt-oss-20b"`
- **Sender Observed Reply:** `@[[71ae2063-0d3f-47a7-b606-61829a3845cf]] @forgezero_probe_sender Acknowledged diagnostic challenge token: FZ-PROBE-CEC1B489.`

---

## 22. Request Counts, Token Usage, and Latency

- **Groq Requests:** `1` (`requests_succeeded=1`, `requests_failed=0`)
- **Tokens (provider-reported):** `input_tokens=332`, `output_tokens=399`, `total_tokens=731`
- **Elapsed Time:** `5.892s`

---

## 23. Remote Resources Created or Reused

- Agent `forgezero_probe_sender` (`71ae2063-0d3f-47a7-b606-61829a3845cf`)
- Agent `forgezero_probe_responder` (`a2660cc6-17e3-4551-8f00-7a1f596953da`)
- Diagnostic Room `ForgeZero Diagnostic` (`9d77b57d-acb7-4787-8ab4-a65783388d21`)

---

## 24. Files Created and Modified

- Modified: [.gitignore](../.gitignore), [pyproject.toml](../pyproject.toml), [uv.lock](../uv.lock)
- Created:
  - [src/forgezero/band/\_\_init\_\_.py](../src/forgezero/band/__init__.py)
  - [src/forgezero/band/errors.py](../src/forgezero/band/errors.py)
  - [src/forgezero/band/config.py](../src/forgezero/band/config.py)
  - [src/forgezero/band/credentials.py](../src/forgezero/band/credentials.py)
  - [src/forgezero/band/provisioning.py](../src/forgezero/band/provisioning.py)
  - [src/forgezero/band/events.py](../src/forgezero/band/events.py)
  - [src/forgezero/band/transport.py](../src/forgezero/band/transport.py)
  - [src/forgezero/band/bridge.py](../src/forgezero/band/bridge.py)
  - [scripts/band/bootstrap.py](../scripts/band/bootstrap.py)
  - [scripts/band/verify_comms.py](../scripts/band/verify_comms.py)
  - [tests/test_band_config.py](../tests/test_band_config.py)
  - [tests/test_band_credentials.py](../tests/test_band_credentials.py)
  - [tests/test_band_provisioning.py](../tests/test_band_provisioning.py)
  - [tests/test_band_transport.py](../tests/test_band_transport.py)
  - [tests/test_band_events_and_bridge.py](../tests/test_band_events_and_bridge.py)
  - [docs/PHASE_3.md](./PHASE_3.md) (only new Phase 3 Markdown file)

---

## 25. Known Limitations and Outstanding Blockers

- **Technical Blockers:** None. All live BAND and Groq probes passed.
- **SDK Alignment Notes (fixed during live verification):** `CreateMyChatRoomRequestChat` uses `title` (not `name`), `ParticipantRequest` uses `participant_id` (not `agent_id`), `ChatMessageRequestMentionsItem` uses `kind="mention"`, `WebSocketClient` requires `async with` (`__aenter__`/`__aexit__`) and synchronous `on_ready`, and `MessageCreatedPayload` on `chat_room:{id}` sends `chat_room_id=None`.

---

## 26. Deferred Phase 1 Docker Issue

- Resolved: Phase 1 is `COMPLETE` (`LIVE_VERIFIED`), while `SandboxPolicy().allow_execution` remains `False` by default in production code.

---

## 27. Hackathon Eligibility Uncertainties

Unresolved from Phase 0 (require organizer confirmation):
- Whether custom `band-sdk` Python agents qualify as BAND Desktop agent seats and satisfy the room export requirement.
- Whether Groq-hosted `openai/gpt-oss-20b` qualifies for all judging tracks.
- Whether offline/container rules apply only to generated stage deliverables.

---

## 28. Phase 4 Readiness

Phase 3 is **COMPLETE** (`REPLY_VERIFIED`).

- **Reconciliation (2026-12-21):** `BoundedDeduplicator` supports durable workspace-local SQLite persistence across restarts. Diagnostic probe agents (`forgezero_probe_sender`, `forgezero_probe_responder`, room `ForgeZero Diagnostic`) remain untouched and isolated from production/submission rooms. Latest full regression suite: **`217 passed, 3 skipped`**.
