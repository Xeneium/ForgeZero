# ForgeZero

**Specify. Build. Verify. Ship.**

ForgeZero is an autonomous, multi-agent software factory prototype built on Python 3.13. It takes a software specification, decomposes it into scoped tasks, implements candidate changes in an isolated Git workspace, writes independent acceptance tests, verifies exact committed snapshots inside a restricted CPU-only Docker sandbox, and runs bounded repair loops before handing over verified work.

> **Status: Prototype — Not Production-Ready.** Unit and mocked integration tests cover core workflows and security boundaries, but live end-to-end reliability, current Docker daemon isolation inside restricted environments, OS-level ACL verification, and independent supply-chain/CVE scanning remain open. See [Security Audit Report](security-audit/SECURITY_AUDIT_REPORT.md) and [Production-Readiness Roadmap](docs/PRODUCTION_READINESS.md).

---

## Problem It Addresses

Single-prompt coding agents routinely self-approve unverified changes, mix dirty working-tree edits into reported results, or execute untrusted code directly on the host. ForgeZero enforces structural separation between planning, implementation, and independent verification:

- Every implementation and repair submission targets an exact Git commit SHA.
- Acceptance tests are locked with SHA-256 checksums and executed against clean streamed snapshots exported from Git (never dirty working-tree files).
- Execution is fail-closed (`SandboxPolicy().allow_execution` defaults to `False`) and runs CPU-only, non-root, capability-dropped, read-only root, `--network=none` Linux containers when explicitly enabled.
- Coordination over BAND uses strict typed handoff envelopes bound to run ID, correlation ID, task ID, sender identity, recipient role, acknowledged message ID, exact rendered content, and commit SHA.

---

## Architecture & Agent Roles

### Default 3-Role Factory

| Role | Responsibility | Boundaries |
| :--- | :--- | :--- |
| **ATLAS** | Plans specifications into dependency-ordered tasks, delegates over BAND, tracks state, emits final `HANDOVER_READY`. | No file writes, no test execution, cannot approve without verified `SENTINEL` evidence. |
| **FORGE** | Implements scoped tasks and targeted defect repairs inside an isolated task Git repository and commits candidate SHAs. | Cannot modify locked acceptance tests, approve its own work, or emit handover approval. |
| **SENTINEL** | Generates independent acceptance suites, exports exact committed snapshots, runs `pytest` and `ruff` in Docker, emits `DEFECT_REPORT` or `VERIFICATION_APPROVED`. | No write/commit access to the candidate repository; fails closed if the sandbox is blocked or unavailable. |

### Optional 6-Role Extended Team (`--extended-team`)

When enabled, three advisory BAND seats with zero model tools wrap the factory workflow:

- **CARTOGRAPHER** — extracts traceable requirements, acceptance criteria, and ambiguities from the specification.
- **WARDEN** — reviews exact-commit functional, sandbox, secret-scan, and dependency-gate evidence (`VERIFIED` / `FAILED` / `UNKNOWN`).
- **INTEGRATOR** — prepares handover approval bound to the exact commit SHA and SHA-256 `evidence_id`.

```mermaid
flowchart LR
    OP["Operator Spec (BAND User Key)"] -->|"BAND Room"| ATLAS
    ATLAS -->|"TASK_ASSIGNMENT"| FORGE
    FORGE -->|"git_commit (exact SHA)"| REPO["Isolated Task Git Repo"]
    FORGE -->|"IMPLEMENTATION_SUBMISSION (commit SHA)"| SENTINEL
    REPO -->|"Streamed git archive (bounded tar)"| SBX["CPU-Only Docker Sandbox (--network=none)"]
    SENTINEL -->|"Locked Tests + Ruff"| SBX
    SBX -->|"DEFECT_REPORT"| FORGE
    SBX -->|"VERIFICATION_APPROVED"| ATLAS
    ATLAS -->|"Post-Run Clean-Room Audit"| OUT["Verified Commit & SHA-256 Bundle"]
```

### BAND Coordination & Guarantees

