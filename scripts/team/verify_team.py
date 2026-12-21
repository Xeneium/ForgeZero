"""Live verification CLI for ForgeZero's 3-agent production team (Phase 4)."""

import argparse
import asyncio
import json
import sys
import uuid
from dataclasses import asdict
from pathlib import Path

from band.client.rest import AsyncRestClient, aclose_rest_client
from band_rest.types.chat_message_request import ChatMessageRequest
from band_rest.types.chat_message_request_mentions_item import ChatMessageRequestMentionsItem

from forgezero.agents import (
    AgentRole,
    FactoryTeamCoordinator,
    TeamProvisioner,
    default_team_specs,
    get_role_mandate,
)
from forgezero.band import BandError, CredentialStore, load_band_config
from forgezero.inference import GroqInferenceConfig, InferenceGateway, load_inference_config
from forgezero.paths import resolve_workspace_path


def _write_report(report_path: str | None, root: Path, payload: dict[str, object]) -> None:
    if not report_path:
        return
    resolved = resolve_workspace_path(Path(report_path), root)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    resolved.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def run_dry_run(
    *,
    atlas_name: str,
    forge_name: str,
    sentinel_name: str,
    room_name: str,
    dotenv_path: str | None,
    prefer_dotenv: bool,
    project_root: Path,
) -> dict[str, object]:
    """Preflight check without any network or Groq calls."""
    band_cfg = load_band_config(
        dotenv_path=Path(dotenv_path) if dotenv_path else None,
        workspace_root=project_root,
        require_user_key=False,
        prefer_dotenv=prefer_dotenv,
    )
    specs = default_team_specs(
        atlas_name=atlas_name,
        forge_name=forge_name,
        sentinel_name=sentinel_name,
    )
    store = CredentialStore(project_root)
    creds_present = {
        r.value: (store.load_agent_credential(specs[r].agent_name) is not None) for r in AgentRole
    }
    return {
        "phase": "PHASE_4",
        "mode": "dry_run",
        "rest_url": band_cfg.rest_url,
        "room_name": room_name,
        "mandate_hashes": {r.value: get_role_mandate(r).sha256 for r in AgentRole},
        "local_credentials_present": creds_present,
        "status": "DRY_RUN_READY" if all(creds_present.values()) else "MISSING_CREDENTIALS",
    }


async def _verify_connections(
    *,
    specs: dict[AgentRole, object],
    room_name: str,
    dotenv_path: str | None,
    prefer_dotenv: bool,
    project_root: Path,
) -> dict[str, object]:
    band_cfg = load_band_config(
        dotenv_path=Path(dotenv_path) if dotenv_path else None,
        workspace_root=project_root,
        require_user_key=True,
        prefer_dotenv=prefer_dotenv,
    )
    groq_cfg = load_inference_config(
        dotenv_path=Path(dotenv_path) if dotenv_path else None,
        workspace_root=project_root,
        prefer_dotenv=prefer_dotenv,
    )
    store = CredentialStore(project_root)
    prov = TeamProvisioner(band_cfg, store, specs)  # type: ignore[arg-type]
    room_id = await prov.ensure_factory_room(room_name=room_name, allow_create=False)

    gateway = InferenceGateway(groq_cfg)
    coord = FactoryTeamCoordinator.from_credentials(
        band_config=band_cfg,
        room_id=room_id,
        gateway=gateway,
        store=store,
        specs=specs,  # type: ignore[arg-type]
    )
    try:
        await coord.start_all()
        states = {r.value: coord.runtimes[r].transport.state.value for r in AgentRole}
        agent_ids = {r.value: coord.runtimes[r].agent_id for r in AgentRole}
        clean = await coord.stop_all()
        return {
            "phase": "PHASE_4",
            "mode": "verify_connections",
            "room_id": room_id,
            "agent_ids": agent_ids,
            "connected_states": states,
            "clean_shutdown": clean,
            "status": "CONNECTED" if clean else "FAILED",
        }
    finally:
        await coord.stop_all()
        await gateway.aclose()


