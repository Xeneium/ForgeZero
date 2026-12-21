"""Safe provisioning and status CLI for ForgeZero's 3-agent production team."""

import argparse
import asyncio
import json
import sys
from dataclasses import asdict
from pathlib import Path

from forgezero.agents import (
    AgentRole,
    TeamProvisioner,
    default_team_specs,
)
from forgezero.band import (
    AgentProvisioningStatus,
    BandError,
    CredentialStore,
    RegistrationState,
    load_band_config,
)


def _map_cli_status(status: AgentProvisioningStatus) -> str:
    if status.state == RegistrationState.AUTHENTICATED:
        return "READY"
    if status.state == RegistrationState.MISSING:
        return "MISSING_REMOTE"
    if status.state == RegistrationState.RECONCILIATION_REQUIRED:
        if "Duplicate remote" in status.message:
            return "DUPLICATE_REMOTE_NAME"
        if "authentication failed" in status.message.lower():
            return "AUTH_FAILED"
        return "RECONCILIATION_REQUIRED"
    return status.state.value


def run_bootstrap(
    *,
    mode: str,
    confirm_production_agents: bool,
    ensure_room: bool,
    atlas_name: str,
    forge_name: str,
    sentinel_name: str,
    room_name: str,
    dotenv_path: str | None,
    prefer_dotenv: bool,
    project_root: Path,
) -> dict[str, object]:
    """Execute dry-run, status, or gated production registration."""
    band_cfg = load_band_config(
        dotenv_path=Path(dotenv_path) if dotenv_path else None,
        workspace_root=project_root,
        require_user_key=True,
        prefer_dotenv=prefer_dotenv,
    )
    diag_names = {band_cfg.sender_name, band_cfg.responder_name}
    if {atlas_name, forge_name, sentinel_name} & diag_names:
        raise BandError(
            "Production agent names must not collide with Phase 3 diagnostic probe names."
        )

    specs = default_team_specs(
        atlas_name=atlas_name,
        forge_name=forge_name,
        sentinel_name=sentinel_name,
    )
    store = CredentialStore(project_root)
    provisioner = TeamProvisioner(band_cfg, store, specs)

    async def _exec() -> dict[str, object]:
        if mode in ("dry-run", "status"):
            by_role, total_remote = await provisioner.status()
            room_id: str | None = None
            try:
                room_id = await provisioner.ensure_factory_room(
                    room_name=room_name, allow_create=False
                )
            except BandError:
                room_id = None
        elif mode == "register":
            if not confirm_production_agents:
                raise BandError("Refusing --register without --confirm-production-agents.")
            by_role = await provisioner.register_missing(
                confirm_production_agents=True,
            )
            _, total_remote = await provisioner.status()
            room_id = None
            if ensure_room:
                room_id = await provisioner.ensure_factory_room(
                    room_name=room_name, allow_create=True
                )
        else:
            raise ValueError(f"Unsupported mode: {mode}")

        reg_meta = store.load_registry_metadata()
        return {
            "phase": "PHASE_4",
            "mode": mode,
            "rest_url": band_cfg.rest_url,
            "room_name": room_name,
            "room_id": room_id,
            "total_remote_agents": total_remote,
            "roles": {
                role.value: {
                    **asdict(by_role[role]),
                    "state": by_role[role].state.value,
                    "cli_status": _map_cli_status(by_role[role]),
                    "local_registry_present": specs[role].agent_name in reg_meta,
                }
                for role in AgentRole
            },
        }

    return asyncio.run(_exec())


def main() -> int:
    """CLI entry point for production team provisioning."""
    parser = argparse.ArgumentParser(description="ForgeZero Phase 4 production team bootstrap.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true", help="Read-only preflight (default).")
    group.add_argument("--status", action="store_true", help="Read-only discovery and status.")
    group.add_argument(
        "--register", action="store_true", help="Register missing production agents."
    )
    parser.add_argument(
        "--confirm-production-agents",
        action="store_true",
        help="Explicit authorization required for --register or --ensure-room.",
    )
    parser.add_argument("--ensure-room", action="store_true")
    parser.add_argument("--atlas-name", default="forgezero_atlas")
    parser.add_argument("--forge-name", default="forgezero_forge")
    parser.add_argument("--sentinel-name", default="forgezero_sentinel")
    parser.add_argument("--room-name", default="ForgeZero Factory")
    parser.add_argument("--dotenv", default=".env")
    parser.add_argument("--prefer-dotenv", action="store_true")
    args = parser.parse_args()

    mode = "register" if args.register else ("status" if args.status else "dry-run")
    root = Path.cwd().resolve()
    try:
        payload = run_bootstrap(
            mode=mode,
            confirm_production_agents=args.confirm_production_agents,
            ensure_room=args.ensure_room,
            atlas_name=args.atlas_name,
            forge_name=args.forge_name,
            sentinel_name=args.sentinel_name,
            room_name=args.room_name,
            dotenv_path=args.dotenv,
            prefer_dotenv=args.prefer_dotenv,
            project_root=root,
        )
        print(json.dumps(payload, indent=2))
        return 0
    except (BandError, ValueError) as exc:
        print(json.dumps({"error": type(exc).__name__, "detail": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
