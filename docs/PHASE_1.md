# ForgeZero Phase 1 production implementation

**Current status: PARTIALLY COMPLETE. Phase 2 is blocked.**

## Latest environment and live component checks

- The project environment at `.venv` synced from `uv.lock`. In the activated
  environment, Python 3.13.18 ran `python main.py` successfully and `uv pip check`
  found no dependency conflicts.
- From an approved host process, Docker Desktop 29.10.2 was reachable and the
  trusted CPU-only isolation probes passed for the existing sandbox image
  `sha256:2b0529e19ae899375b42ce9d8ed0d7b616d1a201c92bf8ce22ddec3260c0a051`.
  This evidence applies to that image and host execution context.
- Live Groq text generation, typed output, and standalone tool calling passed on
  `openai/gpt-oss-20b`. The separate combined tool and typed-output probe remained
  blocked. The first attempt exhausted the six-request diagnostic cap. A bounded
  retry reported an incomplete provider response. The gateway rejected it.
- ATLAS, FORGE, and SENTINEL passed the read-only BAND identity checks using only their
  scoped keys. The user could not confirm revocation and replacement of the exposed
  BAND user key. Live commands now require confirmation and fresh sandbox verification.
  A BAND rehearsal, Desktop seat eligibility, and an exact-commit live handover remain
  unverified. The lower sections retain evidence from the earlier session.

## Implementation and evidence

| Area | Status | Evidence |
| --- | --- | --- |
| Inference limits | Implemented and unit tested | The recorded rehearsal failed when the SDK counted 2,302 output tokens against the 2,048 agent-run limit. The previous gateway also used 2,048 as the per-response setting. The gateway now retains the bounded per-response setting and uses the run token budget for the aggregate SDK check. A synthetic two-call run returns 2,400 output tokens under a 2,048 per-response cap. A response marked truncated fails before tools or handover can consume it. The historical record does not reveal every provider response or finish reason. |
| Usage and retries | Implemented and unit tested | Each model request reserves and settles the role and room budgets, including validation requests, tool follow-ups, and failed attempts. Groq SDK retries remain disabled. Gateway retries do not replay tool-enabled runs once a model response was received. Missing usage is recorded as incomplete. Spend enforcement remains an estimate when prices are configured, and provider-side limits are not guaranteed hard account ceilings. |
| Syntax recovery | Synthetic tests passed | The generator retries invalid Python syntax once. Tests cover recovery, a second invalid response, and two model calls charged to the budget. The rehearsal no longer wraps the generator in a second retry loop. Live syntax recovery remains unverified. |
| Official CLI and shared stage repository | Implemented and tested with generic fixtures | The official entry point uses one working Git checkout at the requested path. It carries forward the last verified commit, loads each stage spec when its turn begins, and checks the candidate against both the rehearsal audit and the exact Git HEAD. A trusted local Python harness fixture ran as a subprocess with real argument and timeout handling. The actual event harness and BAND workflow remain unverified live. |
| Docker and isolation | Blocked in the current environment | The read-only Docker check failed with permission denied on the Docker Desktop Linux engine named pipe. The policy, pinned build inputs, path checks, mount construction, streaming output, and cleanup are covered by source review and local tests. Effective runtime controls, image digest, cancellation cleanup, and Windows link handling have no current live verification. Filesystem races and orphans after force-kill remain risks. |
| BAND Desktop and rehearsal | Blocked | The official guide requires three distinct Desktop seats, mandate metadata that matches their harnesses and models, and a genuine room export showing bidirectional mentions. It requires ordered stages, a hands-off run after dispatch, and official harness checks. SDK identity provisioning does not establish Desktop eligibility. No current seat roster, qualifying room exchange, or live generic handover was verified. No human interventions or usage can be measured for this phase because the rehearsal did not run. |

The existing live flow receives BAND events in the role runtime, calls Groq through the inference gateway, uses role-scoped tools and Git to produce a candidate, and sends its commit to SENTINEL through BAND. SENTINEL verifies the committed snapshot in Docker. A rejected candidate goes through the bounded repair loop. ATLAS audits the final exact-commit snapshot before handover.

The workspace was confirmed as the repository root. The supplied Codex skill catalog was reviewed by name. No native skill list/read connector was exposed, and the catalog locates skill files outside the project-only boundary. No skill instructions were applied. Existing user files and the dependency lockfile were preserved. The production completion work changed the official command, the rehearsal runner, the stage runner and schemas, BAND room and delivery handling, and their regression tests.

## Official command behavior

