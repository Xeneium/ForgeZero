"""Read-only Phase A pre-flight, identity reconciliation, and GO/NO-GO gate CLI."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import subprocess
import time
import tomllib
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from band.client.rest import AsyncRestClient

from forgezero.band.config import load_band_config
from forgezero.band.credentials import CredentialStore
from forgezero.band.errors import sanitize_band_error
from forgezero.band.provisioning import (
    BandProvisioner,
    _close_rest_sync_or_async,
    _extract_agent_list,
    _get_field,
)
from forgezero.env import (
    EnvParseError,
    diagnose_env_key,
    read_dotenv_filtered,
)
from forgezero.inference.config import (
    ALLOWED_API_ORIGIN,
    ALLOWED_MODEL,
    ALLOWED_PROVIDER,
    load_inference_config,
)
from forgezero.inference.errors import (
    AuthenticationError,
    InferenceConfigError,
    sanitize_error_message,
)
from forgezero.paths import resolve_workspace_path
from forgezero.rehearsal.artifacts import (
    ArtifactSecurityError,
    _atomic_write_text,
    assert_no_raw_secrets,
)
from forgezero.sandbox_policy import SandboxPolicy

try:
    from scripts.ops.doctor import run_doctor
except ModuleNotFoundError:  # Direct CLI run: python scripts/ops/preflight_phase_a.py
    from doctor import run_doctor  # type: ignore[import-not-found,no-redef]

PRODUCTION_KEEP_EXPECTED_IDS: dict[str, str] = {
    "forgezero_atlas": "058108d8-1835-4069-90f9-f7a70c25d429",
    "forgezero_forge": "a23366c9-1134-4fef-a2e9-34601e17f681",
    "forgezero_sentinel": "5f6f36e1-23b9-4005-815c-68504ec1ed2a",
}

DIAGNOSTIC_ISOLATE_EXPECTED_IDS: dict[str, str] = {
    "forgezero_probe_sender": "71ae2063-0d3f-47a7-b606-61829a3845cf",
    "forgezero_probe_responder": "a2660cc6-17e3-4551-8f00-7a1f596953da",
}

LEGACY_DUPLICATE_NAMES: frozenset[str] = frozenset({"ATLAS", "FORGE", "SENTINEL"})

KNOWN_ROOMS: dict[str, str] = {
    "9fc4990c-1d34-4847-ba8f-249d4e820af8": "ForgeZero Factory",
    "9d77b57d-acb7-4787-8ab4-a65783388d21": "ForgeZero Diagnostic",
    "d604b721-4065-437b-88bb-3945b10a9f16": "ForgeZero Rehearsal",
}

PRODUCTION_OR_REHEARSAL_ROOM_IDS: frozenset[str] = frozenset(
    {
        "9fc4990c-1d34-4847-ba8f-249d4e820af8",
        "d604b721-4065-437b-88bb-3945b10a9f16",
    }
)

ALLOWED_GROQ_RATE_LIMIT_HEADERS: tuple[str, ...] = (
    "x-ratelimit-limit-requests",
    "x-ratelimit-limit-tokens",
    "x-ratelimit-remaining-requests",
    "x-ratelimit-remaining-tokens",
    "x-ratelimit-reset-requests",
    "x-ratelimit-reset-tokens",
    "retry-after",
)

_REQUIRED_IGNORE_PATHS: tuple[str, ...] = (
    ".env",
    ".forgezero/",
    ".uv_cache/",
    ".pytest_tmp/",
)

_CREDENTIAL_FILENAME_RE = re.compile(
    r"(?:^|/)(?:"
    r"\.env(?!\.example$)(?:\..+)?$"
    r"|.*\.secret\.json$"
    r"|.*\.(?:pem|key|p12|pfx|db)$"
    r"|.*\.sqlite.*$"
    r"|credentials\.json$"
    r")",
    re.IGNORECASE,
)

_CANONICAL_ENV_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
_ORPHAN_CONTAINER_RE = re.compile(r"^forgezero-(?:sbx|svc)-[A-Za-z0-9_-]+$")
_DOCKERFILE_BASE_RE = re.compile(r"python:3\.13-slim@sha256:([0-9a-f]{64})")
_DOCKERFILE_PYTEST_RE = re.compile(r"pytest==([0-9A-Za-z._-]+)")
_DOCKERFILE_RUFF_RE = re.compile(r"ruff==([0-9A-Za-z._-]+)")

_EXTRA_ZERO_ECHO_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?<![A-Za-z0-9_])gsk_[A-Za-z0-9_-]{4,}"),
    re.compile(r"\bbearer\s+[A-Za-z0-9._-]{4,}", re.IGNORECASE),
    re.compile(
        r"(?:api[_-]?key|client[_-]?secret|secret[_-]?key|private[_-]?key)\s*[=:]\s*"
        r"['\"]?[^\s'\",;]{4,}",
        re.IGNORECASE,
    ),
)

_SAFE_KEY_PLACEHOLDERS = frozenset(
    {
        "",
        "changeme",
        "placeholder",
        "your_groq_api_key_here",
        "your_band_user_api_key_here",
    }
)

_SAFE_REPORT_SUMMARY_KEYS = (
    "status",
    "phase",
    "run_id",
    "autonomous_clean",
    "total_tokens",
    "total_requests",
    "base_image_digest",
    "clean_room_status",
    "room_id",
    "band_desktop_export",
    "source",
    "error",
    "provider",
    "model",
)


def _decode_bytes(data: bytes | str | None) -> str:
    if data is None:
        return ""
    if isinstance(data, str):
        return data
    return data.decode("utf-8", errors="replace")


def _scrubbed_env() -> dict[str, str]:
    """Return minimal subprocess env excluding Groq/BAND credentials."""
    return {k: v for k, v in os.environ.items() if not k.upper().startswith(("GROQ_", "BAND_"))}


def _list_windows_user_env_names() -> list[str]:
    """Read-only inspection of Windows User env variable NAMES matching GROQ_*/BAND_*."""
    if os.name != "nt":
        return []
    ps_cmd = (
        "[Environment]::GetEnvironmentVariables('User').Keys | "
        "Where-Object { $_ -like 'GROQ_*' -or $_ -like 'BAND_*' } | "
        "Sort-Object"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            capture_output=True,
            timeout=5.0,
            shell=False,
            env=_scrubbed_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0:
        return []
    return [line.strip() for line in _decode_bytes(proc.stdout).splitlines() if line.strip()]


def _extract_uv_lock_versions(lock_path: Path) -> dict[str, str]:
    if not lock_path.is_file():
        return {}
    try:
        data = tomllib.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    versions: dict[str, str] = {}
    for pkg in data.get("package", []):
        if isinstance(pkg, dict):
            name = pkg.get("name")
            ver = pkg.get("version")
            if isinstance(name, str) and isinstance(ver, str) and name in {"pytest", "ruff"}:
                versions[name] = ver
    return versions


def check_local_environment(
    workspace_root: Path,
    *,
    dotenv_rel: str = ".env",
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> dict[str, Any]:
    """Check local toolchain, lockfile, Git hygiene, tracked files, WSL2, and sandbox default."""
    doctor_report = run_doctor(
        workspace_root=workspace_root,
        dotenv_rel=dotenv_rel,
        check_docker=False,
    )
    doctor_by_name = {c["check"]: c for c in doctor_report["checks"]}

    git_version = "unavailable"
    git_status_count = 0
    tracked_credential_files: list[str] = []
    ignored_paths: dict[str, bool] = {}

    if shutil.which("git"):
        try:
            ver_proc = runner(
                ["git", "--version"],
                cwd=workspace_root,
                capture_output=True,
                timeout=5.0,
                shell=False,
                env=_scrubbed_env(),
            )
            if ver_proc.returncode == 0:
                git_version = _decode_bytes(ver_proc.stdout).strip()
        except (OSError, subprocess.TimeoutExpired):
            pass

        try:
            status_proc = runner(
                ["git", "status", "--short"],
                cwd=workspace_root,
                capture_output=True,
                timeout=5.0,
                shell=False,
                env=_scrubbed_env(),
            )
            if status_proc.returncode == 0:
                lines = [
                    line for line in _decode_bytes(status_proc.stdout).splitlines() if line.strip()
                ]
                git_status_count = len(lines)
        except (OSError, subprocess.TimeoutExpired):
            pass

        try:
            ls_proc = runner(
                ["git", "ls-files"],
                cwd=workspace_root,
                capture_output=True,
                timeout=5.0,
                shell=False,
                env=_scrubbed_env(),
            )
            if ls_proc.returncode == 0:
                for rel in _decode_bytes(ls_proc.stdout).splitlines():
                    norm = rel.strip().replace("\\", "/")
                    if norm and _CREDENTIAL_FILENAME_RE.search(norm):
                        tracked_credential_files.append(norm)
        except (OSError, subprocess.TimeoutExpired):
            pass

        for target in _REQUIRED_IGNORE_PATHS:
            try:
                ign_proc = runner(
                    ["git", "check-ignore", "-q", target],
                    cwd=workspace_root,
                    capture_output=True,
                    timeout=5.0,
                    shell=False,
                    env=_scrubbed_env(),
                )
                ignored_paths[target] = ign_proc.returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                ignored_paths[target] = False

    # Read-only WSL2 check (non-fatal WARN/INFO if unavailable)
    wsl2_status = "INFO_UNAVAILABLE"
    wsl2_detail = "wsl CLI not found or unavailable"
    if os.name == "nt" and shutil.which("wsl"):
        try:
            wsl_proc = runner(
                ["wsl", "--status"],
                capture_output=True,
                timeout=5.0,
                shell=False,
                env=_scrubbed_env(),
            )
            raw_out = _decode_bytes(wsl_proc.stdout).replace("\x00", "").strip()
            raw_err = _decode_bytes(wsl_proc.stderr).replace("\x00", "").strip()
            if wsl_proc.returncode == 0:
                wsl2_status = "PASS"
                first_line = next((ln.strip() for ln in raw_out.splitlines() if ln.strip()), "ok")
                wsl2_detail = first_line[:160]
            else:
                wsl2_status = "WARN"
                wsl2_detail = (raw_err or raw_out or f"exit={wsl_proc.returncode}")[:160]
        except (OSError, subprocess.TimeoutExpired) as exc:
            wsl2_status = "WARN"
            wsl2_detail = f"wsl check unavailable: {type(exc).__name__}"

    allow_exec_default_false = SandboxPolicy().allow_execution is False
    unignored = [p for p, ok in ignored_paths.items() if not ok]

    hard_fail = (
        doctor_by_name.get("python_3_13", {}).get("status") == "FAIL"
        or doctor_by_name.get("uv_lock", {}).get("status") == "FAIL"
        or not allow_exec_default_false
        or bool(tracked_credential_files)
    )
    has_warn = (
        doctor_by_name.get("project_venv", {}).get("status") == "WARN"
        or doctor_by_name.get("gitignore_rules", {}).get("status") == "WARN"
        or bool(unignored)
        or wsl2_status == "WARN"
    )
    status = "FAIL" if hard_fail else ("WARN" if has_warn else "PASS")
    return {
        "status": status,
        "python": doctor_by_name.get("python_3_13", {}),
        "project_venv": doctor_by_name.get("project_venv", {}),
        "uv_lock": doctor_by_name.get("uv_lock", {}),
        "git_version": git_version,
        "git_status_count": git_status_count,
        "gitignore_rules": doctor_by_name.get("gitignore_rules", {}),
        "git_check_ignore": ignored_paths,
        "tracked_credential_files": tracked_credential_files,
        "wsl2": {"status": wsl2_status, "detail": wsl2_detail},
        "allow_execution_default_false": allow_exec_default_false,
        "dockerfile_pins_check": doctor_by_name.get("dockerfile_pins", {}),
    }


def _inspect_key_format(value: str | None, *, expected_prefix: str | None = None) -> dict[str, Any]:
    diag = diagnose_env_key(value, placeholders=_SAFE_KEY_PLACEHOLDERS)
    issue: str | None = None
    if not diag["present"]:
        issue = "missing"
    elif diag["is_placeholder"]:
        issue = "placeholder"
    elif diag["has_whitespace"]:
        issue = "has_whitespace"
    elif expected_prefix is not None and value is not None:
        if not value.strip().startswith(expected_prefix):
            issue = f"unexpected_prefix_expected_{expected_prefix}"
    return {
        "present": bool(diag["present"]),
        "format_issue": issue,
    }


def check_env_hygiene(
    workspace_root: Path,
    *,
    dotenv_rel: str = ".env",
    environ: Mapping[str, str] | None = None,
    user_env_keys_fn: Callable[[], list[str]] | None = None,
) -> dict[str, Any]:
    """Inspect .env encoding/BOM/key hygiene and env-shadow NAMES without echoing values."""
    source_env = os.environ if environ is None else environ
    user_keys_reader = user_env_keys_fn or _list_windows_user_env_names

    dotenv_path = resolve_workspace_path(dotenv_rel, workspace_root)
    exists = dotenv_path.is_file()
    size_bytes = 0
    utf8_bom = False
    line_endings = "NONE"
    non_canonical_keys: list[str] = []
    duplicate_normalized_keys: list[str] = []
    parse_error: str | None = None
    dotenv_vals: dict[str, str] = {}

    if exists:
        raw_bytes = dotenv_path.read_bytes()
        size_bytes = len(raw_bytes)
        utf8_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
        has_crlf = b"\r\n" in raw_bytes
        has_lf_only = b"\n" in raw_bytes.replace(b"\r\n", b"")
        if has_crlf and has_lf_only:
            line_endings = "MIXED"
        elif has_crlf:
            line_endings = "CRLF"
        elif has_lf_only:
            line_endings = "LF"

        seen_norm: dict[str, set[str]] = {}
        raw_text = raw_bytes.decode("utf-8-sig", errors="replace")
        for line in raw_text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            raw_key, raw_val = stripped.split("=", 1)
            key_clean = raw_key.strip()
            if not _CANONICAL_ENV_KEY_RE.match(key_clean):
                non_canonical_keys.append(key_clean)
            norm = key_clean.upper()
            val_clean = raw_val.strip().strip('"').strip("'")
            seen_norm.setdefault(norm, set()).add(val_clean)

        duplicate_normalized_keys = sorted(k for k, vals in seen_norm.items() if len(vals) > 1)
        try:
            dotenv_vals = read_dotenv_filtered(
                dotenv_path,
                workspace_root,
                allowed_keys=("GROQ_API_KEY", "BAND_USER_API_KEY"),
            )
        except EnvParseError as exc:
            parse_error = sanitize_error_message(str(exc))

    proc_env_names = sorted(k for k in source_env if k.upper().startswith(("GROQ_", "BAND_")))
    proc_upper = {k.upper(): v for k, v in source_env.items()}
    differs_from_dotenv: list[str] = []
    for key in ("GROQ_API_KEY", "BAND_USER_API_KEY"):
        if key in proc_upper and key in dotenv_vals and proc_upper[key] != dotenv_vals[key]:
            differs_from_dotenv.append(key)

    user_env_names = sorted(user_keys_reader())
    user_env_shadow_names = [
        k for k in user_env_names if k.upper() in {"GROQ_API_KEY", "BAND_USER_API_KEY"}
    ]

    # Check .env.example contains placeholders only
    env_example_path = workspace_root / ".env.example"
    env_example_placeholders_only = True
    env_example_issues: list[str] = []
    if env_example_path.is_file():
        ex_vals = read_dotenv_filtered(
            env_example_path,
            workspace_root,
            allowed_keys=("GROQ_API_KEY", "BAND_USER_API_KEY"),
        )
        for key, val in ex_vals.items():
            if val.strip().lower() not in _SAFE_KEY_PLACEHOLDERS:
                env_example_placeholders_only = False
                env_example_issues.append(key)

    groq_status = _inspect_key_format(
        dotenv_vals.get("GROQ_API_KEY") or proc_upper.get("GROQ_API_KEY"),
        expected_prefix="gsk_",
    )
    band_status = _inspect_key_format(
        dotenv_vals.get("BAND_USER_API_KEY") or proc_upper.get("BAND_USER_API_KEY"),
    )

    hard_fail = (
        bool(duplicate_normalized_keys)
        or (parse_error is not None)
        or not env_example_placeholders_only
    )
    has_warn = (
        not exists
        or utf8_bom
        or line_endings == "MIXED"
        or bool(non_canonical_keys)
        or bool(differs_from_dotenv)
        or bool(user_env_shadow_names)
        or groq_status["format_issue"] is not None
        or band_status["format_issue"] is not None
    )
    status = "FAIL" if hard_fail else ("WARN" if has_warn else "PASS")
    return {
        "status": status,
        "dotenv_exists": exists,
        "dotenv_size_bytes": size_bytes,
        "utf8_bom": utf8_bom,
        "line_endings": line_endings,
        "non_canonical_keys": sorted(set(non_canonical_keys)),
        "duplicate_normalized_keys": duplicate_normalized_keys,
        "parse_error": parse_error,
        "keys": {
            "GROQ_API_KEY": groq_status,
            "BAND_USER_API_KEY": band_status,
        },
        "process_env_names": proc_env_names,
        "process_differs_from_dotenv": differs_from_dotenv,
        "user_env_names": user_env_names,
        "user_env_shadow_names": user_env_shadow_names,
        "env_example_placeholders_only": env_example_placeholders_only,
        "env_example_issues": env_example_issues,
    }


def _scan_legacy_code_references(
    workspace_root: Path,
    legacy_ids: Iterable[str],
) -> dict[str, bool]:
    """Check src/ and scripts/ for active references to legacy duplicate IDs or slug literals."""
    refs: dict[str, bool] = {name: False for name in LEGACY_DUPLICATE_NAMES}
    id_list = [i for i in legacy_ids if i]
    if not id_list:
        return refs
    for folder in ("src", "scripts"):
        base = workspace_root / folder
        if not base.is_dir():
            continue
        for py_file in base.rglob("*.py"):
            if py_file.name == "preflight_phase_a.py":
                continue
            try:
                text = py_file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for aid in id_list:
                if aid in text:
                    refs[aid] = True
    return refs


def classify_band_agents(
    remote_agents: list[Any],
    local_registry: Mapping[str, Mapping[str, str]],
    secret_presence: Mapping[str, bool],
    *,
    auth_results: Mapping[str, Mapping[str, Any]] | None = None,
    code_refs: Mapping[str, bool] | None = None,
) -> dict[str, Any]:
    """Classify discovered remote BAND agents deterministically with fail-closed flags."""
    auth_map = auth_results or {}
    refs_map = code_refs or {}
    name_counts = Counter(
        str(_get_field(item, "name"))
        for item in remote_agents
        if isinstance(_get_field(item, "name"), str)
    )
    flags: list[str] = []
    if any(count > 1 for count in name_counts.values()):
        flags.append("DUPLICATE_REMOTE_NAME")
        flags.append("RECONCILIATION_REQUIRED")

    records: list[dict[str, Any]] = []
    seen_keep: set[str] = set()
    for item in remote_agents:
        name = _get_field(item, "name")
        agent_id = _get_field(item, "id")
        slug = _get_field(item, "slug") or _get_field(item, "handle")
        if not isinstance(name, str) or not isinstance(agent_id, str):
            continue

        local_entry = local_registry.get(name, {})
        local_id = local_entry.get("agent_id")
        has_secret = bool(secret_presence.get(name, False))

        if name in PRODUCTION_KEEP_EXPECTED_IDS:
            classification = "PRODUCTION_KEEP"
            seen_keep.add(name)
            expected_id = PRODUCTION_KEEP_EXPECTED_IDS[name]
            expected_match = agent_id == expected_id
            local_match = local_id == agent_id
            if not expected_match or not local_match:
                flags.append("UUID_MISMATCH")
                flags.append("RECONCILIATION_REQUIRED")
            auth_info = auth_map.get(name)
            authenticated: bool | None = None
            if auth_info is not None:
                authenticated = bool(auth_info.get("authenticated"))
                if not authenticated:
                    flags.append("AUTH_FAILED")
            records.append(
                {
                    "display_name": name,
                    "handle": slug if isinstance(slug, str) else None,
                    "agent_id": agent_id,
                    "classification": classification,
                    "expected_uuid": expected_id,
                    "expected_uuid_match": expected_match,
                    "local_registry_match": local_match,
                    "local_secret_present": has_secret,
                    "authenticated": authenticated,
                    "duplicate_remote_name": name_counts[name] > 1,
                }
            )
        elif name in DIAGNOSTIC_ISOLATE_EXPECTED_IDS:
            classification = "DIAGNOSTIC_ISOLATE"
            expected_id = DIAGNOSTIC_ISOLATE_EXPECTED_IDS[name]
            expected_match = agent_id == expected_id
            local_match = local_id == agent_id
            if not expected_match or not local_match:
                flags.append("UUID_MISMATCH")
                flags.append("RECONCILIATION_REQUIRED")
            records.append(
                {
                    "display_name": name,
                    "handle": slug if isinstance(slug, str) else None,
                    "agent_id": agent_id,
                    "classification": classification,
                    "expected_uuid": expected_id,
                    "expected_uuid_match": expected_match,
                    "local_registry_match": local_match,
                    "local_secret_present": has_secret,
                    "authenticated": None,
                    "duplicate_remote_name": name_counts[name] > 1,
                }
            )
        elif name in LEGACY_DUPLICATE_NAMES:
            classification = "LEGACY_DUPLICATE_RETIRE_CANDIDATE"
            referenced_locally = bool(
                name in local_registry or refs_map.get(name, False) or refs_map.get(agent_id, False)
            )
            records.append(
                {
                    "display_name": name,
                    "handle": slug if isinstance(slug, str) else None,
                    "agent_id": agent_id,
                    "classification": classification,
                    "referenced_locally": referenced_locally,
                    "local_secret_present": has_secret,
                    "recommended_action": "MANUAL_ARCHIVE_OR_DELETE_IN_BAND_UI",
                }
            )
        else:
            records.append(
                {
                    "display_name": name,
                    "handle": slug if isinstance(slug, str) else None,
                    "agent_id": agent_id,
                    "classification": "UNKNOWN_REMOTE",
                    "local_registry_match": local_id == agent_id if local_id else False,
                    "local_secret_present": has_secret,
                }
            )

    missing_keep = sorted(set(PRODUCTION_KEEP_EXPECTED_IDS) - seen_keep)
    if missing_keep:
        flags.append("MISSING_PRODUCTION_KEEP")
        flags.append("RECONCILIATION_REQUIRED")

    counts = Counter(r["classification"] for r in records)
    unique_flags = sorted(set(flags))
    has_fail = bool(unique_flags)
    has_warn = counts["LEGACY_DUPLICATE_RETIRE_CANDIDATE"] > 0 or counts["UNKNOWN_REMOTE"] > 0
    status = "FAIL" if has_fail else ("WARN" if has_warn else "PASS")
    return {
        "status": status,
        "total_remote_agents": len(records),
        "counts_by_classification": {
            "PRODUCTION_KEEP": counts["PRODUCTION_KEEP"],
            "DIAGNOSTIC_ISOLATE": counts["DIAGNOSTIC_ISOLATE"],
            "LEGACY_DUPLICATE_RETIRE_CANDIDATE": counts["LEGACY_DUPLICATE_RETIRE_CANDIDATE"],
            "UNKNOWN_REMOTE": counts["UNKNOWN_REMOTE"],
        },
        "missing_production_keep": missing_keep,
        "flags": unique_flags,
        "agents": records,
    }


def evaluate_room_contamination(
    rooms: list[Any],
    classified_agents: list[dict[str, Any]],
) -> dict[str, Any]:
    """Flag CONTAMINATED_ROOM if a probe or legacy duplicate joins factory/rehearsal."""
    by_id = {a["agent_id"]: a for a in classified_agents if isinstance(a.get("agent_id"), str)}
    forbidden_classes = {"DIAGNOSTIC_ISOLATE", "LEGACY_DUPLICATE_RETIRE_CANDIDATE"}

    room_summaries: list[dict[str, Any]] = []
    contaminated_rooms: list[dict[str, Any]] = []

    for room in rooms:
        room_id = _get_field(room, "id")
        title = _get_field(room, "title") or _get_field(room, "name") or ""
        if not isinstance(room_id, str):
            continue
        participants = _get_field(room, "participants") or []
        participant_ids: list[str] = []
        participant_classes: list[dict[str, str]] = []
        has_forgezero_agent = False
        forbidden_hits: list[dict[str, str]] = []

        for p in participants:
            pid = _get_field(p, "id")
            pname = _get_field(p, "name")
            if not isinstance(pid, str):
                continue
            participant_ids.append(pid)
            cls_info = by_id.get(pid)
            if cls_info is not None:
                c_name = str(cls_info["classification"])
                d_name = str(cls_info["display_name"])
                participant_classes.append({"id": pid, "name": d_name, "classification": c_name})
                has_forgezero_agent = True
                if c_name in forbidden_classes:
                    forbidden_hits.append({"id": pid, "name": d_name, "classification": c_name})
            elif isinstance(pname, str) and (
                pname.startswith("forgezero_") or pname in LEGACY_DUPLICATE_NAMES
            ):
                has_forgezero_agent = True

        title_lower = str(title).lower()
        is_known = room_id in KNOWN_ROOMS
        is_prod_or_rehearsal = (
            room_id in PRODUCTION_OR_REHEARSAL_ROOM_IDS
            or ("factory" in title_lower and "forgezero" in title_lower)
            or ("rehearsal" in title_lower and "forgezero" in title_lower)
        )
        if not (is_known or has_forgezero_agent):
            continue

        entry = {
            "room_id": room_id,
            "title": str(title) or KNOWN_ROOMS.get(room_id, ""),
            "is_production_or_rehearsal": is_prod_or_rehearsal,
            "participant_count": len(participant_ids),
            "known_agent_participants": participant_classes,
            "contaminated": bool(is_prod_or_rehearsal and forbidden_hits),
        }
        room_summaries.append(entry)
        if is_prod_or_rehearsal and forbidden_hits:
            contaminated_rooms.append(
                {
                    "room_id": room_id,
                    "title": entry["title"],
                    "flag": "CONTAMINATED_ROOM",
                    "forbidden_participants": forbidden_hits,
                }
            )

    return {
        "status": "FAIL" if contaminated_rooms else "PASS",
        "total_rooms_inspected": len(rooms),
        "relevant_rooms": room_summaries,
        "contaminated_rooms": contaminated_rooms,
    }


async def check_band_identities_and_rooms(
    workspace_root: Path,
    *,
    dotenv_rel: str = ".env",
    prefer_dotenv: bool = False,
    client_factory: Callable[[str, str], AsyncRestClient] | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Read-only reconciliation of all remote BAND agents, local registry, and rooms."""
    store = CredentialStore(workspace_root)
    local_registry = store.load_registry_metadata()
    all_local_names = sorted(
        set(local_registry)
        | set(PRODUCTION_KEEP_EXPECTED_IDS)
        | set(DIAGNOSTIC_ISOLATE_EXPECTED_IDS)
    )
    secret_presence: dict[str, bool] = {}
    storage_schemes: dict[str, str | None] = {}
    for name in all_local_names:
        scheme = store.inspect_storage_scheme(name)
        storage_schemes[name] = scheme
        secret_presence[name] = scheme is not None

    acl_note = (
        "Windows: credential files inherit directory NTFS ACLs (DPAPI-protected where migrated)"
        if os.name == "nt"
        else "POSIX mode 0o600 enforced by CredentialStore"
    )

    try:
        config = load_band_config(
            environ,
            dotenv_path=workspace_root / dotenv_rel,
            workspace_root=workspace_root,
            require_user_key=True,
            prefer_dotenv=prefer_dotenv,
        )
    except Exception as exc:  # noqa: BLE001
        return {
            "status": "BLOCKED",
            "reason": "config_unavailable",
            "detail": sanitize_band_error(str(exc)),
            "local_registry_names": sorted(local_registry),
            "secret_presence": secret_presence,
            "storage_schemes": storage_schemes,
            "acl_note": acl_note,
        }

    assert config.user_api_key is not None
    user_key = config.user_api_key.get_secret_value()
    factory = client_factory or (
        lambda api_key, base_url: AsyncRestClient(api_key=api_key, base_url=base_url)
    )

    remote_agents: list[Any] = []
    rooms: list[Any] = []
    client = factory(user_key, config.rest_url)
    try:
        # 1. Paginated read-only list_my_agents()
        cursor: str | None = None
        for _ in range(5):
            kwargs: dict[str, Any] = {"limit": 100}
            if cursor:
                kwargs["cursor"] = cursor
            resp = await client.human_api_agents.list_my_agents(**kwargs)
            remote_agents.extend(_extract_agent_list(resp))
            meta = _get_field(resp, "metadata")
            next_cursor = _get_field(meta, "next_cursor") if meta else None
            has_more = _get_field(meta, "has_more") if meta else False
            if has_more and isinstance(next_cursor, str) and next_cursor:
                cursor = next_cursor
            else:
                break

        # 2. Paginated read-only list_my_chats(include="participants")
        room_cursor: str | None = None
        for _ in range(5):
            r_kwargs: dict[str, Any] = {"include": "participants", "limit": 100}
            if room_cursor:
                r_kwargs["cursor"] = room_cursor
            r_resp = await client.human_api_chats.list_my_chats(**r_kwargs)
            page_rooms = _get_field(r_resp, "data") or []
            if isinstance(page_rooms, list):
                rooms.extend(page_rooms)
            meta = _get_field(r_resp, "metadata")
            next_cursor = _get_field(meta, "next_cursor") if meta else None
            has_more = _get_field(meta, "has_more") if meta else False
            if has_more and isinstance(next_cursor, str) and next_cursor:
                room_cursor = next_cursor
            else:
                break

        # 3. Fetch full participant roster for known/relevant rooms when truncated or missing
        hydrated_rooms: list[dict[str, Any]] = []
        for room in rooms:
            rid = _get_field(room, "id")
            title = _get_field(room, "title") or ""
            participants = _get_field(room, "participants") or []
            truncated = bool(_get_field(room, "participants_truncated"))
            if isinstance(rid, str) and (rid in KNOWN_ROOMS or "forgezero" in str(title).lower()):
                if truncated or not participants:
                    p_resp = await client.human_api_participants.list_my_chat_participants(
                        rid, limit=100
                    )
                    p_data = _get_field(p_resp, "data")
                    if isinstance(p_data, list):
                        participants = p_data
            hydrated_rooms.append(
                {
                    "id": rid,
                    "title": title,
                    "status": _get_field(room, "status"),
                    "participants": participants,
                }
            )
    except Exception as exc:  # noqa: BLE001
        return {
            "status": "BLOCKED",
            "reason": "api_error",
            "detail": sanitize_band_error(str(exc), secrets=(user_key,)),
            "local_registry_names": sorted(local_registry),
            "secret_presence": secret_presence,
            "storage_schemes": storage_schemes,
            "acl_note": acl_note,
        }
    finally:
        coro = _close_rest_sync_or_async(client)
        if coro is not None:
            await coro

    # 4. Scoped get_agent_me() verification for canonical 3 PRODUCTION_KEEP identities
    provisioner = BandProvisioner(config, store, client_factory=factory)
    auth_results: dict[str, dict[str, Any]] = {}
    for name, expected_id in PRODUCTION_KEEP_EXPECTED_IDS.items():
        try:
            st = await provisioner.verify_agent_identity(name, expected_agent_id=expected_id)
            auth_results[name] = {
                "authenticated": st.authenticated,
                "remote_id": st.agent_id,
                "error": None if st.authenticated else st.message,
            }
        except Exception as exc:  # noqa: BLE001
            auth_results[name] = {
                "authenticated": False,
                "remote_id": None,
                "error": sanitize_band_error(str(exc), secrets=(user_key,)),
            }

    legacy_ids = [
        str(_get_field(a, "id"))
        for a in remote_agents
        if _get_field(a, "name") in LEGACY_DUPLICATE_NAMES and isinstance(_get_field(a, "id"), str)
    ]
    code_refs = _scan_legacy_code_references(workspace_root, legacy_ids)
    identity_result = classify_band_agents(
        remote_agents,
        local_registry,
        secret_presence,
        auth_results=auth_results,
        code_refs=code_refs,
    )
    room_result = evaluate_room_contamination(hydrated_rooms, identity_result["agents"])

    overall = "PASS"
    if identity_result["status"] == "FAIL" or room_result["status"] == "FAIL":
        overall = "FAIL"
    elif identity_result["status"] == "WARN":
        overall = "WARN"

    return {
        "status": overall,
        "local_registry_names": sorted(local_registry),
        "secret_presence": secret_presence,
        "storage_schemes": storage_schemes,
        "acl_note": acl_note,
        "identities": identity_result,
        "rooms": room_result,
    }