- All inter-agent messages traverse the official `band-sdk` REST/WebSocket transport using separate per-agent credentials.
- Rehearsal inboxes enforce bounded queue capacity (`maxsize=64` by default), pre-enqueue room/sender/mention filtering, non-poisoning deduplication, and per-sender sliding-window rate limits.
- `_wait_for_handoff` binds accepted handoffs to the active run ID, `correlation_id`, `handoff_id`, acknowledged BAND `message_id`, exact rendered message body, sender ID, recipient role, handoff type, task ID, and commit SHA, and rejects already-consumed `handoff_id` replays within the active run.
- **Delivery guarantee limitation:** Local deduplication and `handoff_id` tracking reject observed duplicates within bounded windows; ForgeZero does **not** claim platform-wide exactly-once delivery.

---

## Inference Provider & External Data Flow

- **Locked provider & model:** `groq` / `openai/gpt-oss-20b` via `https://api.groq.com` (no silent provider or model fallbacks).
- **Hardware policy:** CPU-only; Ollama, local LLMs, CUDA, local GPUs, and GPU-enabled containers are not used or permitted.
- **External data flow:** Specifications, task descriptions, acceptance criteria, advisory checklists, defect excerpts, and (during repair loops) candidate `.py` source files are sent to **BAND** and **Groq**.
- **Redaction limitation:** Outbound text passes through best-effort pattern-based redaction and blocks known secrets and PEM private key headers in guarded paths, but pattern matching is **incomplete** and cannot detect unknown secret formats or confidential prose. Do not submit confidential or regulated data unless BAND and Groq retention policies are acceptable for it.
- **Budget accounting:** `RunBudgetTracker` atomically reserves request counts, projected input/output tokens, TPM sliding-window capacity, and list-price estimated cost when pricing rates are supplied, and retains conservative reservations when provider usage is missing/unknown. Application-side cost limits are **estimates** and do not replace provider-side billing caps.

---

## Current Status & Known Limitations

