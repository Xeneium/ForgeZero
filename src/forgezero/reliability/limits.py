"""Unified fail-closed resource/usage limits and prefix-safe cleanup helpers."""

from __future__ import annotations

import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from forgezero.paths import resolve_workspace_path
from forgezero.rehearsal.models import RehearsalConfig
from forgezero.sandbox import _clean_host_env
from forgezero.sandbox_policy import SandboxPolicy

_SAFE_CONTAINER_RE = re.compile(r"^forgezero-(?:sbx|svc)-[a-zA-Z0-9_-]+$")


class LimitsViolationError(ValueError):
    """Raised when a policy or run config exceeds FactoryLimitsProfile bounds."""


class FactoryLimitsProfile(BaseModel):
    """Centralized validated resource, concurrency, usage, and artifact caps."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # Sandbox caps
    cpus: float = Field(default=1.0, ge=0.25, le=2.0)
    memory_mb: int = Field(default=512, ge=128, le=1024)
    pids_limit: int = Field(default=64, ge=16, le=128)
    timeout_seconds: float = Field(default=30.0, ge=5.0, le=60.0)
    max_output_bytes: int = Field(default=65_536, ge=8_192, le=262_144)
    tmpfs_size_mb: int = Field(default=64, ge=16, le=128)
    cpu_only: Literal[True] = True
    network_mode: Literal["none"] = "none"
    allow_execution_default: Literal[False] = False

    # Inference & team caps
    max_concurrency: Literal[1] = 1
    tpm_limit: int | None = Field(default=None, ge=1_000, le=1_000_000)
    max_total_groq_requests: int = Field(default=30, ge=5, le=60)
    max_total_tokens: int = Field(default=80_000, ge=1_000, le=150_000)
    max_run_seconds: float = Field(default=480.0, ge=30.0, le=600.0)
    max_tasks: int = Field(default=3, ge=1, le=5)
    max_repair_attempts: int = Field(default=2, ge=1, le=3)
    max_hops_per_task: int = Field(default=12, ge=4, le=20)
    max_reconnects_per_agent: int = Field(default=2, ge=0, le=3)

    # Workspace & artifact caps
    max_log_bytes: int = Field(default=2_000_000, ge=10_000, le=20_000_000)
    max_release_bytes: int = Field(default=5_000_000, ge=10_000, le=50_000_000)
    max_service_latency_seconds: float = Field(default=1.0, gt=0.0, le=5.0)
    max_temp_runs_retained: int = Field(default=10, ge=1, le=50)


def default_rehearsal_limits() -> FactoryLimitsProfile:
    """Return the default balanced limits profile for live rehearsals."""
    return FactoryLimitsProfile()


def free_tier_limits() -> FactoryLimitsProfile:
    """Return a limits profile tuned for Groq Free Plan (~8K TPM pacing headroom)."""
    return FactoryLimitsProfile(
        tpm_limit=7200,
        max_run_seconds=600.0,
    )


def strict_ci_limits() -> FactoryLimitsProfile:
    """Return a tighter limits profile suited for CI or smoke checks."""
    return FactoryLimitsProfile(
        cpus=1.0,
        memory_mb=256,
        pids_limit=48,
        timeout_seconds=15.0,
        max_output_bytes=32_768,
        max_total_groq_requests=12,
        max_total_tokens=24_000,
        max_run_seconds=180.0,
        max_tasks=2,
        max_repair_attempts=1,
        max_hops_per_task=8,
        max_reconnects_per_agent=1,
    )


def validate_against_sandbox_policy(
    profile: FactoryLimitsProfile,
    policy: SandboxPolicy,
) -> None:
    """Fail closed if *policy* relaxes any cap defined by *profile*."""
    if not policy.cpu_only:
        raise LimitsViolationError("SandboxPolicy must remain cpu_only=True.")
    if policy.network_mode != profile.network_mode:
        raise LimitsViolationError(
            f"SandboxPolicy network_mode={policy.network_mode!r} violates {profile.network_mode!r}."
        )
    if policy.cpus > profile.cpus:
        raise LimitsViolationError(f"SandboxPolicy cpus={policy.cpus} exceeds {profile.cpus}.")
    if policy.memory_mb > profile.memory_mb:
        raise LimitsViolationError(
            f"SandboxPolicy memory_mb={policy.memory_mb} exceeds {profile.memory_mb}."
        )
    if policy.pids_limit > profile.pids_limit:
        raise LimitsViolationError(
            f"SandboxPolicy pids_limit={policy.pids_limit} exceeds {profile.pids_limit}."
        )
    if policy.timeout_seconds > profile.timeout_seconds:
        raise LimitsViolationError(
            f"SandboxPolicy timeout_seconds={policy.timeout_seconds} exceeds "
            f"{profile.timeout_seconds}."
        )
    if policy.max_output_bytes > profile.max_output_bytes:
        raise LimitsViolationError(
            f"SandboxPolicy max_output_bytes={policy.max_output_bytes} exceeds "
            f"{profile.max_output_bytes}."
        )
    if policy.tmpfs_size_mb > profile.tmpfs_size_mb:
        raise LimitsViolationError(
            f"SandboxPolicy tmpfs_size_mb={policy.tmpfs_size_mb} exceeds {profile.tmpfs_size_mb}."
        )


def validate_against_rehearsal_config(
    profile: FactoryLimitsProfile,
    config: RehearsalConfig,
) -> None:
    """Fail closed if *config* exceeds any budget or loop cap in *profile*."""
    checks = [
        ("max_tasks", config.max_tasks, profile.max_tasks),
        ("max_repair_attempts", config.max_repair_attempts, profile.max_repair_attempts),
        ("max_hops_per_task", config.max_hops_per_task, profile.max_hops_per_task),
        (
            "max_total_groq_requests",
            config.max_total_groq_requests,
            profile.max_total_groq_requests,
        ),
        ("max_total_tokens", config.max_total_tokens, profile.max_total_tokens),
        ("max_run_seconds", config.max_run_seconds, profile.max_run_seconds),
        (
            "max_reconnects_per_agent",
            config.max_reconnects_per_agent,
            profile.max_reconnects_per_agent,
        ),
    ]
    for name, actual, limit in checks:
        if actual > limit:
            raise LimitsViolationError(f"RehearsalConfig {name}={actual} exceeds limit {limit}.")


def list_forgezero_containers(
    *,
    prefix: str = "forgezero-sbx-",
    prefixes: tuple[str, ...] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> list[str]:
    """Read-only listing of Docker containers strictly matching *prefix* or *prefixes*."""
    target_prefixes = prefixes if prefixes is not None else (prefix,)
    for item in target_prefixes:
        if not (item.startswith("forgezero-sbx-") or item.startswith("forgezero-svc-")):
            raise LimitsViolationError(
                "Container prefix must start with 'forgezero-sbx-' or 'forgezero-svc-'."
            )
    seen: set[str] = set()
    matched: list[str] = []
    safe_env = _clean_host_env()
    for item in target_prefixes:
        try:
            proc = runner(
                ["docker", "ps", "-a", "--filter", f"name={item}", "--format", "{{.Names}}"],
                capture_output=True,
                timeout=5.0,
                shell=False,
                env=safe_env,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if proc.returncode != 0:
            continue
        for line in (proc.stdout or b"").decode("utf-8", errors="replace").splitlines():
            name = line.strip()
            if (
                name
                and name not in seen
                and _SAFE_CONTAINER_RE.fullmatch(name)
                and name.startswith(item)
            ):
                seen.add(name)
                matched.append(name)
    return matched


def cleanup_orphan_forgezero_containers(
    *,
    prefix: str = "forgezero-sbx-",
    prefixes: tuple[str, ...] | None = None,
    dry_run: bool = True,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> dict[str, object]:
    """Inspect (or remove when dry_run=False) strictly forgezero-sbx-*/svc-* orphan containers."""
    matched = list_forgezero_containers(prefix=prefix, prefixes=prefixes, runner=runner)
    removed: list[str] = []
    errors: list[str] = []
    safe_env = _clean_host_env()
    if not dry_run:
        for name in matched:
            if not _SAFE_CONTAINER_RE.fullmatch(name):
                continue
            try:
                proc = runner(
                    ["docker", "rm", "-f", name],
                    capture_output=True,
                    timeout=5.0,
                    shell=False,
                    env=safe_env,
                )
                if proc.returncode == 0:
                    removed.append(name)
                else:
                    errors.append(name)
            except (OSError, subprocess.TimeoutExpired):
                errors.append(name)
    return {
        "dry_run": dry_run,
        "matched": matched,
        "removed": removed,
        "errors": errors,
    }


def prune_old_temp_dirs(
    parent_dir: Path,
    *,
    workspace_root: Path,
    prefix: str,
    keep_latest: int = 5,
    exclude_names: frozenset[str] = frozenset(),
    dry_run: bool = True,
) -> dict[str, object]:
    """Prune oldest workspace-confined temp dirs matching *prefix* beyond *keep_latest*."""
    resolved_parent = resolve_workspace_path(parent_dir, workspace_root)
    if not resolved_parent.is_dir():
        return {"dry_run": dry_run, "candidates": [], "removed": []}
    if not prefix or "/" in prefix or "\\" in prefix or ".." in prefix:
        raise LimitsViolationError(f"Unsafe temp directory prefix {prefix!r}.")

    matching = [
        entry
        for entry in resolved_parent.iterdir()
        if entry.is_dir()
        and not entry.is_symlink()
        and entry.name.startswith(prefix)
        and entry.name not in exclude_names
    ]
    matching.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    to_prune = matching[max(0, keep_latest) :]
    removed: list[str] = []
    if not dry_run:
        for path in to_prune:
            safe_path = resolve_workspace_path(path, resolved_parent)
            shutil.rmtree(safe_path, ignore_errors=False)
            removed.append(safe_path.name)
    return {
        "dry_run": dry_run,
        "candidates": [p.name for p in to_prune],
        "removed": removed,
    }
