"""Unit tests for Phase 10 StructuredEventLogger and FactoryLimitsProfile."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError

from forgezero.observability import StructuredEventLogger, summarize_log_file
from forgezero.rehearsal.models import RehearsalConfig
from forgezero.reliability import (
    FactoryLimitsProfile,
    LimitsViolationError,
    cleanup_orphan_forgezero_containers,
    default_rehearsal_limits,
    free_tier_limits,
    prune_old_temp_dirs,
    validate_against_rehearsal_config,
    validate_against_sandbox_policy,
)
from forgezero.sandbox_policy import SandboxPolicy


def test_structured_logger_redacts_secrets_rotates_and_summarizes(tmp_path: Path) -> None:
    canary = "gsk_supersecretkey_99999999999"
    with StructuredEventLogger(
        run_id="log-test-01",
        workspace_root=tmp_path,
        max_bytes_per_file=1024,
        max_rotated_files=2,
        extra_secrets=(canary,),
    ) as logger:
        for i in range(8):
            logger.emit(
                component="gateway",
                event="inference_done",
                level="ERROR" if i == 0 else "INFO",
                agent_role="FORGE",
                duration_ms=100.0 + i,
                detail=(
                    f"canary={canary} Bearer abcdefghijklmnopqrstuv "
                    "https://api.example.com/?api_key=shouldredact123456"
                ),
            )

    raw_text = logger.log_path.read_text(encoding="utf-8")
    assert canary not in raw_text
    assert "abcdefghijklmnopqrstuv" not in raw_text
    assert "shouldredact123456" not in raw_text
    assert (logger.log_dir / "log-test-01.1.jsonl").is_file()

    summary = summarize_log_file(logger.log_path)
    assert summary["exists"] is True
    assert summary["total_events"] >= 1
    assert summary["parse_errors"] == 0

    with pytest.raises(ValueError, match="Invalid run_id"):
        StructuredEventLogger(run_id="../escape", workspace_root=tmp_path)


def test_factory_limits_profile_and_cross_validation() -> None:
    profile = default_rehearsal_limits()
    validate_against_sandbox_policy(profile, SandboxPolicy())

    with pytest.raises(ValidationError):
        FactoryLimitsProfile(cpu_only=False)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        FactoryLimitsProfile(network_mode="bridge")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        FactoryLimitsProfile(max_concurrency=2)  # type: ignore[arg-type]

    with pytest.raises(LimitsViolationError):
        validate_against_sandbox_policy(profile, SandboxPolicy(memory_mb=2048))

    too_big = RehearsalConfig(
        run_id="lim-test-1",
        spec_text="Build a small pure-Python ledger module.",
        max_total_groq_requests=50,
    )
    with pytest.raises(LimitsViolationError):
        validate_against_rehearsal_config(profile, too_big)


def test_cleanup_helpers_stay_prefix_scoped_and_dry_run_safe(tmp_path: Path) -> None:
    removed_calls: list[list[str]] = []

    def fake_runner(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if cmd[:2] == ["docker", "ps"]:
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=b"forgezero-sbx-abc123\nmy-postgres-db\nforgezero-sbx-xyz789\n",
                stderr=b"",
            )
        removed_calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    dry = cleanup_orphan_forgezero_containers(dry_run=True, runner=fake_runner)
    assert dry["matched"] == ["forgezero-sbx-abc123", "forgezero-sbx-xyz789"]
    assert dry["removed"] == []
    assert removed_calls == []

    real = cleanup_orphan_forgezero_containers(dry_run=False, runner=fake_runner)
    assert real["removed"] == ["forgezero-sbx-abc123", "forgezero-sbx-xyz789"]
    assert all("postgres" not in " ".join(c) for c in removed_calls)

    # prune_old_temp_dirs rejects escaping prefix and keeps newest
    parent = tmp_path / "tmp_runs"
    parent.mkdir()
    for name in ("run_1", "run_2", "run_3"):
        (parent / name).mkdir()
    res = prune_old_temp_dirs(
        parent,
        workspace_root=tmp_path,
        prefix="run_",
        keep_latest=2,
        dry_run=True,
    )
    assert len(res["candidates"]) == 1  # type: ignore[arg-type]
    with pytest.raises(LimitsViolationError):
        prune_old_temp_dirs(parent, workspace_root=tmp_path, prefix="../", keep_latest=1)


def test_free_tier_limits_and_multi_prefix_scrubbed_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ft = free_tier_limits()
    assert ft.tpm_limit == 7200
    assert ft.max_run_seconds == 600.0
    assert ft.max_service_latency_seconds == 1.0

    monkeypatch.setenv("GROQ_API_KEY", "gsk_must_not_leak_to_docker")
    seen_envs: list[dict[str, str]] = []

    def fake_runner(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        seen_envs.append(dict(kwargs.get("env") or {}))  # type: ignore[arg-type]
        if cmd[:2] == ["docker", "ps"]:
            filt = cmd[cmd.index("--filter") + 1]
            if "forgezero-svc-" in filt:
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=b"forgezero-svc-demo1\nother-app\n", stderr=b""
                )
            return subprocess.CompletedProcess(cmd, 0, stdout=b"forgezero-sbx-demo2\n", stderr=b"")
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    res = cleanup_orphan_forgezero_containers(
        prefixes=("forgezero-sbx-", "forgezero-svc-"),
        dry_run=True,
        runner=fake_runner,
    )
    assert res["matched"] == ["forgezero-sbx-demo2", "forgezero-svc-demo1"]
    assert res["removed"] == []
    assert all("GROQ_API_KEY" not in env for env in seen_envs)