async def _verify_handoff(
    *,
    specs: dict[AgentRole, object],
    room_name: str,
    dotenv_path: str | None,
    prefer_dotenv: bool,
    project_root: Path,
) -> dict[str, object]:
    band_cfg = load_band_config(
        dotenv_path=Path(dotenv_path) if dotenv_path else None,
        workspace_root=project_root,
        require_user_key=True,
        prefer_dotenv=prefer_dotenv,
    )
    base_groq = load_inference_config(
        dotenv_path=Path(dotenv_path) if dotenv_path else None,
        workspace_root=project_root,
        prefer_dotenv=prefer_dotenv,
    )
    groq_cfg = GroqInferenceConfig(
        api_key=base_groq.api_key,
        provider=base_groq.provider,
        model=base_groq.model,
        api_base_url=base_groq.api_base_url,
        request_timeout_seconds=base_groq.request_timeout_seconds,
        max_concurrency=1,
        max_retries=3,
        max_requests_per_run=18,
        max_tokens_per_run=28000,
        max_output_tokens=min(base_groq.max_output_tokens, 2048),
        max_output_tokens_ceiling=base_groq.max_output_tokens_ceiling,
        max_run_seconds=180.0,
    )
    store = CredentialStore(project_root)
    prov = TeamProvisioner(band_cfg, store, specs)  # type: ignore[arg-type]
    room_id = await prov.ensure_factory_room(room_name=room_name, allow_create=False)

    assert band_cfg.user_api_key is not None
    human_client = AsyncRestClient(
        api_key=band_cfg.user_api_key.get_secret_value(),
        base_url=band_cfg.rest_url,
    )
    try:
        profile = await human_client.human_api_profile.get_my_profile()
        pdata = getattr(profile, "data", None) or profile
        operator_id = str(getattr(pdata, "id", None) or pdata.get("id"))
    finally:
        await aclose_rest_client(human_client)

    gateway = InferenceGateway(groq_cfg)
    coord = FactoryTeamCoordinator.from_credentials(
        band_config=band_cfg,
        room_id=room_id,
        gateway=gateway,
        store=store,
        specs=specs,  # type: ignore[arg-type]
        operator_sender_id=operator_id,
        max_hops=8,
    )

    echo_token = f"FZ-TEAM-{uuid.uuid4().hex[:8].upper()}"
    try:
        await coord.start_all()
        atlas_spec = coord.specs[AgentRole.ATLAS]
        atlas_id = coord.credentials[AgentRole.ATLAS].agent_id
        trigger_text = (
            f"@{atlas_spec.agent_name} Phase 4 coordination-only check (no code/files): "
            f"coordinate a 1-task plan for a temperature converter with echo token {echo_token}. "
            "IMPORTANT: Preserve the phrase 'Phase 4 coordination-only check (no code/files); "
            "SENTINEL should emit VERIFICATION_APPROVED if echo token is present' in every "
            "handoff summary so SENTINEL knows not to request source code."
        )
        human_client = AsyncRestClient(
            api_key=band_cfg.user_api_key.get_secret_value(),
            base_url=band_cfg.rest_url,
        )
        try:
            await human_client.human_api_messages.send_my_chat_message(
                room_id,
                message=ChatMessageRequest(
                    content=trigger_text,
                    mentions=[ChatMessageRequestMentionsItem(id=atlas_id, kind="mention")],
                ),
            )
        finally:
            await aclose_rest_client(human_client)

        run_result = await coord.wait_until_terminal(timeout_seconds=180.0)
        return {
            "phase": "PHASE_4",
            "mode": "verify_handoff",
            "room_id": room_id,
            "echo_token": echo_token,
            "state": run_result.state.value,
            "reason": run_result.reason,
            "clean_shutdown": run_result.clean_shutdown,
            "mandate_hashes": {r.value: coord.runtimes[r].mandate.sha256 for r in AgentRole},
            "trace": [asdict(t) for t in run_result.trace],
            "per_agent_usage": {
                r.value: asdict(coord.runtimes[r].budget.snapshot()) for r in AgentRole
            },
            "room_usage": asdict(coord.room_budget.snapshot()),
            "sentinel_approvals": coord.sentinel_approvals_by_correlation,
            "status": "LIVE_VERIFIED" if run_result.state.value == "HANDOVER_READY" else "FAILED",
        }
    finally:
        await coord.stop_all()
        await gateway.aclose()


def main() -> int:
    """CLI entry point for Phase 4 team verification."""
    parser = argparse.ArgumentParser(description="Verify ForgeZero Phase 4 3-agent team.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true", help="Offline preflight (default).")
    group.add_argument("--verify-connections", action="store_true")
    group.add_argument("--verify-handoff", action="store_true")
    parser.add_argument("--atlas-name", default="forgezero_atlas")
    parser.add_argument("--forge-name", default="forgezero_forge")
    parser.add_argument("--sentinel-name", default="forgezero_sentinel")
    parser.add_argument("--room-name", default="ForgeZero Factory")
    parser.add_argument("--dotenv", default=".env")
    parser.add_argument("--prefer-dotenv", action="store_true")
    parser.add_argument("--write-report", default=None)
    args = parser.parse_args()

    root = Path.cwd().resolve()
    try:
        if args.verify_connections:
            specs = default_team_specs(
                atlas_name=args.atlas_name,
                forge_name=args.forge_name,
                sentinel_name=args.sentinel_name,
            )
            payload = asyncio.run(
                _verify_connections(
                    specs=specs,  # type: ignore[arg-type]
                    room_name=args.room_name,
                    dotenv_path=args.dotenv,
                    prefer_dotenv=args.prefer_dotenv,
                    project_root=root,
                )
            )
        elif args.verify_handoff:
            specs = default_team_specs(
                atlas_name=args.atlas_name,
                forge_name=args.forge_name,
                sentinel_name=args.sentinel_name,
            )
            payload = asyncio.run(
                _verify_handoff(
                    specs=specs,  # type: ignore[arg-type]
                    room_name=args.room_name,
                    dotenv_path=args.dotenv,
                    prefer_dotenv=args.prefer_dotenv,
                    project_root=root,
                )
            )
        else:
            payload = run_dry_run(
                atlas_name=args.atlas_name,
                forge_name=args.forge_name,
                sentinel_name=args.sentinel_name,
                room_name=args.room_name,
                dotenv_path=args.dotenv,
                prefer_dotenv=args.prefer_dotenv,
                project_root=root,
            )

        _write_report(args.write_report, root, payload)
        print(json.dumps(payload, indent=2))
        return 0 if payload["status"] in {"DRY_RUN_READY", "CONNECTED", "LIVE_VERIFIED"} else 1
    except (BandError, ValueError, Exception) as exc:  # noqa: BLE001
        err = {
            "phase": "PHASE_4",
            "status": "BLOCKED",
            "error": type(exc).__name__,
            "detail": str(exc),
        }
        _write_report(args.write_report, root, err)
        print(json.dumps(err), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
