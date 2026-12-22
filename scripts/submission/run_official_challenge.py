"""Run the existing BAND factory through the shared stage lifecycle."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import subprocess
import uuid
from pathlib import Path

from band.client.rest import AsyncRestClient, aclose_rest_client
from band_rest.types.chat_message_request import ChatMessageRequest
from band_rest.types.chat_message_request_mentions_item import ChatMessageRequestMentionsItem

from forgezero.agents.roles import AgentRole, default_team_specs
from forgezero.agents.team import TeamProvisioner
from forgezero.band.config import load_band_config
from forgezero.band.credentials import CredentialStore
from forgezero.band.transport import BandAgentTransport
from forgezero.inference.budget import GROQ_GPT_OSS_20B_ESTIMATE_PRICING
from forgezero.inference.config import GroqInferenceConfig, load_inference_config
from forgezero.inference.gateway import InferenceGateway
from forgezero.paths import WorkspaceBoundaryError, resolve_workspace_path
from forgezero.rehearsal import ProductionRehearsalRunner, RehearsalConfig, RehearsalState
from forgezero.sandbox import SandboxController
from forgezero.sandbox_evidence import verify_current_sandbox as _verify_current_sandbox
from forgezero.sandbox_policy import SandboxPolicy
from forgezero.stages.models import MultiStageConfig, StageSpec
from forgezero.stages.runner import (
    MultiStageRunner,
    _atomic_write_json,
    discover_stage_specs,
    validate_harness_command,
)
from forgezero.tools.repo_map import default_tpm_safe_tool_caps

RESERVED_ROOM_NAMES: frozenset[str] = frozenset(
    {
        "forgezero diagnostic",
        "forgezero factory",
        "forgezero readiness rehearsal 20261221",
        "forgezero rehearsal",
        "forgezero rehearsal 2",
        "forgezero rehearsal phase d",
        *(f"forgezero rehearsal live {n:02d}" for n in range(2, 100)),
        "forgezero official exposure 2026",
        "forgezero official exposure 2026a",
        *(f"forgezero official exposure 2026 r{n}" for n in range(2, 10)),
    }
)

FORBIDDEN_AGENT_IDS: frozenset[str] = frozenset(
    {
        "71ae2063-0d3f-47a7-b606-61829a3845cf",  # forgezero_probe_sender
        "a2660cc6-17e3-4551-8f00-7a1f596953da",  # forgezero_probe_responder
        "ab83d48a-5db6-4a34-8161-b29c0e42d01f",  # legacy ATLAS
        "c2c4aed9-63e1-4a14-98da-8242a7a2e0a0",  # legacy FORGE
        "7bd3630f-2452-4077-a704-04c82d9373c9",  # legacy SENTINEL
    }
)


def validate_official_challenge_gate(
    *,
    workspace_root: Path,
    confirm_official_challenge: bool,
    spec_dir: Path | None,
    fresh_room_name: str | None,
    result_repo_dir: Path | None,
    allow_test_transport: bool = False,
    harness_cmd: list[str] | None = None,
    harness_dir: Path | None = None,
) -> list[str]:
    """Fail-closed preflight validator for official challenge execution."""
    errors: list[str] = []
    if not confirm_official_challenge:
        errors.append("Missing explicit --confirm-official-challenge authorization flag.")

    if allow_test_transport:
        errors.append(
            "Test transport is prohibited for official challenge runs; real BAND transport only."
        )

    if spec_dir is None:
        errors.append("Missing required --spec-dir pointing to official stage specs.")
    else:
        try:
            resolved_spec = resolve_workspace_path(spec_dir, workspace_root)
        except WorkspaceBoundaryError as exc:
            errors.append(f"--spec-dir escapes workspace boundary: {exc}")
        else:
            if not resolved_spec.is_dir():
                errors.append(f"--spec-dir is not an existing directory: {spec_dir}")
            else:
                try:
                    discover_stage_specs(resolved_spec, workspace_root, load_text=False)
                except (ValueError, OSError) as exc:
                    errors.append(str(exc))

    cleaned_room = (fresh_room_name or "").strip()
    if len(cleaned_room) < 3:
        errors.append("Missing required --fresh-room-name (at least 3 characters).")
    elif cleaned_room.lower() in RESERVED_ROOM_NAMES:
        errors.append(
            f"Room name {cleaned_room!r} cannot be reused from prior diagnostic/rehearsal runs; "
            "provide a fresh room name."
        )

    if result_repo_dir is None:
        errors.append("Missing required --result-repo-dir for fresh output repository.")
    else:
        try:
            resolved_repo = resolve_workspace_path(result_repo_dir, workspace_root)
        except WorkspaceBoundaryError as exc:
            errors.append(f"--result-repo-dir escapes workspace boundary: {exc}")
        else:
            if resolved_repo.is_file():
                errors.append(f"--result-repo-dir already exists as a file: {result_repo_dir}")
            elif resolved_repo.is_dir() and any(resolved_repo.iterdir()):
                errors.append(
                    f"--result-repo-dir already exists and is non-empty: {result_repo_dir}"
                )

    if harness_cmd:
        try:
            validate_harness_command(
                harness_cmd, resolve_workspace_path(harness_dir or workspace_root, workspace_root)
            )
            if (
                len(harness_cmd) != 6
                or harness_cmd[3:5] != ["run", "--track"]
                or not re.fullmatch(r"[a-z0-9_-]+", harness_cmd[5])
            ):
                raise ValueError("Use --harness-cmd python -m harness run --track TRACK.")
        except ValueError as exc:
            errors.append(str(exc))

    return errors


async def _execute_official_stages(
    *,
    root: Path,
    run_id: str,
    spec_dir: Path,
    fresh_room_name: str,
    result_repo_dir: Path,
    dotenv_arg: str,
    prefer_dotenv: bool,
    docker_image: str,
    max_tasks: int,
    max_repair_attempts: int,
    max_requests: int,
    max_tokens: int,
    max_seconds: float,
    harness_cmd: list[str],
    harness_dir: Path,
    harness_timeout: float,
) -> int:
    stage_specs = discover_stage_specs(spec_dir, root, load_text=False)
    stage_pipeline_config = MultiStageConfig(
        run_id=run_id,
        fresh_room_name=fresh_room_name,
        harness_cmd=[*harness_cmd, "--mode", "isolated"],
        harness_timeout_seconds=harness_timeout,
        require_harness_stage_claim=True,
    )
    official_out_dir = resolve_workspace_path(f".forgezero/official_run/{run_id}", root)
    if official_out_dir.is_relative_to(result_repo_dir) or result_repo_dir.is_relative_to(
        official_out_dir
    ):
        raise ValueError("Result repository and run reports must use separate directories.")
    official_out_dir.mkdir(parents=True, exist_ok=False)
    result_repo_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = official_out_dir / "run_manifest.json"
    _atomic_write_json(
        manifest_path,
        json.dumps({"run_id": run_id, "status": "IN_PROGRESS", "overall_ok": False}),
        root,
    )
    try:
        docker_image = _verify_current_sandbox(root, docker_image)
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
        blocked = {"run_id": run_id, "status": "BLOCKED", "overall_ok": False}
        _atomic_write_json(manifest_path, json.dumps(blocked), root)
        print(json.dumps({**blocked, "reason": "Current Docker isolation could not be verified."}))
        return 2
    dotenv_path = resolve_workspace_path(dotenv_arg, root) if dotenv_arg else None
    if dotenv_path is not None and not dotenv_path.is_file():
        dotenv_path = None

    band_cfg = load_band_config(
        os.environ,
        dotenv_path=dotenv_path,
        workspace_root=root,
        require_user_key=True,
        prefer_dotenv=prefer_dotenv,
    )
    base_groq = load_inference_config(
        os.environ,
        dotenv_path=dotenv_path,
        workspace_root=root,
        prefer_dotenv=prefer_dotenv,
    )
    groq_cfg = GroqInferenceConfig(
        api_key=base_groq.api_key,
        provider=base_groq.provider,
        model=base_groq.model,
        api_base_url=base_groq.api_base_url,
        request_timeout_seconds=max(base_groq.request_timeout_seconds, 90.0),
        max_concurrency=1,
        max_retries=2,
        max_requests_per_run=max_requests,
        max_tokens_per_run=max_tokens,
        max_output_tokens=2048,
        max_output_tokens_ceiling=8192,
        max_run_seconds=max_seconds,
        max_tool_calls_per_request=12,
    )

    store = CredentialStore(root)
    specs = default_team_specs()
    creds: dict[AgentRole, object] = {}
    for role in AgentRole:
        rec = store.load_agent_credential(specs[role].agent_name)
        if rec is None:
            raise SystemExit(f"Missing local BAND credential for {specs[role].agent_name!r}.")
        if getattr(rec, "agent_id", None) in FORBIDDEN_AGENT_IDS:
            raise SystemExit(
                f"BLOCKED: Forbidden diagnostic/legacy agent UUID loaded for {role.value}."
            )
        creds[role] = rec

    prov = TeamProvisioner(band_cfg, store, specs)
    room_id = await prov.ensure_factory_room(
        room_name=fresh_room_name, allow_create=True, require_fresh=True
    )

    if band_cfg.user_api_key is None:
        raise RuntimeError("Missing required BAND_USER_API_KEY.")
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

    gateway = InferenceGateway(groq_cfg, use_prompted_output=True)
    sandbox_ctrl = SandboxController(
        root,
        policy=SandboxPolicy(allow_execution=True, image=docker_image, timeout_seconds=30.0),
    )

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
                raise RuntimeError(
                    "BAND did not confirm the operator dispatch. Delivery is unknown."
                )
            return msg_id
        finally:
            await aclose_rest_client(hc)

    stage_summaries: list[dict[str, object]] = []
    all_interventions: list[dict[str, object]] = []
    transcript_entries: list[dict[str, object]] = []

    async def execute_stage(stage: StageSpec, base_sha, repo_path, _regressions):
        stage_run_id = f"{run_id[:37]}-s{stage.stage_number}"
        if stage.spec_text is None:
            raise RuntimeError(f"Missing spec_text for stage {stage.stage_name}.")
        stage_config = RehearsalConfig(
            run_id=stage_run_id,
            spec_text=stage.spec_text,
            room_name=fresh_room_name,
            use_fresh_room=False,
            fresh_memory=True,
            max_tasks=max_tasks,
            max_repair_attempts=max_repair_attempts,
            max_total_groq_requests=max_requests,
            max_total_tokens=max_tokens,
            max_run_seconds=max_seconds,
            docker_image=docker_image,
        )
        transports = {
            role: BandAgentTransport(band_cfg, creds[role])  # type: ignore[arg-type]
            for role in AgentRole
        }
        runner = ProductionRehearsalRunner(
            config=stage_config,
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
            keep_workspace=True,
            tpm_limit=7200,
            pricing_config=GROQ_GPT_OSS_20B_ESTIMATE_PRICING,
            use_repo_map=True,
            tool_caps=default_tpm_safe_tool_caps(),
            result_repo_dir=repo_path,
            base_commit_sha=base_sha,
        )
        output = await runner.execute(dispatch_operator_message=dispatch_operator)
        all_interventions.extend(i.model_dump() for i in output.report.interventions)
        transcript_entries.extend(e.model_dump() for e in output.transcript.entries)
        report = output.report
        sha = report.final_commit_sha
        accepted = (
            report.final_state == RehearsalState.HANDOVER_READY
            and report.autonomous_clean
            and not report.interventions
            and report.deliverable_path == str(repo_path.relative_to(root))
            and sha is not None
            and report.post_run_audit.verified_commit_sha == sha
            and report.post_run_audit.passed
        )
        stage_summaries.append(
            {
                "stage": stage.stage_name,
                "final_state": report.final_state.value,
                "commit_sha": sha,
                "total_requests": output.usage.total_requests,
                "total_tokens": output.usage.total_tokens,
                "usage_complete": output.usage.usage_complete,
                "total_elapsed_seconds": output.usage.total_elapsed_seconds,
            }
        )
        return (
            accepted,
            sha,
            None,
            None
            if accepted
            else (
                report.failure_reason
                or "Rehearsal did not independently verify the shared candidate."
            ),
        )

    try:
        pipeline = MultiStageRunner(
            workspace_root=root,
            config=stage_pipeline_config,
            result_repo_dir=result_repo_dir,
            output_root=official_out_dir / "stages",
            harness_dir=harness_dir,
        )
        summary = await pipeline.execute(stages=stage_specs, stage_executor=execute_stage)
        overall_ok = summary.all_stages_verified
    except (asyncio.CancelledError, KeyboardInterrupt):
        _atomic_write_json(
            manifest_path,
            json.dumps({"run_id": run_id, "status": "INTERRUPTED", "overall_ok": False}),
            root,
        )
        raise
    except Exception as exc:
        failure = {
            "run_id": run_id,
            "status": "FAILED",
            "overall_ok": False,
            "error_type": type(exc).__name__,
        }
        _atomic_write_json(manifest_path, json.dumps(failure), root)
        raise
    finally:
        await gateway.aclose()

    (official_out_dir / "interventions.json").write_text(
        json.dumps(all_interventions, indent=2) + "\n", encoding="utf-8"
    )
    (official_out_dir / "band_sdk_transcript.json").write_text(
        json.dumps(
            {
                "run_id": run_id,
                "room_id": room_id,
                "room_name": fresh_room_name,
                "source": "band-sdk-transcript",
                "band_desktop_export": False,
                "entries": transcript_entries,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    _atomic_write_json(
        manifest_path,
        json.dumps(
            {
                "run_id": run_id,
                "room_id": room_id,
                "room_name": fresh_room_name,
                "inference_provider": "groq",
                "inference_model": "openai/gpt-oss-20b",
                "stages": stage_summaries,
                "overall_ok": overall_ok,
                "status": "VERIFIED" if overall_ok else "FAILED",
                "stage_lifecycle": summary.model_dump(mode="json"),
                "allow_execution_default_false": SandboxPolicy().allow_execution is False,
            },
            indent=2,
        )
        + "\n",
        root,
    )
    return 0 if overall_ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Strictly gated official Dark Factory Hackathon challenge runner."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Gate check only (default).")
    mode.add_argument(
        "--confirm-official-challenge",
        action="store_true",
        help="Explicit authorization to run the official challenge (Mode 2 ONLY).",
    )
    parser.add_argument("--run-id", default=f"official-{uuid.uuid4().hex[:8]}")
    parser.add_argument("--spec-dir", default=None)
    parser.add_argument("--fresh-room-name", default=None)
    parser.add_argument("--result-repo-dir", default=None)
    parser.add_argument("--harness-dir", default=".")
    parser.add_argument("--harness-timeout", type=float, default=180.0)
    parser.add_argument(
        "--harness-cmd",
        nargs=argparse.REMAINDER,
        default=None,
        help="Place last. Use python -m harness run --track TRACK.",
    )
    parser.add_argument("--docker-image", default="forgezero-sandbox:phase1")
    parser.add_argument("--max-tasks", type=int, default=3)
    parser.add_argument("--max-repair-attempts", type=int, default=2)
    parser.add_argument("--max-requests", type=int, default=40)
    parser.add_argument("--max-tokens", type=int, default=100_000)
    parser.add_argument("--max-seconds", type=float, default=600.0)
    parser.add_argument("--dotenv", default=".env")
    parser.add_argument("--prefer-dotenv", action="store_true")
    parser.add_argument(
        "--confirm-band-key-replaced",
        action="store_true",
        help="Confirm the exposed BAND user key was revoked and replaced in local configuration.",
    )
    args = parser.parse_args(argv)

    root = Path.cwd().resolve()
    spec_dir = Path(args.spec_dir) if args.spec_dir else None
    result_repo_dir = Path(args.result_repo_dir) if args.result_repo_dir else None

    if not args.confirm_official_challenge:
        gate_errors = validate_official_challenge_gate(
            workspace_root=root,
            confirm_official_challenge=False,
            spec_dir=spec_dir,
            fresh_room_name=args.fresh_room_name,
            result_repo_dir=result_repo_dir,
            allow_test_transport=False,
            harness_cmd=args.harness_cmd,
            harness_dir=Path(args.harness_dir),
        )
        print(
            json.dumps(
                {
                    "phase": "PHASE_11",
                    "mode": "dry_run",
                    "status": "AWAITING_USER_AUTHORIZATION",
                    "allow_execution_default_false": SandboxPolicy().allow_execution is False,
                    "inference_lock": "groq/openai/gpt-oss-20b",
                    "transport_lock": "band-sdk (real BandAgentTransport only)",
                    "gate_requirements_missing": gate_errors,
                },
                indent=2,
            )
        )
        return 0

    gate_errors = validate_official_challenge_gate(
        workspace_root=root,
        confirm_official_challenge=True,
        spec_dir=spec_dir,
        fresh_room_name=args.fresh_room_name,
        result_repo_dir=result_repo_dir,
        allow_test_transport=False,
        harness_cmd=args.harness_cmd,
        harness_dir=Path(args.harness_dir),
    )
    if not args.confirm_band_key_replaced:
        gate_errors.append("Confirm BAND user key replacement with --confirm-band-key-replaced.")
    if not args.harness_cmd:
        gate_errors.append("A trusted isolated harness is required for stage publication.")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{3,47}", args.run_id):
        gate_errors.append("Invalid run ID.")
    if not 0 < args.harness_timeout <= 600:
        gate_errors.append("Harness timeout must be positive and at most 600 seconds.")
    if gate_errors:
        print(
            json.dumps(
                {
                    "phase": "PHASE_11",
                    "mode": "official_challenge",
                    "status": "BLOCKED",
                    "errors": gate_errors,
                },
                indent=2,
            )
        )
        return 2

    if spec_dir is None or result_repo_dir is None or args.fresh_room_name is None:
        raise RuntimeError("Validated official challenge arguments unexpectedly missing.")
    try:
        return asyncio.run(
            _execute_official_stages(
                root=root,
                run_id=args.run_id,
                spec_dir=resolve_workspace_path(spec_dir, root),
                fresh_room_name=args.fresh_room_name,
                result_repo_dir=resolve_workspace_path(result_repo_dir, root),
                dotenv_arg=args.dotenv,
                prefer_dotenv=args.prefer_dotenv,
                docker_image=args.docker_image,
                max_tasks=args.max_tasks,
                max_repair_attempts=args.max_repair_attempts,
                max_requests=args.max_requests,
                max_tokens=args.max_tokens,
                max_seconds=args.max_seconds,
                harness_cmd=args.harness_cmd,
                harness_dir=resolve_workspace_path(args.harness_dir, root),
                harness_timeout=args.harness_timeout,
            )
        )
    except (KeyboardInterrupt, asyncio.CancelledError):
        print(json.dumps({"status": "INTERRUPTED", "overall_ok": False}))
        return 130
    except Exception as exc:
        print(
            json.dumps({"status": "FAILED", "overall_ok": False, "error_type": type(exc).__name__})
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