def audit_mention_routing(workspace_root: Path) -> dict[str, Any]:
    """Static read-only audit of UUID @[[id]] vs bare @display_name mention handling."""
    targets = (
        "src/forgezero/band/events.py",
        "src/forgezero/band/transport.py",
        "src/forgezero/agents/handoffs.py",
        "src/forgezero/agents/runtime.py",
        "src/forgezero/rehearsal/orchestrator.py",
    )
    findings: list[dict[str, Any]] = []
    outbound_structured_mentions_uuid = False
    outbound_content_uses_uuid_token = False
    has_inbound_name_fallback = False
    has_outbound_bare_name = False
    has_inbound_uuid_check = False

    for rel in targets:
        path = workspace_root / rel
        if not path.is_file():
            continue
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        for lineno, line in enumerate(lines, 1):
            stripped = line.strip()
            if "ChatMessageRequestMentionsItem(" in stripped and 'kind="mention"' in stripped:
                outbound_structured_mentions_uuid = True
                findings.append(
                    {
                        "file": rel,
                        "line": lineno,
                        "kind": "outbound_structured_uuid",
                        "severity": "PASS",
                        "detail": (
                            "Structured mentions array anchors to agent UUID (kind='mention')."
                        ),
                    }
                )
            if "mention_prefix" in stripped and "recipient_agent_name" in stripped:
                if "@[[" in stripped:
                    outbound_content_uses_uuid_token = True
                else:
                    has_outbound_bare_name = True
                    findings.append(
                        {
                            "file": rel,
                            "line": lineno,
                            "kind": "outbound_bare_name",
                            "severity": "WARN",
                            "detail": (
                                "Outbound text prefix uses @{recipient_agent_name} instead of "
                                "unambiguous UUID token @[[<agent_id>]] (risk with hyphenated "
                                "handles or legacy duplicates)."
                            ),
                        }
                    )
            if (
                "in msg.mentions" in stripped
                or "in event.mentions" in stripped
                or "@[[" in stripped
            ):
                if any(tok in stripped for tok in ("_id in ", "agent_id in ", "@[[")):
                    has_inbound_uuid_check = True
                if any(
                    tok in stripped
                    for tok in (
                        "responder_name in msg.mentions",
                        "self_agent_name in event.mentions",
                        "agent_name in event.mentions",
                    )
                ):
                    has_inbound_name_fallback = True
                    findings.append(
                        {
                            "file": rel,
                            "line": lineno,
                            "kind": "inbound_name_fallback",
                            "severity": "WARN",
                            "detail": (
                                "Inbound mention guard accepts bare display/slug name in "
                                "structured mentions; prefer strict agent_id UUID match."
                            ),
                        }
                    )
            if any(
                pat in stripped
                for pat in (
                    'f"@{responder_name}"',
                    'f"@{self_agent_name}"',
                    'f"@{self.spec.agent_name}"',
                    "@{re.escape(agent_name)}",
                )
            ):
                has_inbound_name_fallback = True
                findings.append(
                    {
                        "file": rel,
                        "line": lineno,
                        "kind": "inbound_name_fallback",
                        "severity": "WARN",
                        "detail": (
                            "Inbound content regex falls back to bare @name text matching "
                            "(underscore vs hyphen handle drift / legacy duplicate risk)."
                        ),
                    }
                )

    status = (
        "PASS"
        if (
            outbound_structured_mentions_uuid
            and outbound_content_uses_uuid_token
            and not has_outbound_bare_name
            and not has_inbound_name_fallback
        )
        else "WARN"
    )
    return {
        "status": status,
        "outbound_structured_mentions_uuid": outbound_structured_mentions_uuid,
        "outbound_content_uses_uuid_token": outbound_content_uses_uuid_token,
        "inbound_uuid_check_present": has_inbound_uuid_check,
        "has_inbound_name_fallback": has_inbound_name_fallback,
        "has_outbound_bare_name": has_outbound_bare_name,
        "findings": findings,
        "phase_b_recommendation": (
            "Emit @[[<agent_id>]] in render_band_message() alongside structured "
            "ChatMessageRequestMentionsItem(id=agent_id, kind='mention'), and restrict "
            "inbound mention acceptance to exact agent_id UUID match (dropping mentions "
            "targeting legacy ATLAS/FORGE/SENTINEL UUIDs)."
            if status == "WARN"
            else "No changes required."
        ),
    }