- **Live factory status:** Not production-ready. Recorded historical checks live under ignored `.forgezero/reports/` and can be viewed with `python main.py`. Historical reports show the most recent live rehearsal (`reh-8d771daa`) ended in `FAILED` before handover, and the latest Groq probe recorded `BLOCKED`.
- **Docker sandbox & candidate builds:** Live Docker runtime isolation could not be verified inside restricted agent execution sandboxes without daemon access. Untrusted candidate `Dockerfile` / `Containerfile` builds in `ServiceContainerVerifier` are **blocked (`SECURITY_BLOCKED`)** because no verified isolated build worker is configured (`--network=none` alone does not isolate base-image pulls or all BuildKit paths).
- **Dependency-review gate:** `ExtendedTeam` evaluates dependency manifests across 15 ecosystems, vendored/binary artifacts, and Python AST non-stdlib imports, returning `VERIFIED`, `FAILED`, or `UNKNOWN` and blocking release on `UNKNOWN`/`FAILED`. This finite inventory cannot discover dynamic imports, subprocess installs, or arbitrary custom formats, and does not perform live CVE lookups.
- **Credential storage:** Newly saved and explicitly migrated agent keys on Windows use current-user Windows DPAPI (`windows_dpapi_v1`) without silent plaintext fallback. Existing legacy plaintext records under `.forgezero/band/secrets/` are preserved for compatibility and are **not** auto-migrated. On POSIX, files use mode `0o600` plaintext without an OS keyring backend. Windows NTFS ACLs have not been independently verified.
- **Competition status:** Authoritative rules live in the [event page](https://starfieldlabs.ai/ai-hackathons/dark-factory-hackathon) and [participant guide](https://github.com/band-ai/starfield-buildathon-2026/blob/main/docs/participant-guide.md), which require at least three BAND Desktop seats, a qualifying genuine `room.json` export (SDK transcripts are explicitly rejected), an agent-built `stage-1` service, a public repository, a PDF, and a demo video. Official challenge execution remains gated and unverified.

---

## Prerequisites

- **Python 3.13** (`>=3.13,<3.14`)
- **[uv](https://docs.astral.sh/uv/)** package manager (project locked with `uv.lock`)
- **Git** CLI
- **Docker Engine / Docker Desktop** (Linux container mode) for live sandbox verification only
- **BAND** account/agent credentials and a **Groq** API key for live runs only
- **Windows note:** On Windows, run PowerShell commands below; follow the event participant guide's WSL2 instructions when running the official challenge harness.

---

## Installation & Configuration

1. Install dependencies from the lockfile:

   ```powershell
   uv sync --locked --group dev
   ```

2. Copy `.env.example` to `.env` and fill in your credentials locally (never commit `.env` or paste real keys into chat/logs):

   ```powershell
   Copy-Item .env.example .env
   ```

   Key variables in `.env.example` (placeholders only):

   ```dotenv
   GROQ_API_KEY=your_groq_api_key_here
   BAND_USER_API_KEY=your_band_user_api_key_here
   GROQ_MODEL=openai/gpt-oss-20b
   GROQ_REQUEST_TIMEOUT_SECONDS=30.0
   GROQ_MAX_CONCURRENCY=1
   GROQ_MAX_RETRIES=2
   GROQ_MAX_REQUESTS_PER_RUN=6
   GROQ_MAX_TOKENS_PER_RUN=8000
   GROQ_MAX_OUTPUT_TOKENS=1024
   GROQ_MAX_RUN_SECONDS=120.0
   GROQ_MAX_COST_USD=0.50
   FORGEZERO_LOG_LEVEL=INFO
   ```

   Process environment variables take precedence over `.env` by default unless `--prefer-dotenv` is passed to supporting CLIs.

---

## Safe Verification & CLI Commands

All commands below have been checked against the repository's CLI entrypoints and run read-only or offline without calling BAND or Groq:

```powershell
# Status dashboard (reads historical reports under .forgezero/reports/; no network)
uv run --offline python main.py

# Environment, lockfile, .gitignore, credential-scheme, and optional Docker checks
uv run --offline python main.py doctor
uv run --offline python main.py doctor --check-docker

# Read-only rehearsal preflight (does not contact BAND, Groq, or Docker)
uv run --offline python main.py rehearse --dry-run
uv run --offline python main.py rehearse --dry-run --extended-team --prefer-dotenv

# Official challenge runner gate check (does not start a run)
uv run --offline python main.py official --dry-run

# Submission audit and bundle verification
uv run --offline python main.py submission --audit-only
uv run --offline python main.py submission --verify-bundle

# Clean-environment release packager (requires an existing workspace Git repo and commit SHA)
uv run --offline python main.py package --source-repo <repo_path> --commit-sha <sha> --run-id <slug>

# Tests, linting, formatting, and lockfile checks
uv run --offline pytest --basetemp=.pytest_tmp/local
uv run --offline ruff check .
uv run --offline ruff format --check .
uv lock --check --offline
```

> Note: `python main.py` displays `python main.py package --dry-run` in its help banner, but `scripts/ops/package_release.py` does not implement a `--dry-run` flag; use the explicit arguments shown above.

Live rehearsal (`--confirm-live-rehearsal`) and official challenge runs (`--confirm-official-challenge`) require explicit authorization flags, a verified current CPU-only Docker sandbox image, valid BAND/Groq credentials, and `--confirm-band-key-replaced` after revoking and replacing the previously exposed BAND user key.

---

## Sandbox Requirements & Limitations

- Default execution policy (`SandboxPolicy`) enforces `allow_execution=False`, `cpu_only=True`, `network_mode="none"`, `read_only_root=True`, non-root user `65532:65532`, `--cap-drop=ALL`, `--security-opt=no-new-privileges:true`, CPU/memory/PID caps, tmpfs `/tmp`, output truncation, and timeout cleanup.
- `ServiceContainerVerifier` refuses to run untrusted candidate `Dockerfile`/`Containerfile` builds (`SECURITY_BLOCKED`), validates `base_image` references, scans build contexts for forbidden/credential files and links, scrubs host environment variables passed to Docker CLI, and enforces runtime isolation flags parity.
- `docker/sandbox/Dockerfile` pins the Python 3.13 base image by SHA-256 digest and pins `pytest==9.2.0` and `ruff==0.17.7`, but `pip install` does not currently enforce `--require-hashes`.
- Application-level path checks (`src/forgezero/paths.py`) do not substitute for OS-level isolation and remain subject to TOCTOU races under concurrent host mutations.

---

## Security & Credential Handling

- **Action required — exposed BAND user key:** A BAND user API key previously shared in chat must be treated as compromised. Revoke it in BAND, generate a replacement, and update your local `.env` before running any live command.
- **Credential storage:** On Windows, new agent records saved via `CredentialStore` are encrypted with current-user DPAPI (`windows_dpapi_v1`). Legacy plaintext JSON files remain readable; migrate explicitly only after reviewing backups via `CredentialStore.migrate_agent_credential(agent_name, confirm_migrate=True)`. DPAPI does not defend against malicious processes running under the same Windows account.
- **Git hygiene:** `.env`, `.env.*` (except `.env.example`), `*.env`, `.forgezero/`, key/certificate files, credential JSON filenames, caches, logs, temporary dirs, local databases, and model binary artifacts are listed in `.gitignore`. `.gitignore` does not untrack already-tracked files or remove committed history.
- **Artifact reviews:** Always review room exports, reports, and staging bundles manually before publication; pattern-based secret scans cannot prove zero secrets exist.

---

## Project Structure

```text
ForgeZero/
├── main.py                     # Dashboard and CLI dispatcher
├── pyproject.toml              # Python 3.13 project config, Ruff & Pytest settings
├── uv.lock                     # Locked dependency graph (55 packages)
├── .env.example                # Placeholder configuration template (trackable)
├── docker/sandbox/Dockerfile   # Digest-pinned CPU-only sandbox image definition
├── src/forgezero/
│   ├── agents/                 # Roles, mandates, permissions, handoffs, runtime, team
│   ├── band/                   # Config, DPAPI/0600 credential store, events, transport
│   ├── inference/              # Groq config, budgets/reservations, gateway, redaction
│   ├── planning/               # Task models, planner, store, tracker
│   ├── rehearsal/              # Orchestrator, extended 6-role team, dependency gate, artifacts
│   ├── release/                # Deterministic release packager & manifest verifier
│   ├── reliability/            # Limits profile & orphan container cleanup helpers
│   ├── repair/                 # Bounded repair loop, models, store
│   ├── stages/                 # Sequential multi-stage runner & harness validation
│   ├── submission/             # Fair-play mandate, room export, PII/secret validators
│   ├── tools/                  # Workspace-confined file, execution, and streaming Git tools
│   ├── verification/           # Test generator, exact-commit verifier, service verifier
│   ├── env.py                  # Workspace-safe dotenv loader
│   ├── paths.py                # Path boundary, symlink, and junction checks
│   ├── sandbox.py              # Fail-closed Docker controller
│   ├── sandbox_evidence.py     # Current daemon/image probe verifier
│   └── sandbox_policy.py       # Mandatory sandbox policy invariants
├── scripts/                    # Operational, rehearsal, verification, and submission CLIs
├── tests/                      # Pytest unit and mocked integration test suite
├── docs/                       # Phase reports and production-readiness roadmap
└── security-audit/             # Security audit report, findings register, and checklists
```

---

## Documentation

- [Security Audit Report](security-audit/SECURITY_AUDIT_REPORT.md)
- [Production-Readiness Roadmap](docs/PRODUCTION_READINESS.md)
- [Phase 1 Report (Sandbox)](docs/PHASE_1.md) & [Phase 2 Report (Groq Inference)](docs/PHASE_2.md)
- [Phase 9 Report (Rehearsal)](docs/PHASE_9.md) & [Phase 11 Report (Submission Prep)](docs/PHASE_11.md)
- [Dark Factory Hackathon Event Page](https://starfieldlabs.ai/ai-hackathons/dark-factory-hackathon)
- [Official Participant Guide](https://github.com/band-ai/starfield-buildathon-2026/blob/main/docs/participant-guide.md)
