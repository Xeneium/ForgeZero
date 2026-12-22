"""Fail-closed, allowlisted BAND agent cleanup CLI for Phase 10."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import tempfile
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from band.client.rest import AsyncRestClient

from forgezero.band.config import load_band_config
from forgezero.band.errors import sanitize_band_error
from forgezero.band.provisioning import (
    _close_rest_sync_or_async,
    _extract_agent_list,
    _get_field,
)
from forgezero.env import EnvParseError, read_dotenv_filtered
from forgezero.paths import resolve_workspace_path
from forgezero.rehearsal.artifacts import _atomic_write_text, assert_no_raw_secrets

PROTECTED_NAMES: frozenset[str] = frozenset(
    {"forgezero_atlas", "forgezero_forge", "forgezero_sentinel"}
)
PROTECTED_UUIDS: frozenset[str] = frozenset(
    {
        "058108d8-1835-4069-90f9-f7a70c25d429",  # forgezero_atlas
        "a23366c9-1134-4fef-a2e9-34601e17f681",  # forgezero_forge
        "5f6f36e1-23b9-4005-815c-68504ec1ed2a",  # forgezero_sentinel
    }
)
ALLOWED_DELETE_NAMES: frozenset[str] = frozenset(
    {
        "ATLAS",
        "FORGE",
        "SENTINEL",
        "forgezero_probe_sender",
        "forgezero_probe_responder",
    }
)
PROBE_NAMES: frozenset[str] = frozenset({"forgezero_probe_sender", "forgezero_probe_responder"})
PRODUCTION_OR_REHEARSAL_ROOMS: dict[str, str] = {
    "9fc4990c-1d34-4847-ba8f-249d4e820af8": "ForgeZero Factory",
    "d604b721-4065-437b-88bb-3945b10a9f16": "ForgeZero Rehearsal",
}


class CleanupSafetyError(RuntimeError):
    """Raised when an operation attempts to touch a protected production identity."""


def _load_registry_entries(workspace_root: Path) -> tuple[dict[str, Any], dict[str, str]]:
    """Read non-secret agent names and UUIDs from .forgezero/band/registry.json."""
    reg_path = resolve_workspace_path(".forgezero/band/registry.json", workspace_root)
    if not reg_path.is_file():
        return {}, {}
    data = json.loads(reg_path.read_text(encoding="utf-8"))
    agents_map = data.get("agents", data) if isinstance(data, dict) else {}
    ids: dict[str, str] = {}
    if isinstance(agents_map, dict):
        for name, entry in agents_map.items():
            if isinstance(entry, dict) and entry.get("agent_id"):
                ids[str(name)] = str(entry["agent_id"])
            elif isinstance(entry, str):
                ids[str(name)] = entry
    return data if isinstance(data, dict) else {}, ids


def _effective_protected_uuids(registry_ids: dict[str, str]) -> set[str]:
    protected = set(PROTECTED_UUIDS)
    for name in PROTECTED_NAMES:
        if name in registry_ids:
            protected.add(registry_ids[name])
    return protected


def _first_field(obj: Any, *names: str) -> Any:
    for field in names:
        val = _get_field(obj, field)
        if val is not None:
            return val
    return None


def _normalize_agent_record(raw: Any) -> dict[str, str | None]:
    return {
        "agent_id": str(_first_field(raw, "id", "agent_id") or "").strip(),
        "name": str(_first_field(raw, "name", "display_name") or "").strip(),
        "handle": (
            str(h).strip() if (h := _first_field(raw, "handle", "slug", "username")) else None
        ),
    }


def classify_cleanup_targets(
    remote_agents: Iterable[dict[str, str | None]],
    registry_ids: dict[str, str],
    *,
    room_participants: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """Fail-closed classification separating 3 protected seats from 5 allowlisted targets."""
    protected_uuids = _effective_protected_uuids(registry_ids)
    protected: list[dict[str, Any]] = []
    delete_targets: list[dict[str, Any]] = []
    skipped_unknown: list[dict[str, Any]] = []
    contamination_warnings: list[str] = []

    rooms_map = room_participants or {}
    for agent in remote_agents:
        agent_id = (agent.get("agent_id") or "").strip()
        name = (agent.get("name") or "").strip()
        handle = agent.get("handle")
        if name in PROTECTED_NAMES or agent_id in protected_uuids:
            protected.append(
                {
                    "name": name,
                    "handle": handle,
                    "agent_id": agent_id,
                    "status": "PROTECTED",
                }
            )
            continue

        if name in ALLOWED_DELETE_NAMES:
            in_prod_rooms = [
                room_label
                for room_id, room_label in PRODUCTION_OR_REHEARSAL_ROOMS.items()
                if agent_id in rooms_map.get(room_id, [])
            ]
            if in_prod_rooms:
                contamination_warnings.append(f"{name} ({agent_id}) is present in {in_prod_rooms}")
            delete_targets.append(
                {
                    "name": name,
                    "handle": handle,
                    "agent_id": agent_id,
                    "in_production_rooms": in_prod_rooms,
                    "status": "ALLOWLISTED_DELETE_TARGET",
                }
            )
            continue

        skipped_unknown.append(
            {
                "name": name,
                "handle": handle,
                "agent_id": agent_id,
                "status": "SKIPPED_UNKNOWN",
            }
        )

    return {
        "protected_agents": protected,
        "delete_targets": delete_targets,
        "skipped_unknown": skipped_unknown,
        "contamination_warnings": contamination_warnings,
    }


def _assert_safe_to_delete(
    target: dict[str, Any],
    protected_uuids: set[str],
) -> None:
    agent_id = str(target.get("agent_id") or "").strip()
    name = str(target.get("name") or "").strip()
    if not agent_id:
        raise CleanupSafetyError(f"Refusing to delete target with empty agent_id ({name!r}).")
    if name in PROTECTED_NAMES or agent_id in protected_uuids:
        raise CleanupSafetyError(
            f"HARD BLOCK: Attempted to delete protected production agent {name!r} ({agent_id})."
        )
    if name not in ALLOWED_DELETE_NAMES:
        raise CleanupSafetyError(
            f"HARD BLOCK: Agent {name!r} ({agent_id}) is not on ALLOWED_DELETE_NAMES."
        )


def prune_local_probe_credentials(workspace_root: Path, *, dry_run: bool = True) -> dict[str, Any]:
    """Remove only Phase 3 diagnostic probe entries/files from .forgezero/band/."""
    root = workspace_root.resolve(strict=True)
    reg_path = resolve_workspace_path(".forgezero/band/registry.json", root)
    secrets_dir = resolve_workspace_path(".forgezero/band/secrets", root)
    removed_registry: list[str] = []
    removed_secret_files: list[str] = []

    if reg_path.is_file():
        data = json.loads(reg_path.read_text(encoding="utf-8"))
        agents_map = (
            data.get("agents")
            if isinstance(data, dict) and isinstance(data.get("agents"), dict)
            else (data if isinstance(data, dict) else None)
        )
        if isinstance(agents_map, dict):
            for name in sorted(PROBE_NAMES):
                if name in agents_map:
                    removed_registry.append(name)
                    if not dry_run:
                        del agents_map[name]
            if removed_registry and not dry_run:
                fd, tmp_name = tempfile.mkstemp(
                    prefix=".registry.", suffix=".tmp", dir=str(reg_path.parent)
                )
                tmp_path = Path(tmp_name)
                try:
                    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                        json.dump(data, handle, indent=2)
                        handle.write("\n")
                        handle.flush()
                        os.fsync(handle.fileno())
                    os.replace(tmp_path, reg_path)
                except Exception:
                    tmp_path.unlink(missing_ok=True)
                    raise

    if secrets_dir.is_dir():
        for name in sorted(PROBE_NAMES):
            candidate = resolve_workspace_path(f"{name}.secret.json", secrets_dir)
            if candidate.is_file():
                removed_secret_files.append(candidate.name)
                if not dry_run:
                    candidate.unlink()

    return {
        "dry_run": dry_run,
        "removed_registry_entries": removed_registry,
        "removed_secret_files": removed_secret_files,
    }


def _extract_participant_ids(resp: Any) -> list[str]:
    data = getattr(resp, "data", None) or resp
    items = (
        data
        if isinstance(data, list)
        else (
            getattr(data, "items", None)
            or getattr(data, "participants", None)
            or (data.get("items") if isinstance(data, dict) else None)
            or (data.get("participants") if isinstance(data, dict) else None)
            or []
        )
    )
    ids: list[str] = []
    for item in items:
        pid = _first_field(item, "agent_id", "participant_id", "id")
        if pid:
            ids.append(str(pid).strip())
    return ids


async def _list_all_remote_agents(client: Any) -> list[dict[str, str | None]]:
    resp = await client.human_api_agents.list_my_agents(limit=100)
    return [_normalize_agent_record(a) for a in _extract_agent_list(resp)]


async def _fetch_prod_room_participants(client: Any) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for room_id in PRODUCTION_OR_REHEARSAL_ROOMS:
        try:
            resp = await client.human_api_participants.list_my_chat_participants(room_id)
            result[room_id] = _extract_participant_ids(resp)
        except Exception:  # noqa: BLE001
            result[room_id] = []
    return result


def _extract_http_status(exc: Exception) -> int | None:
    code = getattr(exc, "status_code", None)
    if isinstance(code, int):
        return code
    return None


async def execute_cleanup(
    *,
    workspace_root: Path,
    client: Any,
    confirm_delete: bool = False,
    force_delete: bool = False,
    prune_local_probes: bool = False,
    known_secrets: Iterable[str] = (),
) -> dict[str, Any]:
    """Run dry-run or live allowlisted cleanup against *client*."""
    secrets_tuple = tuple(s for s in known_secrets if s and len(s) >= 6)
    _, registry_ids = _load_registry_entries(workspace_root)
    protected_uuids = _effective_protected_uuids(registry_ids)

    remote_before = await _list_all_remote_agents(client)
    room_participants = await _fetch_prod_room_participants(client)
    classification = classify_cleanup_targets(
        remote_before,
        registry_ids,
        room_participants=room_participants,
    )

    deleted: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    if confirm_delete:
        for target in classification["delete_targets"]:
            _assert_safe_to_delete(target, protected_uuids)
            agent_id = str(target["agent_id"])
            name = str(target["name"])
            try:
                await client.human_api_agents.delete_my_agent(
                    id=agent_id,
                    force=True if force_delete else None,
                )
                deleted.append(
                    {
                        "name": name,
                        "agent_id": agent_id,
                        "force": bool(force_delete),
                        "status": "DELETED",
                    }
                )
            except Exception as exc:  # noqa: BLE001
                status_code = _extract_http_status(exc)
                safe_err = sanitize_band_error(str(exc), secrets=secrets_tuple)[:240]
                entry: dict[str, Any] = {
                    "name": name,
                    "agent_id": agent_id,
                    "http_status": status_code,
                    "status": (
                        "FAILED_HTTP_422_HAS_HISTORY"
                        if status_code == 422 and not force_delete
                        else "FAILED"
                    ),
                    "error": safe_err,
                }
                failed.append(entry)

    remote_after = await _list_all_remote_agents(client) if confirm_delete else remote_before
    prune_result = (
        prune_local_probe_credentials(workspace_root, dry_run=not confirm_delete)
        if prune_local_probes
        else {
            "dry_run": not confirm_delete,
            "removed_registry_entries": [],
            "removed_secret_files": [],
        }
    )

    protected_after = [
        a for a in remote_after if a["name"] in PROTECTED_NAMES or a["agent_id"] in protected_uuids
    ]
    return {
        "phase": "PHASE_10",
        "tool": "cleanup_agents",
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": "confirm_delete" if confirm_delete else "dry_run",
        "force_delete": bool(force_delete),
        "total_remote_before": len(remote_before),
        "total_remote_agents": len(remote_after),
        "protected_after_count": len(protected_after),
        "protected_agents": classification["protected_agents"],
        "delete_targets": classification["delete_targets"],
        "skipped_unknown": classification["skipped_unknown"],
        "contamination_warnings": classification["contamination_warnings"],
        "deleted_agents": deleted,
        "failed_deletes": failed,
        "pruned_local_probes": prune_result,
        "only_three_canonical_remain": (len(remote_after) == 3 and len(protected_after) == 3),
    }


def _collect_secrets(workspace_root: Path, dotenv_rel: str) -> tuple[str, ...]:
    vals: list[str] = []
    if v := os.environ.get("BAND_USER_API_KEY"):
        vals.append(v.strip())
    if v := os.environ.get("GROQ_API_KEY"):
        vals.append(v.strip())
    try:
        loaded = read_dotenv_filtered(
            workspace_root / dotenv_rel,
            workspace_root,
            allowed_keys=("BAND_USER_API_KEY", "GROQ_API_KEY"),
        )
        for v in loaded.values():
            if v:
                vals.append(v.strip())
    except EnvParseError:
        pass
    return tuple(s for s in vals if len(s) >= 8)


def main(
    argv: list[str] | None = None,
    *,
    client_factory: Callable[[str, str], Any] | None = None,
) -> int:
    parser = argparse.ArgumentParser(
        description="Fail-closed, allowlisted BAND agent cleanup CLI (dry-run by default)."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Inspect only (default).")
    mode.add_argument(
        "--confirm-delete",
        action="store_true",
        help="Delete ONLY the 5 explicitly allowlisted unwanted agents.",
    )
    parser.add_argument(
        "--force-delete",
        action="store_true",
        help="Pass force=true to delete_my_agent when execution history triggers HTTP 422.",
    )
    parser.add_argument(
        "--prune-local-probes",
        action="store_true",
        help="Remove only probe entries/secret files under .forgezero/band/.",
    )
    parser.add_argument("--dotenv", default=".env")
    parser.add_argument("--prefer-dotenv", action="store_true")
    parser.add_argument("--write-report", default=None)
    args = parser.parse_args(argv)

    root = Path.cwd().resolve()
    dotenv_path = resolve_workspace_path(args.dotenv, root)
    cfg = load_band_config(
        os.environ,
        dotenv_path=dotenv_path if dotenv_path.is_file() else None,
        workspace_root=root,
        require_user_key=True,
        prefer_dotenv=args.prefer_dotenv,
    )
    if cfg.user_api_key is None:
        raise RuntimeError("Missing required BAND_USER_API_KEY.")
    active_secrets = _collect_secrets(root, args.dotenv)

    async def _run() -> dict[str, Any]:
        factory = client_factory or (
            lambda api_key, base_url: AsyncRestClient(api_key=api_key, base_url=base_url)
        )
        client = factory(cfg.user_api_key.get_secret_value(), cfg.rest_url)  # type: ignore[union-attr]
        try:
            return await execute_cleanup(
                workspace_root=root,
                client=client,
                confirm_delete=args.confirm_delete,
                force_delete=args.force_delete,
                prune_local_probes=args.prune_local_probes,
                known_secrets=active_secrets,
            )
        finally:
            await _close_rest_sync_or_async(client)

    report = asyncio.run(_run())
    serialized = json.dumps(report, indent=2) + "\n"
    assert_no_raw_secrets(serialized, known_secrets=active_secrets)
    if args.write_report:
        out_path = resolve_workspace_path(args.write_report, root)
        _atomic_write_text(out_path, serialized, root)
    print(serialized, end="")
    if args.confirm_delete and report["failed_deletes"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
