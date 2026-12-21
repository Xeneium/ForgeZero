# ForgeZero — Phase 9: End-to-End Autonomous Three-Agent Rehearsal

**Project:** ForgeZero — Autonomous Self-Healing Software Factory  
**Date:** 2026-12-21  
**Status:** **PARTIALLY COMPLETE** (all Phase 9 production rehearsal code, models, atomic redacted artifact bundler, SHA-256 manifest, CLI entrypoint, proactive 7,200 TPM sliding window pacing, explicit `max_tasks` prompt bound, Windows NTFS `ignore_exe002` guard, and unit tests are **`IMPLEMENTED`** and **`UNIT TESTED`**; live rehearsal attempts **`reh-live-01`** and **`reh-live-02`** connected all 3 production agents in dedicated fresh rooms and stopped cleanly fail-closed at **`EXECUTION_UNAVAILABLE`** when the Docker Desktop engine pipe `//./pipe/docker_engine` / `//./pipe/dockerDesktopLinuxEngine` was unavailable).

---

## 1. Objective & Phase Status

Phase 9 orchestrates an unsteered end-to-end rehearsal of a generic, non-hackathon software specification flowing through real `BandAgentTransport` WebSockets (`ATLAS`, `FORGE`, `SENTINEL`), Groq-hosted `openai/gpt-oss-20b`, Phase 5 coding/Git tools, Phase 6 planning/tracking, Phase 7 independent exact-commit verification, and Phase 8 bounded self-healing.

- **Rehearsal Models & Invariants ([src/forgezero/rehearsal/models.py](../src/forgezero/rehearsal/models.py)):** `IMPLEMENTED` / `UNIT TESTED`
- **Redacted Artifact Bundler & SHA-256 Manifest ([src/forgezero/rehearsal/artifacts.py](../src/forgezero/rehearsal/artifacts.py)):** `IMPLEMENTED` / `UNIT TESTED`
- **Production Rehearsal Orchestrator ([src/forgezero/rehearsal/orchestrator.py](../src/forgezero/rehearsal/orchestrator.py)):** `IMPLEMENTED` / `UNIT TESTED` (refuses mock transports unless `allow_test_transport=True`; passes `max_tasks=self.config.max_tasks` to `AtlasPlanner`, optional `tpm_limit` to `room_budget`, and `ignore_exe002=(os.name == "nt")` to `SentinelVerifier`).
- **CLI Entrypoint ([scripts/rehearsal/run_rehearsal.py](../scripts/rehearsal/run_rehearsal.py)):** `IMPLEMENTED` / `UNIT TESTED` (wires `tpm_limit=7200` for Groq Free Plan pacing).
- **Live Rehearsal Attempts (`reh-live-01`, `reh-live-02`):** `EXECUTION_UNAVAILABLE` (both verified & connected all 3 BAND agents cleanly, then stopped fail-closed before spending Groq tokens because Docker Desktop's engine pipe stopped).

---

## 2. Routing Diagram (Matches Code Verbatim)

```text
Operator (BAND_USER_API_KEY) ──@forgezero_atlas spec──> BAND Room (fresh per run)
                                                             │
                                                             ▼
ATLAS (AtlasPlanner, max_tasks=3, TaskStore + TaskTracker)
    ──TASK_ASSIGNMENT (coordination_only=True)──> FORGE (WorkspaceTools + GitTools, include_exec_tools=False)
                                                       │ (writes code + commits exact SHA)
    SENTINEL <──IMPLEMENTATION_SUBMISSION (commit:<sha>, coordination_only=False)──┘
    │  (SentinelTestGenerator -> locked SHA-256 suite -> SentinelVerifier in --network=none Docker)
    ├── REJECTED -> DEFECT_REPORT -> FORGE (ForgeRepairer, bounded max_repair_attempts) -> REPAIR_SUBMISSION
    └── APPROVED (+ regressions) -> VERIFICATION_APPROVED (commit:<sha>, tests:<sha>, pytest:passed) -> ATLAS
                                                                                                         │
                                                                 Clean-room post-run audit ◄─────────────┘
                                                                 HANDOVER_READY + 4-file SHA-256 bundle
```

- `FORGE` runs with `include_exec_tools=False` on the Free Plan (`8,000 TPM`) tier to keep tool schemas compact.
- `phase9_room_transcript.json` is stamped `"source": "band-sdk-transcript"` and `"band_desktop_export": false` (never substituted for a BAND Desktop `room.json` export).

---

## 3. Live Rehearsal Attempts Recorded on Disk

| Run ID | Fresh Room | Agents Connected | Final State | Groq Requests / Tokens | Elapsed | Clean Shutdown |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `reh-live-01` | `ForgeZero Rehearsal` (`d604b721-4065-437b-88bb-3945b10a9f16`) | 3/3 | `EXECUTION_UNAVAILABLE` | `0` / `null` (`usage_complete: false`) | `6.614s` | `true` |
| `reh-live-02` | `ForgeZero Rehearsal Live 02` (`d715b7c0-b513-4e8c-9467-a74a51b7bda5`) | 3/3 | `EXECUTION_UNAVAILABLE` | `0` / `null` (`usage_complete: false`) | `7.791s` | `true` |

Root cause diagnosed for `reh-live-02`: Docker Desktop engine pipe `//./pipe/dockerDesktopLinuxEngine` stopped between the earlier successful `verify_sandbox.py` / `ServiceContainerVerifier` runs and `reh-live-02` launch (and `default` pipe `//./pipe/docker_engine` was also absent).

---

## 4. Verification Snapshot (Latest Full Run)

- See [PHASE_11.md](PHASE_11.md) for the consolidated **Phases 0–11** table and latest full-suite counts (`uv lock --check`, `ruff check`, `ruff format --check`, `pytest`).
- Artifacts under `.forgezero/reports/phase9_reh-live-01/` and `.forgezero/reports/phase9_reh-live-02/` remain intact and secret-free.
