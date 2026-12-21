# ForgeZero — Phase 10: Reliability, Clean-Environment Delivery & Exposure Readiness

**Project:** ForgeZero — Autonomous Self-Healing Software Factory  
**Date:** 2026-12-21  
**Status:** **PARTIALLY COMPLETE** (all Phase 10 additive modules, structured redacted JSONL logging, unified `FactoryLimitsProfile` + `forgezero-sbx-*`/`forgezero-svc-*` prefix-safe cleanup, read-only `doctor.py`, deterministic clean-room `ReleasePackager`, `ServiceContainerVerifier`, sequential `MultiStageRunner`, Groq TPM pacer & opt-in `PricingConfig`, and workflow-freeze tests are **`IMPLEMENTED`** and **`UNIT TESTED`**; `doctor.py --check-docker` and live `ServiceContainerVerifier` loopback + latency probe **`PASSED`** while Docker Desktop was up; **Rehearsal #2** and **clean-room Docker release verification** remain **`MANUAL VERIFICATION REQUIRED`** until Docker Desktop stays running).

---

## 1. Skills Discovered, Read, and Applied

| Skill | Status | How It Influenced Phase 10 |
| :--- | :--- | :--- |
| `python` / `python-packaging` | Read & Applied | Kept all additive packages Python 3.13 typed with zero new PyPI dependencies (`uv.lock` preserved at 55 packages). |
| `architecture` | Read & Applied | Kept `observability/`, `reliability/`, `release/`, `stages/`, and `service_verifier.py` strictly additive and backward-compatible. |
| `systematic-debugging` | Read & Applied | Diagnosed Windows NTFS `EXE002` bind-mount synthesis empirically and isolated Docker Desktop pipe disappearance between live runs. |
| `stride-analysis-patterns` / `threat-mitigation-mapping` | Read & Applied | Enforced `--network=none` loopback-only probes, secret scans prior to `docker build`/packaging, prefix-scoped container cleanup, and SHA-256 manifests. |
| `test-driven-development` | Read & Applied | Added unit tests for TPM pacing, `PricingConfig`, `ServiceContainerVerifier`, `MultiStageRunner`, `AtlasPlanner` `max_tasks`, and `SelfHealingLoop` branches. |
| `api-integration` | Read & Applied | Added sliding 60-second TPM window pacing (`7200 TPM` free tier) and `ms`/`s` retry-after handling without silent model/provider fallback. |

**Excluded by context-budget limits (not read):** `error-handling-patterns`, `secrets-management`, `verification-before-completion`, `python-testing-patterns`, `container-security-hardening`, `git-advanced-workflows`.

---

## 2. Workflow-Preservation Guarantee

| Invariant | Status |
| :--- | :--- |
| `SandboxPolicy().allow_execution` default `False` | `PASS` |
| Inference locked to `groq` / `openai/gpt-oss-20b` / `https://api.groq.com` | `PASS` |
| `HandoffEnvelope` defaults to `coordination_only=True` | `PASS` |
| `SENTINEL`-only `TaskTracker.record_verification` | `PASS` |
| Role tool sets & Phase 0–9 CLI signatures unchanged | `PASS` |

---

## 3. Additive Components Implemented

- **Structured Redacted Logging ([src/forgezero/observability/logging.py](../src/forgezero/observability/logging.py)):** `StructuredEventLogger` writes bounded, rotated, redacted JSONL files under `.forgezero/logs/<run_id>.jsonl`.
- **Limits & Cleanup ([src/forgezero/reliability/limits.py](../src/forgezero/reliability/limits.py)):** Frozen `FactoryLimitsProfile`, cross-validators, and dry-run-default prefix-safe cleanup covering both `forgezero-sbx-*` and `forgezero-svc-*` prefixes.
- **Read-Only Doctor ([scripts/ops/doctor.py](../scripts/ops/doctor.py)):** Verified Python 3.13.18, `.venv`, `uv lock --check`, Git, `.gitignore` (`PASS` after adding `*.secret.json` & `*.sqlite*`), `allow_execution=False`, `.env` BOM warning (`WARN`, zero values printed), `env_shadow_warning` (`PASS`), Dockerfile SHA-256 pins (`PASS`), BAND credentials (`PASS`), Docker daemon (`PASS` `linux 29.10.2`), image `forgezero-sandbox:phase1` (`PASS`), and `orphan_containers: PASS (count=0)`.
- **Deterministic Release Packager ([src/forgezero/release/packager.py](../src/forgezero/release/packager.py), [scripts/ops/package_release.py](../scripts/ops/package_release.py)):** Exact-commit `git archive` export with `0o644`/`0o755` mode normalization, blocklist/size/secret scan, deterministic `tar.gz`, optional double-build reproducibility check, and clean-room Docker verification (default `ignore_exe002=False`).
- **TPM Pacing & Opt-In Cost Estimation ([src/forgezero/inference/budget.py](../src/forgezero/inference/budget.py)):** Optional sliding 60s `tpm_limit` pacer, `build_tpm_tier_profile("free" | "developer")`, and opt-in `PricingConfig` (`GROQ_GPT_OSS_20B_ESTIMATE_PRICING`: `$0.075/1M` input, `$0.30/1M` output, `$0.0375/1M` cached — always labeled as list-rate estimate with `actual_billed_usd=None`).
- **Offline HTTP Service & UI Verifier ([src/forgezero/verification/service_verifier.py](../src/forgezero/verification/service_verifier.py)):** Fail-closed `allow_execution=False`, secret scan pre-build, `--network=none` CPU-only container, strict `127.0.0.1`/`localhost` probe check, `p95 <= 1000ms` latency tracking, offline HTML sanity check, and deterministic cleanup.
- **Live `ServiceContainerVerifier` Smoke Result (2026-12-21):** **`PASSED`**, `approved: true`, `status_code: 200`, `min_ms: 0.452`, `max_ms: 17.746`, `p95_ms: 17.746` (`latency_ok: true`), `html_ok: true`, `cleanup_ok: true`, **`0` leftover `forgezero-*` containers**.
- **Sequential Multi-Stage Pipeline ([src/forgezero/stages/](../src/forgezero/stages/)):** `discover_stage_specs`, `validate_harness_command`, and `MultiStageRunner` evolving one repo across contiguous `stage-1`..`stage-N`, carrying earlier suites as regressions, exporting clean `stage-N/` snapshots without `.git/`, and stopping honestly on failure.

---

## 4. Rehearsal #1 vs Rehearsal #2 Comparison

| Dimension | Rehearsal #1 (Phase 9) | Rehearsal #2 (Phase 10) |
| :--- | :--- | :--- |
| Task | Pure-Python expense ledger (`ledger.py`) | Pure-Python interval scheduler (`.forgezero/tmp/phase10_spec.txt`, `schedule.py`) |
| Latest Status | `EXECUTION_UNAVAILABLE` (`reh-live-01` & `reh-live-02`; Docker pipe stopped) | `MANUAL VERIFICATION REQUIRED` (pending Docker Desktop staying up) |
| Clean-Room Release | N/A | `MANUAL VERIFICATION REQUIRED` (pending verified `commit_sha`) |