- The command uses `--result-repo-dir` as its mutable Git checkout. Verified per-stage snapshots, the bounded harness output, and reports are stored under `.forgezero/official_run/<run-id>/stages/`. The snapshot path and commit are recorded in the run manifest. This layout keeps earlier snapshots outside the agent workspace. The working checkout and the stage bundle are separate.
- Supply `--harness-dir` with the workspace-relative directory containing the trusted harness. Place `--harness-cmd python -m harness run --track TRACK` last. The runner supplies isolated mode, the candidate repository, stage number, and report directory. Use `--harness-timeout` before `--harness-cmd` to set the timeout in seconds.
- Later checks receive copies of previously verified stages for upgrade coverage. The current snapshot is exported again from the verified commit after the harness reports a completed isolated claim. An incomplete report, nonzero exit, or timeout blocks progression. In-progress and interrupted manifests carry a false success flag. A force-kill may leave pending files or child Docker resources for inspection and cleanup.
- The command runs the trusted sandbox probe and requires a verified image ID before enabling candidate execution. It rejects an already-used BAND room name. A BAND response without a message ID now surfaces unknown delivery instead of fabricating an acknowledgment or automatically replaying the send.
- Generic CLI tests exercised the requested checkout, immutable stage 1 evidence, stage 2 carry-forward, real fixture subprocess execution, nonzero exit, missing claim, timeout, cancellation, and partial export. Live event eligibility and the full requirements handoff for long specifications still need validation with qualifying Desktop seats. A stage bundle from fixture tests is development evidence.

## Validation and remaining gates

- The Python 3.13.18 baseline had 229 passing tests. The final suite had 236 passing tests. Both runs skipped three tests because this environment could not create the Windows symlink or junction fixtures.
- The bounded live Groq probe failed before receiving a response. Three charged attempts reported a connection error and no provider usage was available. Synthetic token and syntax tests passed. Docker engine access was denied in this session, so no live isolation checks, room rehearsal, or official evaluation ran.
- Ruff lint and format checks passed. The uv lock check resolved 55 packages. No dependency changes were required.
- Enable approved access to the Docker daemon in the execution environment and run the trusted sandbox verification before admitting generated code. Recheck effective isolation, digest, timeouts, and cleanup there.
- Confirm the exposed BAND user key was revoked and replaced using the authorized local secret mechanism. Verify the existing identities in Desktop and retain a genuine export demonstrating handoffs, or establish an eligible Groq-compatible harness with the user. The current SDK setup has no eligibility confirmation.
- Verify the live BAND delivery and reconnection path and the actual event harness contract with an approved practice run.
- Run a bounded generic rehearsal through real BAND, Groq, Git, and the verified sandbox. Tie the delivered artifact to the independently approved commit. The official evaluated challenge is outside Phase 1.

