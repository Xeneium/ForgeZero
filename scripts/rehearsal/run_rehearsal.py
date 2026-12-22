"""Production CLI entrypoint for Phase 9 end-to-end 3-agent autonomous rehearsal."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import uuid
from pathlib import Path

from band.client.rest import AsyncRestClient, aclose_rest_client
from band_rest.types.chat_message_request import ChatMessageRequest
from band_rest.types.chat_message_request_mentions_item import ChatMessageRequestMentionsItem

from forgezero.agents.release_roles import ReleaseRole
from forgezero.agents.roles import AgentRole, default_team_specs
from forgezero.agents.team import TeamProvisioner
from forgezero.band.config import load_band_config
from forgezero.band.credentials import CredentialStore
from forgezero.band.transport import BandAgentTransport
from forgezero.inference.budget import GROQ_GPT_OSS_20B_ESTIMATE_PRICING
from forgezero.inference.config import GroqInferenceConfig, load_inference_config
from forgezero.inference.gateway import InferenceGateway
from forgezero.observability import StructuredEventLogger
from forgezero.paths import resolve_workspace_path
from forgezero.rehearsal import ProductionRehearsalRunner, RehearsalConfig, RehearsalState
from forgezero.rehearsal.extended_team import ExtendedTeam
from forgezero.sandbox import SandboxController
from forgezero.sandbox_evidence import verify_current_sandbox
from forgezero.sandbox_policy import SandboxPolicy
from forgezero.tools.repo_map import default_tpm_safe_tool_caps

DEFAULT_GENERIC_SPEC = (
    "Build a pure-Python standard-library expense ledger module (`ledger.py`) with:\n"
    "1. `parse_csv_entries(csv_text: str) -> list[dict]`: parses header `date,category,amount`, "
    "trims whitespace, rejects negative or non-numeric amounts and missing required fields "
    "with `ValueError`, skips blank lines.\n"
    "2. `summarize_by_category(entries: list[dict]) -> dict[str, float]`: returns totals rounded "
    "to 2 decimal places per normalized lowercase category.\n"
    "3. `filter_by_month(entries: list[dict], year_month: str) -> list[dict]`: validates "
    "`YYYY-MM` format (raising `ValueError` otherwise) and returns matching entries.\n"
    "Keep code clean, zero third-party dependencies, zero network calls."
)


def _resolve_spec(args: argparse.Namespace, workspace_root: Path) -> str:
    if args.spec_file:
        spec_path = resolve_workspace_path(args.spec_file, workspace_root)
        return spec_path.read_text(encoding="utf-8")
    if args.spec:
        return str(args.spec)
    return DEFAULT_GENERIC_SPEC


def _run_dry_run(
    config: RehearsalConfig, args: argparse.Namespace, root: Path
) -> dict[str, object]:
    """Read-only preflight check: zero network, zero Groq calls, zero Docker runs."""
    dotenv_path = resolve_workspace_path(args.dotenv, root) if args.dotenv else None
    env_exists = bool(dotenv_path and dotenv_path.is_file())
    store = CredentialStore(root)
    specs = default_team_specs()
    creds_present = {
        r.value: (store.load_agent_credential(specs[r].agent_name) is not None) for r in AgentRole
    }
    if args.extended_team:
        creds_present.update(
            {
                role.value: store.load_agent_credential(role.agent_name) is not None
                for role in ReleaseRole
            }
        )

    groq_ok = False
    band_ok = False
    if env_exists or os.environ.get("GROQ_API_KEY"):
        try:
            load_inference_config(
                os.environ,
                dotenv_path=dotenv_path if env_exists else None,
                workspace_root=root,
                prefer_dotenv=args.prefer_dotenv,
            )
            groq_ok = True
        except Exception:  # noqa: BLE001
            groq_ok = False

    if env_exists or os.environ.get("BAND_USER_API_KEY"):
        try:
            load_band_config(
                os.environ,
                dotenv_path=dotenv_path if env_exists else None,
                workspace_root=root,
                require_user_key=True,
                prefer_dotenv=args.prefer_dotenv,
            )
            band_ok = True
        except Exception:  # noqa: BLE001
            band_ok = False

    ready = groq_ok and band_ok and all(creds_present.values())
    return {
        "phase": "PHASE_9",
        "mode": "dry_run",
        "run_id": config.run_id,
        "room_name": config.room_name,
        "use_fresh_room": config.use_fresh_room,
        "docker_image": config.docker_image,
        "max_tasks": config.max_tasks,
        "max_repair_attempts": config.max_repair_attempts,
        "max_total_groq_requests": config.max_total_groq_requests,
        "max_total_tokens": config.max_total_tokens,
        "max_run_seconds": config.max_run_seconds,
        "dotenv_present": env_exists,
        "groq_config_valid": groq_ok,
        "band_config_valid": band_ok,
        "agent_credentials_present": creds_present,
        "allow_execution_default": SandboxPolicy().allow_execution,
        "status": (
            ("LIVE_SANDBOX_VERIFICATION_REQUIRED" if args.extended_team else "DRY_RUN_READY")
            if ready
            else "MISSING_PREREQUISITES"
        ),
    }


async def _run_live(config: RehearsalConfig, args: argparse.Namespace, root: Path) -> int:
    if not args.confirm_band_key_replaced:
        print("BLOCKED: Revoke the exposed BAND user key and confirm its replacement first.")
        return 2
    if args.extended_team and config.room_name == "ForgeZero Rehearsal":
        print("BLOCKED: Choose a fresh six-role rehearsal room name.")
        return 2
    try:
        image = verify_current_sandbox(root, config.docker_image)
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
        print("BLOCKED: Current CPU-only Docker isolation and image identity are unverified.")
        return 2
    dotenv_path = resolve_workspace_path(args.dotenv, root) if args.dotenv else None
    if dotenv_path is not None and not dotenv_path.is_file():
        dotenv_path = None

    band_cfg = load_band_config(
        os.environ,
        dotenv_path=dotenv_path,
        workspace_root=root,
        require_user_key=True,
        prefer_dotenv=args.prefer_dotenv,
    )
    base_groq = load_inference_config(
        os.environ,
        dotenv_path=dotenv_path,
        workspace_root=root,
        prefer_dotenv=args.prefer_dotenv,
    )
    groq_cfg = GroqInferenceConfig(
        api_key=base_groq.api_key,
        provider=base_groq.provider,
        model=base_groq.model,
        api_base_url=base_groq.api_base_url,
        request_timeout_seconds=max(base_groq.request_timeout_seconds, 45.0),
        max_concurrency=1,
        max_retries=3,
        max_requests_per_run=config.max_total_groq_requests,
        max_tokens_per_run=config.max_total_tokens,
        max_output_tokens=2048,
        max_output_tokens_ceiling=8192,
        max_run_seconds=config.max_run_seconds,
        max_cost_usd=base_groq.max_cost_usd,
        max_tool_calls_per_request=12,
    )

    store = CredentialStore(root)
    specs = default_team_specs()
    creds: dict[AgentRole, object] = {}
    for role in AgentRole:
        rec = store.load_agent_credential(specs[role].agent_name)
        if rec is None:
            raise SystemExit(
                f"Missing local BAND credential for {specs[role].agent_name!r}. "
                "Run Phase 4 bootstrap_team.py first."
            )
        creds[role] = rec

    extended = None
    if args.extended_team:
        additional = {}
        for role in ReleaseRole:
            credential = store.load_agent_credential(role.agent_name)
            if credential is None:
                print(f"BLOCKED: Existing scoped BAND identity required for {role.value}.")
                return 2
            additional[role] = credential
        extra_transports = {role: BandAgentTransport(band_cfg, c) for role, c in additional.items()}
        identities = set()
        for role, transport in extra_transports.items():
            try:
                actual = await transport.verify_identity()
                if actual != additional[role].agent_id or actual in identities:
                    print(f"BLOCKED: BAND identity verification failed for {role.value}.")
                    return 2
                identities.add(actual)
            finally:
                await transport.close()
        extended = ExtendedTeam(
            credentials=additional,
            transports=extra_transports,
            verified_image=image,
        )

    prov = TeamProvisioner(band_cfg, store, specs)
    room_id = await prov.ensure_factory_room(
        room_name=config.room_name,
        allow_create=config.use_fresh_room,
        require_fresh=args.extended_team,
        additional_agent_names=tuple(role.agent_name for role in ReleaseRole) if extended else (),
    )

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

    transports = {
        role: BandAgentTransport(band_cfg, creds[role])  # type: ignore[arg-type]
        for role in AgentRole
    }
    gateway = InferenceGateway(groq_cfg)
    live_policy = SandboxPolicy(
        allow_execution=True,
        image=image,
        timeout_seconds=30.0,
    )
    sandbox_ctrl = SandboxController(root, policy=live_policy)

    async def dispatch_operator(
        target_room_id: str, text: str, mention_ids: tuple[str, ...]
    ) -> str:
        hc = AsyncRestClient(
            api_key=band_cfg.user_api_key.get_secret_value(),  # type: ignore[union-attr]
            base_url=band_cfg.rest_url,
        )
        try:
            resp = await hc.human_api_messages.send_my_chat_message(
                target_room_id,
                message=ChatMessageRequest(
                    content=text,
                    mentions=[
                        ChatMessageRequestMentionsItem(id=mid, kind="mention")
                        for mid in mention_ids
                    ],
                ),
            )
            data = getattr(resp, "data", None) or resp
            msg_id = getattr(data, "id", None) or (
                data.get("id") if isinstance(data, dict) else None
            )
            if not isinstance(msg_id, str) or not msg_id:
                raise RuntimeError("BAND did not acknowledge dispatch. Delivery is unknown.")
            return msg_id
        finally:
            await aclose_rest_client(hc)

    event_logger: StructuredEventLogger | None = None
    if args.log_jsonl:
        event_logger = StructuredEventLogger(
            run_id=config.run_id,
            workspace_root=root,
            extra_secrets=(
                band_cfg.user_api_key.get_secret_value(),
                groq_cfg.api_key.get_secret_value(),
                *(c.api_key.get_secret_value() for c in creds.values()),  # type: ignore[attr-defined]
            ),
        )
    try:
        runner = ProductionRehearsalRunner(
            config=config,
            workspace_root=root,
            room_id=room_id,
            operator_sender_id=operator_id,
            gateway=gateway,
            credentials=creds,  # type: ignore[arg-type]
            transports=transports,
            sandbox_controller=sandbox_ctrl,
            specs=specs,
            extra_secrets=(band_cfg.user_api_key.get_secret_value(),),
            allow_test_transport=False,
            execution_mode="real_docker",
            keep_workspace=args.keep_workspace or args.extended_team,
            tpm_limit=7200,
            pricing_config=GROQ_GPT_OSS_20B_ESTIMATE_PRICING,
            use_repo_map=True,
            tool_caps=default_tpm_safe_tool_caps(),
            extended_team=extended,
            event_logger=event_logger,
        )
        output = await runner.execute(dispatch_operator_message=dispatch_operator)
    finally:
        if event_logger is not None:
            event_logger.close()
        await gateway.aclose()

    summary = {
        "phase": "PHASE_9",
        "run_id": output.report.run_id,
        "room_name": output.report.room_name,
        "room_id": output.report.room_id,
        "final_state": output.report.final_state.value,
        "autonomous_clean": output.report.autonomous_clean,
        "interventions": len(output.report.interventions),
        "tasks_count": len(output.report.tasks),
        "organic_defects_detected": output.report.organic_defects_detected,
        "organic_repairs_completed": output.report.organic_repairs_completed,
        "final_commit_sha": output.report.final_commit_sha,
        "deliverable_path": output.report.deliverable_path,
        **({"release_artifact": extended.artifact} if extended else {}),
        "post_run_audit_passed": output.report.post_run_audit.passed,
        "clean_shutdown": output.report.clean_shutdown,
        "total_requests": output.usage.total_requests,
        "total_tokens": output.usage.total_tokens,
        "estimated_list_price_usd": output.usage.estimated_cost_usd,
        "actual_billed_usd": None,
        "total_elapsed_seconds": output.usage.total_elapsed_seconds,
        "bundle_dir": output.bundle_dir,
        "failure_reason": output.report.failure_reason,
    }
    print(json.dumps(summary, indent=2))
    return 0 if output.report.final_state == RehearsalState.HANDOVER_READY else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="ForgeZero Phase 9 end-to-end rehearsal.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Preflight check only (default).")
    mode.add_argument(
        "--confirm-live-rehearsal",
        action="store_true",
        help="Execute live autonomous 3-agent rehearsal over BAND + Groq + Docker.",
    )
    parser.add_argument("--run-id", default=f"reh-{uuid.uuid4().hex[:8]}")
    parser.add_argument("--spec", default=None)
    parser.add_argument("--spec-file", default=None)
    parser.add_argument("--room-name", default="ForgeZero Rehearsal")
    parser.add_argument("--use-fresh-room", action="store_true", default=True)
    parser.add_argument("--max-tasks", type=int, default=3)
    parser.add_argument("--max-repair-attempts", type=int, default=2)
    parser.add_argument("--max-hops-per-task", type=int, default=12)
    parser.add_argument("--max-requests", type=int, default=30)
    parser.add_argument("--max-tokens", type=int, default=80_000)
    parser.add_argument("--max-seconds", type=float, default=480.0)
    parser.add_argument("--docker-image", default="forgezero-sandbox:phase1")
    parser.add_argument("--keep-workspace", action="store_true")
    parser.add_argument("--extended-team", action="store_true", help="Use all six BAND roles.")
    parser.add_argument(
        "--confirm-band-key-replaced",
        action="store_true",
        help="Confirm the exposed BAND user key was revoked and replaced in local configuration.",
    )
    parser.add_argument("--dotenv", default=".env")
    parser.add_argument("--prefer-dotenv", action="store_true")
    parser.add_argument(
        "--log-jsonl",
        action="store_true",
        help="Opt-in redacted structured JSONL event logging under .forgezero/logs/.",
    )
    args = parser.parse_args()

    root = Path.cwd().resolve()
    config = RehearsalConfig(
        run_id=args.run_id,
        spec_text=_resolve_spec(args, root),
        room_name=args.room_name,
        use_fresh_room=args.use_fresh_room,
        max_tasks=args.max_tasks,
        max_repair_attempts=args.max_repair_attempts,
        max_hops_per_task=args.max_hops_per_task,
        max_total_groq_requests=args.max_requests,
        max_total_tokens=args.max_tokens,
        max_run_seconds=args.max_seconds,
        docker_image=args.docker_image,
    )

    if args.confirm_live_rehearsal:
        return asyncio.run(_run_live(config, args, root))

    print(json.dumps(_run_dry_run(config, args, root), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