def _classify_docker_error(stderr: str) -> str:
    lower = stderr.lower()
    if "pipe/docker_engine" in lower or "cannot find the file specified" in lower:
        return "daemon_pipe_missing"
    if "permission denied" in lower or "access is denied" in lower:
        return "permission_denied"
    if "no such image" in lower:
        return "image_missing"
    return "daemon_error"


def check_docker_baseline(
    workspace_root: Path,
    *,
    docker_image: str = "forgezero-sandbox:phase1",
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> dict[str, Any]:
    """Read-only check of Docker daemon, sandbox image, pinned digest, uv.lock pins, orphans."""
    df_path = workspace_root / "docker" / "sandbox" / "Dockerfile"
    dockerfile_digest: str | None = None
    df_pytest: str | None = None
    df_ruff: str | None = None
    if df_path.is_file():
        df_text = df_path.read_text(encoding="utf-8", errors="replace")
        m_base = _DOCKERFILE_BASE_RE.search(df_text)
        m_pytest = _DOCKERFILE_PYTEST_RE.search(df_text)
        m_ruff = _DOCKERFILE_RUFF_RE.search(df_text)
        dockerfile_digest = m_base.group(1) if m_base else None
        df_pytest = m_pytest.group(1) if m_pytest else None
        df_ruff = m_ruff.group(1) if m_ruff else None

    lock_versions = _extract_uv_lock_versions(workspace_root / "uv.lock")
    pins_match = bool(
        df_pytest
        and df_ruff
        and lock_versions.get("pytest") == df_pytest
        and lock_versions.get("ruff") == df_ruff
    )

    if not shutil.which("docker"):
        return {
            "status": "BLOCKED",
            "reason": "docker_cli_missing",
            "image_present": False,
            "dockerfile_base_digest": dockerfile_digest,
            "dockerfile_pins": {"pytest": df_pytest, "ruff": df_ruff},
            "uv_lock_pins": lock_versions,
            "dockerfile_pins_match_lockfile": pins_match,
            "orphan_containers": [],
        }

    try:
        info_proc = runner(
            ["docker", "info", "--format", "{{.OSType}}|{{.ServerVersion}}"],
            capture_output=True,
            timeout=10.0,
            shell=False,
            env=_scrubbed_env(),
        )
    except subprocess.TimeoutExpired:
        return {
            "status": "BLOCKED",
            "reason": "timeout",
            "image_present": False,
            "dockerfile_base_digest": dockerfile_digest,
            "dockerfile_pins": {"pytest": df_pytest, "ruff": df_ruff},
            "uv_lock_pins": lock_versions,
            "dockerfile_pins_match_lockfile": pins_match,
            "orphan_containers": [],
        }
    except OSError as exc:
        return {
            "status": "BLOCKED",
            "reason": _classify_docker_error(str(exc)),
            "detail": sanitize_error_message(str(exc))[:200],
            "image_present": False,
            "dockerfile_base_digest": dockerfile_digest,
            "dockerfile_pins": {"pytest": df_pytest, "ruff": df_ruff},
            "uv_lock_pins": lock_versions,
            "dockerfile_pins_match_lockfile": pins_match,
            "orphan_containers": [],
        }

    if info_proc.returncode != 0:
        err_text = _decode_bytes(info_proc.stderr).strip()
        return {
            "status": "BLOCKED",
            "reason": _classify_docker_error(err_text),
            "detail": sanitize_error_message(err_text)[:240],
            "image_present": False,
            "dockerfile_base_digest": dockerfile_digest,
            "dockerfile_pins": {"pytest": df_pytest, "ruff": df_ruff},
            "uv_lock_pins": lock_versions,
            "dockerfile_pins_match_lockfile": pins_match,
            "orphan_containers": [],
        }

    info_parts = _decode_bytes(info_proc.stdout).strip().split("|", 1)
    os_type = info_parts[0] if info_parts else ""
    server_version = info_parts[1] if len(info_parts) > 1 else ""

    image_present = False
    image_id: str | None = None
    try:
        img_proc = runner(
            ["docker", "image", "inspect", docker_image, "--format", "{{.Id}}"],
            capture_output=True,
            timeout=10.0,
            shell=False,
            env=_scrubbed_env(),
        )
        if img_proc.returncode == 0:
            image_present = True
            image_id = _decode_bytes(img_proc.stdout).strip()
    except (OSError, subprocess.TimeoutExpired):
        pass

    base_repo_digests: list[str] = []
    base_digest_match: bool | None = None
    try:
        base_proc = runner(
            ["docker", "image", "inspect", "python:3.13-slim", "--format", "{{json .RepoDigests}}"],
            capture_output=True,
            timeout=10.0,
            shell=False,
            env=_scrubbed_env(),
        )
        if base_proc.returncode == 0:
            parsed = json.loads(_decode_bytes(base_proc.stdout).strip() or "[]")
            if isinstance(parsed, list):
                base_repo_digests = [str(d) for d in parsed]
                if dockerfile_digest:
                    base_digest_match = any(dockerfile_digest in d for d in base_repo_digests)
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        pass

    orphans: list[dict[str, str]] = []
    try:
        ps_proc = runner(
            ["docker", "ps", "-a", "--format", "{{.Names}}|{{.Status}}"],
            capture_output=True,
            timeout=10.0,
            shell=False,
            env=_scrubbed_env(),
        )
        if ps_proc.returncode == 0:
            for line in _decode_bytes(ps_proc.stdout).splitlines():
                if "|" not in line:
                    continue
                name, st = line.split("|", 1)
                if _ORPHAN_CONTAINER_RE.fullmatch(name.strip()):
                    orphans.append({"name": name.strip(), "status": st.strip()})
    except (OSError, subprocess.TimeoutExpired):
        pass

    if not image_present:
        status = "FAIL"
        reason: str | None = "image_missing"
    elif not pins_match or orphans or base_digest_match is False:
        status = "WARN"
        reason = None
    else:
        status = "PASS"
        reason = None

    return {
        "status": status,
        "reason": reason,
        "os_type": os_type,
        "server_version": server_version,
        "docker_image": docker_image,
        "image_present": image_present,
        "image_id": image_id,
        "dockerfile_base_digest": dockerfile_digest,
        "base_repo_digests": base_repo_digests,
        "base_digest_match": base_digest_match,
        "dockerfile_pins": {"pytest": df_pytest, "ruff": df_ruff},
        "uv_lock_pins": lock_versions,
        "dockerfile_pins_match_lockfile": pins_match,
        "orphan_containers": orphans,
    }


def parse_groq_rate_limit_headers(headers: Mapping[str, str]) -> tuple[dict[str, str], str]:
    """Extract strictly allowlisted Groq rate-limit headers and compute conservative tier hint."""
    lowered = {k.lower(): v for k, v in headers.items()}
    allowed = {name: lowered[name] for name in ALLOWED_GROQ_RATE_LIMIT_HEADERS if name in lowered}
    raw_tpm = allowed.get("x-ratelimit-limit-tokens")
    if raw_tpm is None:
        return allowed, "unknown_headers_absent"
    try:
        tpm_val = int(raw_tpm.strip())
    except ValueError:
        return allowed, "unknown_headers_absent"
    if tpm_val <= 8000:
        return allowed, "likely_free_tier_8k_tpm"
    return allowed, "likely_paid_or_higher_tier"


async def check_groq_tier(
    workspace_root: Path,
    *,
    dotenv_rel: str = ".env",
    prefer_dotenv: bool = False,
    http_client: httpx.AsyncClient | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Execute one tiny Groq HTTPS probe (zero retries) capturing allowlisted headers only."""
    try:
        config = load_inference_config(
            environ,
            dotenv_path=workspace_root / dotenv_rel,
            workspace_root=workspace_root,
            prefer_dotenv=prefer_dotenv,
        )
    except (AuthenticationError, InferenceConfigError) as exc:
        return {
            "status": "BLOCKED",
            "reason": "groq_config_unavailable",
            "detail": sanitize_error_message(str(exc)),
            "rate_limit_headers": {},
            "tier_hint": "unknown_headers_absent",
        }

    if (
        config.provider != ALLOWED_PROVIDER
        or config.model != ALLOWED_MODEL
        or config.api_base_url != ALLOWED_API_ORIGIN
    ):
        return {
            "status": "FAIL",
            "reason": "inference_lock_violation",
            "rate_limit_headers": {},
            "tier_hint": "unknown_headers_absent",
        }

    secret_val = config.api_key.get_secret_value().strip()
    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(
        verify=True,
        follow_redirects=False,
        timeout=httpx.Timeout(15.0),
    )
    url = f"{ALLOWED_API_ORIGIN}/openai/v1/chat/completions"
    payload = {
        "model": ALLOWED_MODEL,
        "messages": [{"role": "user", "content": "Reply OK"}],
        "max_completion_tokens": 16,
    }
    start = time.monotonic()
    try:
        resp = await client.post(
            url,
            headers={"Authorization": f"Bearer {secret_val}"},
            json=payload,
        )
        elapsed_ms = round((time.monotonic() - start) * 1000.0, 1)
        rl_headers, tier_hint = parse_groq_rate_limit_headers(resp.headers)
        usage: dict[str, int] = {}
        try:
            body = resp.json()
            if isinstance(body, dict) and isinstance(body.get("usage"), dict):
                for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                    val = body["usage"].get(key)
                    if isinstance(val, int):
                        usage[key] = val
        except ValueError:
            pass

        if resp.status_code == 200:
            status = "PASS"
            reason = None
        elif resp.status_code == 429:
            status = "WARN"
            reason = "rate_limited_429"
        elif resp.status_code in {401, 403}:
            status = "FAIL"
            reason = f"auth_rejected_{resp.status_code}"
        else:
            status = "BLOCKED"
            reason = f"http_{resp.status_code}"
        return {
            "status": status,
            "reason": reason,
            "provider": ALLOWED_PROVIDER,
            "model": ALLOWED_MODEL,
            "http_status": resp.status_code,
            "elapsed_ms": elapsed_ms,
            "usage": usage,
            "rate_limit_headers": rl_headers,
            "tier_hint": tier_hint,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "status": "BLOCKED",
            "reason": "network_or_tls_error",
            "detail": sanitize_error_message(str(exc), secrets=(secret_val,)),
            "rate_limit_headers": {},
            "tier_hint": "unknown_headers_absent",
        }
    finally:
        if owns_client:
            await client.aclose()


def check_workspace_inputs(workspace_root: Path) -> dict[str, Any]:
    """Inventory hackathon inputs, reports, and room.json provenance strictly inside workspace."""
    reports_dir = workspace_root / ".forgezero" / "reports"
    report_summaries: dict[str, Any] = {}
    if reports_dir.is_dir():
        for path in sorted(reports_dir.glob("*.json")):
            if path.name == "phase_a_preflight.json":
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                report_summaries[path.name] = {"status": "INVALID"}
                continue
            if not isinstance(data, dict):
                report_summaries[path.name] = {"status": "INVALID"}
                continue
            summary: dict[str, Any] = {}
            for key in _SAFE_REPORT_SUMMARY_KEYS:
                if key in data:
                    val = data[key]
                    if isinstance(val, str):
                        summary[key] = sanitize_error_message(val)[:160]
                    elif isinstance(val, (int, float, bool)) or val is None:
                        summary[key] = val
            checks = data.get("checks")
            if isinstance(checks, dict):
                base_chk = checks.get("base_image_digest")
                if isinstance(base_chk, dict) and isinstance(base_chk.get("dockerfile_from"), str):
                    summary["base_image_digest"] = base_chk["dockerfile_from"]
            report_summaries[path.name] = summary

    def _presence(rel: str, *, expect_dir: bool = False) -> str:
        p = workspace_root / rel
        if expect_dir:
            return "PRESENT" if p.is_dir() else "MISSING"
        return "PRESENT" if p.is_file() else "MISSING"

    inputs = {
        "harness_dir": _presence("harness", expect_dir=True),
        "stage_1_dir": _presence("stage-1", expect_dir=True),
        "stage_2_dir": _presence("stage-2", expect_dir=True),
        "stage_3_dir": _presence("stage-3", expect_dir=True),
        "stage_4_dir": _presence("stage-4", expect_dir=True),
        "LICENSE": _presence("LICENSE"),
        "README.md": _presence("README.md"),
        "FACTORY.md": _presence("FACTORY.md"),
        "mandates_dir": _presence("mandates", expect_dir=True),
        "submission_package_dir": _presence(".forgezero/submission_package", expect_dir=True),
        "submission_FACTORY.md": _presence(".forgezero/submission_package/FACTORY.md"),
        "submission_mandates_dir": _presence(
            ".forgezero/submission_package/mandates", expect_dir=True
        ),
    }

    room_files: list[dict[str, Any]] = []
    verified_desktop_export = False
    for search_base in (workspace_root, reports_dir):
        if not search_base.is_dir():
            continue
        pattern = "room.json" if search_base == workspace_root else "*room*.json"
        for candidate in sorted(search_base.glob(pattern)):
            try:
                data = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                room_files.append(
                    {
                        "path": candidate.relative_to(workspace_root).as_posix(),
                        "status": "INVALID",
                        "verified_desktop_export": False,
                    }
                )
                continue
            is_desktop = False
            source_decl = None
            if isinstance(data, dict):
                source_decl = data.get("source")
                is_desktop = data.get("band_desktop_export") is True
            if is_desktop:
                verified_desktop_export = True
            room_files.append(
                {
                    "path": candidate.relative_to(workspace_root).as_posix(),
                    "band_desktop_export": is_desktop,
                    "source": source_decl,
                    "run_id": data.get("run_id") if isinstance(data, dict) else None,
                }
            )

    return {
        "status": "WARN"
        if not verified_desktop_export or inputs["harness_dir"] == "MISSING"
        else "PASS",
        "inputs": inputs,
        "room_json_files": room_files,
        "has_verified_band_desktop_room_json": verified_desktop_export,
        "existing_reports": report_summaries,
    }


def compute_gate_verdicts(
    sections: Mapping[str, Mapping[str, Any]],
    *,
    live_flags: Mapping[str, bool],
) -> dict[str, Any]:
    """Compute deterministic GO/NO-GO verdicts for Phase B and Phase C."""
    local_st = str(sections.get("local_environment", {}).get("status", "UNKNOWN"))
    env_st = str(sections.get("env_hygiene", {}).get("status", "UNKNOWN"))
    docker_sec = sections.get("docker", {})
    docker_st = str(docker_sec.get("status", "SKIPPED"))
    band_sec = sections.get("band", {})
    band_st = str(band_sec.get("status", "SKIPPED"))
    groq_sec = sections.get("groq", {})
    groq_st = str(groq_sec.get("status", "SKIPPED"))

    statuses = [local_st, env_st]
    for key in ("docker", "band", "groq"):
        if live_flags.get(key):
            statuses.append(str(sections.get(key, {}).get("status", "SKIPPED")))

    if "FAIL" in statuses:
        overall = "FAIL"
    elif "BLOCKED" in statuses:
        overall = "BLOCKED"
    elif "WARN" in statuses or sections.get("mention_routing", {}).get("status") == "WARN":
        overall = "WARN"
    else:
        overall = "PASS"

    # Phase B (offline hardening, SAST, TPM pacer, @[[uuid]] routing fix) can proceed unless local
    # integrity itself failed.
    if local_st == "FAIL" or env_st == "FAIL":
        phase_b = "NO_GO"
    elif overall in {"WARN", "BLOCKED"}:
        phase_b = "GO_WITH_WARNINGS"
    else:
        phase_b = "GO"

    # Phase C (live rehearsal) strictly requires all live gates passing cleanly.
    keep_agents = [
        a
        for a in band_sec.get("identities", {}).get("agents", [])
        if a.get("classification") == "PRODUCTION_KEEP"
    ]
    all_three_auth = len(keep_agents) == 3 and all(
        a.get("authenticated") is True for a in keep_agents
    )
    no_room_contam = band_sec.get("rooms", {}).get("status") == "PASS" and not band_sec.get(
        "rooms", {}
    ).get("contaminated_rooms")
    docker_ok = docker_st in {"PASS", "WARN"} and docker_sec.get("image_present") is True
    band_ok = band_st in {"PASS", "WARN"} and all_three_auth and no_room_contam
    groq_ok = groq_st == "PASS"
    phase_c = "GO" if (docker_ok and band_ok and groq_ok) else "NO_GO"

    manual_actions = [
        (
            "USER ACTION REQUIRED: Confirm previously exposed BAND_USER_API_KEY was revoked "
            "and replaced in BAND and .env."
        ),
        (
            "Open BAND Desktop UI, confirm forgezero_atlas, forgezero_forge, and "
            "forgezero_sentinel appear cleanly in a room, and test exporting room.json directly."
        ),
        (
            "Manually delete/archive legacy duplicate agents (ATLAS, FORGE, SENTINEL) in BAND UI "
            "only after verifying referenced_locally: false."
        ),
        (
            "Decide Groq tier (stay on Free Plan vs Developer pay-as-you-go) based on actual "
            "x-ratelimit-limit-tokens header."
        ),
        (
            "Place official Exposure stage specs and harness/ directory inside workspace and "
            "confirm exact hackathon deadline timestamp on the event hub."
        ),
    ]
    if sections.get("env_hygiene", {}).get("utf8_bom"):
        manual_actions.append("Optional: re-save .env as UTF-8 without BOM.")
    if sections.get("env_hygiene", {}).get("user_env_shadow_names"):
        manual_actions.append(
            "Review Windows User env variables shadowing .env: "
            f"{sections['env_hygiene']['user_env_shadow_names']}."
        )

    return {
        "phase_a_automated_status": overall,
        "phase_b_readiness": phase_b,
        "phase_c_live_rehearsal_readiness": phase_c,
        "phase_c_gate_details": {
            "docker_ok": docker_ok,
            "three_keep_authenticated": all_three_auth,
            "rooms_uncontaminated": no_room_contam,
            "groq_probe_ok": groq_ok,
        },
        "manual_user_actions": manual_actions,
    }


def _assert_zero_echo(payload: str, known_secrets: Iterable[str] = ()) -> None:
    assert_no_raw_secrets(payload, known_secrets=known_secrets)
    for idx, pattern in enumerate(_EXTRA_ZERO_ECHO_PATTERNS):
        if pattern.search(payload):
            raise ArtifactSecurityError(
                f"Zero-echo guard blocked potential raw secret in report (extra_rule={idx})."
            )


def write_redacted_report(
    report: Mapping[str, Any],
    target_rel: str,
    workspace_root: Path,
    *,
    known_secrets: Iterable[str] = (),
) -> Path:
    """Atomically write JSON report inside workspace after zero-echo secret verification."""
    serialized = json.dumps(report, indent=2) + "\n"
    _assert_zero_echo(serialized, known_secrets=known_secrets)
    target = resolve_workspace_path(target_rel, workspace_root)
    _atomic_write_text(target, serialized, workspace_root)
    return target


def run_preflight(
    *,
    workspace_root: Path,
    dotenv_rel: str = ".env",
    prefer_dotenv: bool = False,
    check_docker: bool = False,
    check_band: bool = False,
    check_groq: bool = False,
    environ: Mapping[str, str] | None = None,
    user_env_keys_fn: Callable[[], list[str]] | None = None,
    docker_runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
    env_runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
    band_client_factory: Callable[[str, str], AsyncRestClient] | None = None,
    groq_http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Execute Phase A read-only pre-flight checks and return structured report."""
    local_env = check_local_environment(workspace_root, dotenv_rel=dotenv_rel, runner=env_runner)
    env_hygiene = check_env_hygiene(
        workspace_root,
        dotenv_rel=dotenv_rel,
        environ=environ,
        user_env_keys_fn=user_env_keys_fn,
    )
    mention_audit = audit_mention_routing(workspace_root)
    workspace_inputs = check_workspace_inputs(workspace_root)

    if check_docker:
        docker_res = check_docker_baseline(workspace_root, runner=docker_runner)
    else:
        docker_res = {"status": "SKIPPED", "reason": "pass --check-docker to run"}

    if check_band:
        band_res = asyncio.run(
            check_band_identities_and_rooms(
                workspace_root,
                dotenv_rel=dotenv_rel,
                prefer_dotenv=prefer_dotenv,
                client_factory=band_client_factory,
                environ=environ,
            )
        )
    else:
        band_res = {"status": "SKIPPED", "reason": "pass --check-band to run"}

    if check_groq:
        groq_res = asyncio.run(
            check_groq_tier(
                workspace_root,
                dotenv_rel=dotenv_rel,
                prefer_dotenv=prefer_dotenv,
                http_client=groq_http_client,
                environ=environ,
            )
        )
    else:
        groq_res = {"status": "SKIPPED", "reason": "pass --check-groq to run"}

    sections = {
        "local_environment": local_env,
        "env_hygiene": env_hygiene,
        "mention_routing": mention_audit,
        "docker": docker_res,
        "band": band_res,
        "groq": groq_res,
        "workspace_inputs": workspace_inputs,
    }
    verdicts = compute_gate_verdicts(
        sections,
        live_flags={"docker": check_docker, "band": check_band, "groq": check_groq},
    )
    return {
        "phase": "PHASE_A",
        "tool": "preflight_phase_a",
        "generated_at": datetime.now(UTC).isoformat(),
        "read_only": True,
        "inference_lock": {
            "provider": ALLOWED_PROVIDER,
            "model": ALLOWED_MODEL,
            "api_base_url": ALLOWED_API_ORIGIN,
        },
        "allow_execution_default_false": SandboxPolicy().allow_execution is False,
        "sections": sections,
        "verdicts": verdicts,
    }


def _collect_active_secrets(workspace_root: Path, dotenv_rel: str) -> tuple[str, ...]:
    secrets: list[str] = []
    for k in ("GROQ_API_KEY", "BAND_USER_API_KEY"):
        val = os.environ.get(k)
        if val:
            secrets.append(val.strip())
    try:
        dotenv_vals = read_dotenv_filtered(
            workspace_root / dotenv_rel,
            workspace_root,
            allowed_keys=("GROQ_API_KEY", "BAND_USER_API_KEY"),
        )
        for val in dotenv_vals.values():
            if val:
                secrets.append(val.strip())
    except EnvParseError:
        pass
    return tuple(s for s in secrets if len(s) >= 8)


def main() -> int:
    parser = argparse.ArgumentParser(description="ForgeZero Phase A read-only pre-flight gate.")
    parser.add_argument("--dotenv", default=".env")
    parser.add_argument("--prefer-dotenv", action="store_true")
    parser.add_argument("--check-docker", action="store_true")
    parser.add_argument("--check-band", action="store_true")
    parser.add_argument("--check-groq", action="store_true")
    parser.add_argument("--check-all-live", action="store_true")
    parser.add_argument("--write-report", default=None)
    parser.add_argument("--print-manual-checklist", action="store_true")
    args = parser.parse_args()

    check_docker = args.check_docker or args.check_all_live
    check_band = args.check_band or args.check_all_live
    check_groq = args.check_groq or args.check_all_live
    root = Path.cwd().resolve()

    report = run_preflight(
        workspace_root=root,
        dotenv_rel=args.dotenv,
        prefer_dotenv=args.prefer_dotenv,
        check_docker=check_docker,
        check_band=check_band,
        check_groq=check_groq,
    )
    active_secrets = _collect_active_secrets(root, args.dotenv)
    serialized = json.dumps(report, indent=2)
    _assert_zero_echo(serialized, known_secrets=active_secrets)

    if args.write_report:
        write_redacted_report(report, args.write_report, root, known_secrets=active_secrets)

    print(serialized)
    if args.print_manual_checklist:
        print("\n--- MANUAL USER ACTION CHECKLIST ---")
        for idx, item in enumerate(report["verdicts"]["manual_user_actions"], 1):
            print(f"{idx}. {item}")

    overall = report["verdicts"]["phase_a_automated_status"]
    if overall == "FAIL":
        return 1
    if overall == "BLOCKED" and (check_docker or check_band or check_groq):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