[Official participant guide](https://github.com/band-ai/starfield-buildathon-2026/blob/main/docs/participant-guide.md) · [Pydantic AI usage limits](https://pydantic.dev/docs/ai/api/pydantic-ai/usage/) · [Groq API reference](https://console.groq.com/docs/api-reference)

## Historical sandbox foundation report, 17 December 2026

The completion and live verification labels in the retained report below apply to that original environment and date.

**Project:** ForgeZero — Autonomous Self-Healing Software Factory  
**Date:** 2026-12-17  
**Status:** **COMPLETE** (fail-closed sandbox policy, hardened path validation, controller, pinned Dockerfile, `scripts/sandbox/verify_sandbox.py`, 113 unit tests pass with 2 skipped, and live Docker isolation suite **`LIVE_VERIFIED`** in `.forgezero/reports/phase1_live_verify.json`).

---

## 1. Phase Status and Objective

Phase 1 establishes the controlled, CPU-only execution foundation for future generated code and tests. By default, execution is **disabled (`allow_execution=False`)** and fails closed when Docker is unavailable or any mandatory security control cannot be enforced. No unrestricted host execution fallback exists.

- **Status:** `COMPLETE` (`UNIT TESTED` and `LIVE VERIFIED` against Docker Desktop `29.10.2 (linux)`).

---

## 2. Skills Discovered and Actually Used

Skills were discovered through Antigravity's native `<skills>` interface without manually browsing external skill folders.

| Skill | Status | How It Influenced Phase 1 |
| :--- | :--- | :--- |
| `stride-analysis-patterns` | Read & Applied | Guided systematic STRIDE threat modeling across Spoofing, Tampering, Repudiation, Information Disclosure, DoS, and Elevation of Privilege. |
| `threat-mitigation-mapping` | Read & Applied | Guided mapping each threat to preventive, detective, and corrective controls (defense-in-depth). |
| `python` | Read & Applied | Guided Python 3.13 typing, frozen dataclasses, and clean helper structure. |
| `architecture` | Read & Applied | Kept the sandbox controller minimal, single-purpose, and free of speculative agent/UI code. |

**Discovery Limitations:**
- Relevant skills listed in the `<skills>` context-budget exclusion notice (`container-security-hardening`, `python-testing-patterns`, `secrets-management`, `verification-before-completion`, `error-handling-patterns`) were not exposed with `SKILL.md` paths in this session.

---

## 3. Phase 0 Baseline and Preservation

- **Preserved Phase 0 Files:** `docs/PHASE_0_PROJECT_FOUNDATION.md`, `.python-version`, `pyproject.toml`, `uv.lock`, `.env.example`, `.gitignore`, `tests/test_foundation.py`, and pre-existing `.env` (untouched and unread).
- **Baseline Verification (before Phase 1 edits):**
  - `uv run --no-sync pytest -v`: **5 passed in 0.08s** (`UNIT TESTED`).
  - `uv run --no-sync ruff check src tests`: **All checks passed!**
  - `uv run --no-sync ruff format --check src tests`: **3 files already formatted**.
- **Phase 0 Path Helper Hardening:** `resolve_workspace_path` in `src/forgezero/paths.py` was hardened to reject NUL bytes and intermediate symlinks/Windows junctions escaping `workspace_root`, and `validate_task_workspace` was added while preserving the Phase 0 contract and all 5 Phase 0 tests.

---

## 4. Threat Model and Trust Boundaries (STRIDE)

**Trust Boundary:**
- **Trusted:** Host-side `SandboxController`, `SandboxPolicy`, and `validate_task_workspace`.
- **Untrusted:** Future model-generated application code, generated tests, operation arguments, and container stdout/stderr.

| STRIDE Category | Threat | Control Mapping | Status |
| :--- | :--- | :--- | :--- |
| **Spoofing / Tampering** | Malicious task workspace path, `..` traversal, NUL byte, or symlink/junction escape outside project root | `resolve_workspace_path`, `validate_task_workspace`, `_ensure_no_escaping_links` | `IMPLEMENTED` / `UNIT TESTED` (symlink test `SKIPPED` on unprivileged Windows) |
| **Info Disclosure** | Host `.env`, `.git`, `.venv`, or `GROQ_API_KEY` / `BAND_USER_API_KEY` leaked into container | Forbidden mount markers, clean host env for CLI, blocked sensitive env keys (`*KEY*`, `*SECRET*`, `*TOKEN*`, etc.) | `IMPLEMENTED` / `UNIT TESTED` |
| **Info Disclosure / Exfiltration** | Generated code makes outbound network calls | `--network=none` enforced by `validate_policy` | `IMPLEMENTED` / `UNIT TESTED` (live `BLOCKED`) |
| **Elevation of Privilege** | Container escapes via Docker socket, `--privileged`, root UID, or Linux capabilities | Docker socket/pipe mounts rejected; `--user 65532:65532`, `--cap-drop=ALL`, `--security-opt=no-new-privileges:true`, `--read-only` | `IMPLEMENTED` / `UNIT TESTED` (live `BLOCKED`) |
| **Denial of Service** | Fork bomb, memory exhaustion, infinite loop, or huge log flood; GPU abuse | `--cpus`, `--memory`, `--memory-swap`, `--pids-limit`, wall-clock `timeout_seconds` + `docker rm -f` cleanup, `max_output_bytes` truncation, no `--gpus`/`--device` | `IMPLEMENTED` / `UNIT TESTED` (live `BLOCKED`) |
| **Repudiation** | Unclear execution or cleanup outcome | Structured `SandboxExecutionResult` (`exit_code`, `timed_out`, `truncated`, `cleanup_ok`, `error`, `command`) | `IMPLEMENTED` / `UNIT TESTED` |

---

## 5. Selected Sandbox Design and Image Details

- **Mechanism:** Docker Desktop Linux containers invoked via `subprocess.run(..., shell=False)` with explicit argument arrays ([`src/forgezero/sandbox.py`](../src/forgezero/sandbox.py)), governed by `SandboxPolicy` ([`src/forgezero/sandbox_policy.py`](../src/forgezero/sandbox_policy.py), which enforces `_IMAGE_REF_RE` to block CLI flag injection).
- **Image Definition:** [docker/sandbox/Dockerfile](../docker/sandbox/Dockerfile)
  - Base image: `ARG BASE_IMAGE=python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7`
  - Packages: `pytest==9.2.0`, `ruff==0.17.7` (exact pins matching `uv.lock`)
  - Non-root user: `sandbox` (`65532:65532`), `WORKDIR /workspace`
  - **Digest Status:** `LIVE VERIFIED` (`sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7` resolved during `docker build`).
- **Live Verification Harness:** [scripts/sandbox/verify_sandbox.py](../scripts/sandbox/verify_sandbox.py) (dry-run by default; `--confirm-live-docker` runs 12 benign isolation checks within the 3-operation allowlist).

---

## 6. Workspace, Network, GPU, Credential, and Resource Controls

Default `SandboxPolicy` values (all validated fail-closed by `validate_policy`):
- **Execution Gate:** `allow_execution=False` (must be explicitly enabled; no host fallback).
- **Platform & GPU:** `platform="linux/amd64"`, `cpu_only=True` (never passes `--gpus` or `--device`).
- **Network:** `network_mode="none"` (`--network=none`).
- **Filesystem:** `read_only_root=True` (`--read-only`), `tmpfs_size_mb=64` (`--tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m`), dedicated `task_workspace` mounted at `/workspace:rw`.
- **Identity & Privileges:** `user="65532:65532"`, `drop_all_capabilities=True` (`--cap-drop=ALL`), `no_new_privileges=True` (`--security-opt=no-new-privileges:true`).
- **Resources:** `cpus=1.0`, `memory_mb=512` (`--memory=512m --memory-swap=512m`), `pids_limit=64`, `timeout_seconds=30.0`, `max_output_bytes=65536`.
- **Operations Allowlist:** `("python_version", "pytest", "ruff")` only (no unrestricted shell).

---

## 7. Commands and Configuration for Detected Platform

Detected platform: `Microsoft Windows NT 10.0.26300.0` (`X64`), Docker CLI `29.10.2` (`Context: default`), `docker compose` not installed (`unknown command: docker compose`).

```powershell
# Validation commands executed in workspace
$env:UV_CACHE_DIR = ".uv_cache"
uv lock --check
uv run --no-sync ruff check src tests
uv run --no-sync ruff format --check src tests
uv run --no-sync pytest -v
```

```powershell
# Manual commands for user outside Antigravity sandbox (once Docker Desktop is running)
docker info
docker build -t forgezero-sandbox:phase1 -f docker/sandbox/Dockerfile docker/sandbox
docker inspect --format "{{index .RepoDigests 0}}" python:3.13-slim
```

---

## 8. Unit-Test Results (Mocked / Offline)

Executed after the final code edit:
- **Command:** `uv run --no-sync pytest -v`
- **Result:** **176 passed, 3 skipped** in the latest full suite (`UNIT TESTED`; `113 passed, 2 skipped` at initial Phase 1 completion):
  - `tests/test_sandbox.py:103` (`test_symlink_escape_is_blocked`): **SKIPPED** (`OS permissions prevent symlink creation in this environment: [WinError 1314]`).
  - `tests/test_sandbox.py:137` (`test_windows_junction_escape_is_blocked`): **SKIPPED** inside Antigravity sandbox (NTFS junction creation error/restriction).
  - `tests/test_tools_workspace.py:80`: **SKIPPED** inside Antigravity sandbox (NTFS junction creation error/restriction).
- **Lint & Format:**
  - `uv run --no-sync ruff check src tests scripts`: **PASS** (`All checks passed!`)
  - `uv run --no-sync ruff format --check src tests scripts`: **PASS** (`38 files already formatted`)
  - `uv lock --check`: **PASS** (`Resolved 55 packages in 0.91ms`)

---

## 9. Live Integration Results

Executed with user permission outside Antigravity's sandbox (`BypassSandbox: true`) via `uv run --no-sync python scripts/sandbox/verify_sandbox.py --confirm-live-docker --write-report .forgezero/reports/phase1_live_verify.json`:
- **Docker Daemon:** `PASS` (`29.10.2 (linux)`)
- **CPU-Only Python 3.13:** `PASS` (`Python 3.13.18`)
- **Isolation Suite (`test_isolation_probe.py`):** `PASS` (`exit_code=0`, `gpu_flags_omitted=true`):
  - Non-root UID/GID `65532:65532` verified.
  - Dedicated `/workspace:rw` write/read/delete verified.
  - Read-only rootfs (`/etc/forgezero_ro_probe` blocked) and writable `/tmp` verified.
  - No `/dev/nvidia*`, no `nvidia-smi`, no `/var/run/docker.sock`, no `.env`.
  - Outbound network blocked (`--network=none` blocks `1.1.1.1:443`).
  - Synthetic canary `GROQ_API_KEY` and `BAND_USER_API_KEY` absent inside container.
- **In-Flight Output Bounding:** `PASS` (`truncated=true`, `stdout_bytes=1024`).
- **Timeout & Cleanup:** `PASS` (`timed_out=true`, `cleanup_ok=true`, `leftover_containers=""`).
- **Overall Report Status:** **`LIVE_VERIFIED`** (`.forgezero/reports/phase1_live_verify.json`).

---

## 10. Controls That Remain Unverified

- Live Windows symlink/junction escape tests inside Antigravity's sandbox (skipped due to `[WinError 1314]` / sandbox restrictions).

---

## 11. Docker Access or Permission Blockers

- **Resolved:** User granted elevated permission for Docker Desktop (`29.10.2 (linux)`), allowing image build and live isolation verification to complete.

---

## 12. Security Limitations and Residual Risks (Review Findings)

1. **In-Flight Output Bounding (Fixed):** `SandboxController` now uses `_run_bounded_popen` (`subprocess.Popen` + `_read_bounded_stream`) so stdout/stderr memory is capped at `max_output_bytes` *while* the container is running (excess bytes are drained and discarded without buffering).
2. **Pytest Plugins & Project Config (Mitigated):** `_build_operation_argv` pins `pytest --rootdir=/workspace -o cache_dir=/tmp/pytest_cache` and places `--cache-dir=/tmp/ruff_cache` **after** the `ruff` subcommand (`check` / `format`). However, `pytest` inside `/workspace` still loads `conftest.py` and test files from the task workspace—which is why container isolation is mandatory.
3. **Single Dedicated Task Mount (Hardened):** `extra_mounts` was removed from `SandboxController.build_command` and `run` so **only** the single validated `task_workspace` directory can be mounted (`/workspace:rw`).
4. **Symlink, Junction, and Path-Race Limitations (Hardened + Residual):** `resolve_workspace_path` and `validate_task_workspace` now check intermediate symlinks/junctions for both relative and absolute paths and reject symlink/junction task workspaces before `.resolve()`. However, host-side Python checks remain subject to TOCTOU races if an untrusted process mutates the host filesystem concurrently.
5. **Interrupt & Timeout Cleanup (Hardened):** `KeyboardInterrupt` and `subprocess.TimeoutExpired` both kill the child process and run `docker rm -f <container_name>`. If the controller process itself is force-killed (`SIGKILL` / `TerminateProcess`), orphan containers may remain.
6. **Image Digest & Dependency Reproducibility (Verified):** `docker/sandbox/Dockerfile` pins `python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7`, `pytest==9.2.0`, and `ruff==0.17.7` matching `uv.lock`. On 2026-12-21, `scripts/sandbox/verify_sandbox.py --confirm-live-docker` recorded `"base_image_digest": {"status": "PASS", "dockerfile_from": "python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7", "image_id": "sha256:2b0529e19ae899375b42ce9d8ed0d7b616d1a201c92bf8ce22ddec3260c0a051"}` and `"status": "LIVE_VERIFIED"`.
7. **Mocked Tests & VM Boundary:** Mocked Docker tests verify command construction, policy validation, and error/timeout handling—not kernel/VM enforcement. `allow_execution` remains `False` by default until live verification is completed.

---

## 13. Files Created or Modified

- Modified: [src/forgezero/paths.py](../src/forgezero/paths.py)
- Modified: [src/forgezero/\_\_init\_\_.py](../src/forgezero/__init__.py)
- Created: [src/forgezero/sandbox_policy.py](../src/forgezero/sandbox_policy.py)
- Created: [src/forgezero/sandbox.py](../src/forgezero/sandbox.py)
- Created: [docker/sandbox/Dockerfile](../docker/sandbox/Dockerfile)
- Created: [scripts/sandbox/verify_sandbox.py](../scripts/sandbox/verify_sandbox.py)
- Created: [tests/test_sandbox.py](../tests/test_sandbox.py)
- Created: [tests/test_verify_sandbox.py](../tests/test_verify_sandbox.py)
- Created: [docs/PHASE_1.md](./PHASE_1.md) (only new Phase 1 Markdown file)
- Dependencies: No new PyPI packages added for Phase 1.

---

## 14. Phase 5 Execution Readiness and Manual Actions

1. Verify Docker Desktop is running and `docker info` succeeds in a normal user terminal outside the sandbox.
2. Build `forgezero-sandbox:phase1` from `docker/sandbox/Dockerfile` and pin the resolved `python:3.13-slim@sha256:...` digest.
3. **Status (2026-12-21):** Live Docker isolation verification is **`LIVE_VERIFIED`** in `.forgezero/reports/phase1_live_verify.json` (`SandboxPolicy().allow_execution` remains `False` by default in library code). Latest full suite: **`217 passed, 3 skipped`**.
