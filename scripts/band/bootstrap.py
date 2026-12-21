"""Safe BAND agent discovery, registration, and reconciliation CLI (Phase 3)."""

import argparse
import asyncio
import json
import sys
from dataclasses import asdict
from pathlib import Path

from forgezero.band import (
    AgentProvisioningStatus,
    BandError,
    BandProvisioner,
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


async def _run(
    mode: str,
    dotenv_path: str | None,
    *,
    prefer_dotenv: bool,
    sender_name: str | None,
    responder_name: str | None,
) -> int:
    root = Path.cwd().resolve()
    config = load_band_config(
        dotenv_path=Path(dotenv_path) if dotenv_path else None,
        workspace_root=root,
        require_user_key=True,
        prefer_dotenv=prefer_dotenv,
    )
    eff_sender = sender_name or config.sender_name
    eff_responder = responder_name or config.responder_name
    store = CredentialStore(root)
    provisioner = BandProvisioner(config, store)
    names = (eff_sender, eff_responder)

    if mode in ("dry-run", "status"):
        statuses = await provisioner.discover_agents(names, verify_auth=True)
    elif mode == "register":
        statuses = [
            await provisioner.register_agent(
                eff_sender,
                "ForgeZero Phase 3 diagnostic sender",
                dry_run=False,
            ),
            await provisioner.register_agent(
                eff_responder,
                "ForgeZero Phase 3 diagnostic Groq-backed responder",
                dry_run=False,
            ),
        ]
    else:
        raise ValueError(f"Unsupported mode: {mode}")

    registry_meta = store.load_registry_metadata()
    payload = {
        "mode": mode,
        "rest_url": config.rest_url,
        "agents": [
            {
                **asdict(s),
                "state": s.state.value,
                "cli_status": _map_cli_status(s),
                "local_registry_present": s.agent_name in registry_meta,
            }
            for s in statuses
        ],
    }
    print(json.dumps(payload, indent=2))
    return 0


def main() -> int:
    """CLI entry point for BAND provisioning."""
    parser = argparse.ArgumentParser(description="ForgeZero BAND diagnostic provisioning.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true", help="Discover status without mutating.")
    group.add_argument("--status", action="store_true", help="Discover and verify agent status.")
    group.add_argument(
        "--register",
        action="store_true",
        help="Explicitly register missing diagnostic agents.",
    )
    parser.add_argument("--dotenv", default=".env", help="Workspace-local .env file.")
    parser.add_argument(
        "--prefer-dotenv",
        action="store_true",
        help="Explicitly allow .env values to override process environment variables.",
    )
    parser.add_argument("--sender-name", default=None, help="Override diagnostic sender name.")
    parser.add_argument(
        "--responder-name", default=None, help="Override diagnostic responder name."
    )
    args = parser.parse_args()

    mode = "register" if args.register else ("status" if args.status else "dry-run")
    try:
        return asyncio.run(
            _run(
                mode,
                args.dotenv,
                prefer_dotenv=args.prefer_dotenv,
                sender_name=args.sender_name,
                responder_name=args.responder_name,
            )
        )
    except BandError as exc:
        print(json.dumps({"error": type(exc).__name__, "detail": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
