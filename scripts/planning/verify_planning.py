"""Phase 6 planning & task management verification CLI."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
from typing import Any

from forgezero.agents.roles import AgentRole
from forgezero.band.config import load_band_config
from forgezero.band.credentials import CredentialStore
from forgezero.band.transport import BandAgentTransport
from forgezero.inference.config import load_inference_config
from forgezero.inference.gateway import InferenceGateway
from forgezero.paths import resolve_workspace_path
from forgezero.planning import (
    AtlasPlanner,
    TaskItem,
    TaskPlan,
    TaskStatus,
    TaskStore,
    TaskTracker,
    build_delegation_message,
    delegate_task_via_band,
)


def _build_offline_demo_plan(plan_id: str) -> TaskPlan:
    return TaskPlan(
        plan_id=plan_id,
        goal="Build and verify a small CLI utility with clean tests.",
        summary="Three-stage generic plan across ATLAS, FORGE, and SENTINEL.",
        tasks=[
            TaskItem(
                task_id="T-001",
                title="Finalize module interface",
                description="Define clear input/output contracts and edge cases.",
                owner=AgentRole.ATLAS,
                acceptance_criteria=["Contract documented and agreed"],
                depends_on=[],
            ),
            TaskItem(
                task_id="T-002",
                title="Implement core module",
                description="Implement module logic and unit tests.",
                owner=AgentRole.FORGE,
                acceptance_criteria=["Unit tests pass", "Ruff lint passes"],
                depends_on=["T-001"],
            ),
            TaskItem(
                task_id="T-003",
                title="Independently verify committed snapshot",
                description="Run independent acceptance checks against the committed SHA.",
                owner=AgentRole.SENTINEL,
                acceptance_criteria=["All acceptance checks pass on exact SHA"],
                depends_on=["T-002"],
            ),
        ],
    )


def _run_offline_smoke(workspace_root: Path, *, keep: bool) -> dict[str, Any]:
    plan_id = "phase6-smoke-demo"
    store = TaskStore(workspace_root)
    plan = _build_offline_demo_plan(plan_id)
    saved_path = store.save(plan)
    loaded = store.load(plan_id)
    tracker = TaskTracker(loaded, store=store)

    promoted = tracker.refresh_ready()
    first_ready = tracker.next_delegatable_task()
    assert first_ready is not None

    envelope, rendered = build_delegation_message(
        first_ready,
        plan_id=plan_id,
        correlation_id="corr-phase6-smoke",
        recipient_agent_name="ATLAS",
    )

    tracker.assign_task("T-001", AgentRole.ATLAS)
    tracker.start_task("T-001", actor=AgentRole.ATLAS)
    tracker.submit_task("T-001", notes="Interface finalized", actor=AgentRole.ATLAS)
    tracker.record_verification("T-001", passed=True, notes="Approved", verifier=AgentRole.SENTINEL)

    ready_after = [t.task_id for t in tracker.next_ready_tasks()]
    snap = tracker.progress()

    if not keep:
        store.delete(plan_id)

    return {
        "status": "PASS",
        "plan_id": plan_id,
        "saved_path": str(saved_path.relative_to(workspace_root)),
        "initial_promoted": promoted,
        "delegation_handoff_id": envelope.handoff_id,
        "delegation_bytes": len(rendered.encode("utf-8")),
        "ready_after_t001_verified": ready_after,
        "completed_count": snap.completed_count,
        "total": snap.total,
        "cleaned_up": not keep,
    }


async def _run_live_groq_plan(
    workspace_root: Path,
    *,
    dotenv_rel: str,
    keep: bool,
) -> dict[str, Any]:
    dotenv_path = resolve_workspace_path(dotenv_rel, workspace_root)
    config = load_inference_config(
        os.environ,
        dotenv_path=dotenv_path if dotenv_path.is_file() else None,
        workspace_root=workspace_root,
        prefer_dotenv=True,
    )
    gateway = InferenceGateway(config)
    plan_id = "phase6-live-groq"
    store = TaskStore(workspace_root)
    try:
        planner = AtlasPlanner(gateway)
        plan, result = await planner.decompose_goal(
            plan_id=plan_id,
            goal=(
                "Create a small Python CLI calculator supporting add, subtract, multiply, "
                "and divide with division-by-zero error handling and pytest coverage."
            ),
        )
        store.save(plan)
        tracker = TaskTracker(plan, store=store)
        tracker.refresh_ready()
        snap = tracker.progress()
        if not keep:
            store.delete(plan_id)
        return {
            "status": "LIVE_VERIFIED",
            "plan_id": plan_id,
            "model": result.model,
            "task_count": snap.total,
            "ready_task_ids": snap.ready_task_ids,
            "total_tokens": result.total_tokens,
            "duration_seconds": round(result.duration_seconds, 3),
            "cleaned_up": not keep,
        }
    finally:
        await gateway.aclose()


async def _run_live_band_delegation(
    workspace_root: Path,
    *,
    dotenv_rel: str,
    room_id: str,
    agent_name: str,
    recipient_agent_name: str,
    keep: bool,
) -> dict[str, Any]:
    dotenv_path = resolve_workspace_path(dotenv_rel, workspace_root)
    band_cfg = load_band_config(
        os.environ,
        dotenv_path=dotenv_path if dotenv_path.is_file() else None,
        workspace_root=workspace_root,
        prefer_dotenv=True,
    )
    cred_store = CredentialStore(workspace_root)
    creds = cred_store.load_agent_credential(agent_name)
    if creds is None:
        raise SystemExit(
            f"No BAND credential record found for {agent_name!r} under .forgezero/band/."
        )
    plan_id = "phase6-live-band"
    store = TaskStore(workspace_root)
    plan = _build_offline_demo_plan(plan_id)
    # Mark T-001 verified so T-002 (FORGE) is ready to delegate.
    plan.tasks[0].status = TaskStatus.VERIFIED
    store.save(plan)
    tracker = TaskTracker(plan, store=store)
    tracker.refresh_ready()

    transport = BandAgentTransport(band_cfg, creds)
    await transport.connect()
    try:
        await transport.join_room(room_id)
        receipt = await delegate_task_via_band(
            tracker=tracker,
            task_id="T-002",
            transport=transport,
            room_id=room_id,
            correlation_id="corr-phase6-live",
            recipient_agent_name=recipient_agent_name,
        )
        if not keep:
            store.delete(plan_id)
        return {
            "status": "MESSAGE_DELIVERED",
            "plan_id": receipt.plan_id,
            "task_id": receipt.task_id,
            "owner": receipt.owner.value,
            "room_id": receipt.room_id,
            "message_id": receipt.message_id,
            "handoff_id": receipt.handoff_id,
            "cleaned_up": not keep,
        }
    finally:
        await transport.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify ForgeZero Phase 6 planning layer.")
    parser.add_argument("--dotenv", default=".env", help="Workspace-relative dotenv file path.")
    parser.add_argument("--check-groq-plan", action="store_true", help="Run live Groq plan test.")
    parser.add_argument("--delegate-band", action="store_true", help="Send a live BAND delegation.")
    parser.add_argument("--room-id", default="", help="BAND room ID for --delegate-band.")
    parser.add_argument("--agent-name", default="ATLAS", help="Sender BAND agent name.")
    parser.add_argument("--recipient", default="FORGE", help="Recipient BAND agent name.")
    parser.add_argument("--keep", action="store_true", help="Keep generated smoke plan files.")
    parser.add_argument(
        "--write-report",
        action="store_true",
        help="Write JSON summary to .forgezero/reports/phase6_live_verify.json.",
    )
    args = parser.parse_args()

    workspace_root = Path.cwd().resolve()
    report: dict[str, Any] = {
        "phase": 6,
        "offline_smoke": _run_offline_smoke(workspace_root, keep=args.keep),
    }

    if args.check_groq_plan:
        report["live_groq_plan"] = asyncio.run(
            _run_live_groq_plan(workspace_root, dotenv_rel=args.dotenv, keep=args.keep)
        )

    if args.delegate_band:
        if not args.room_id:
            raise SystemExit("--room-id is required when --delegate-band is set.")
        report["live_band_delegation"] = asyncio.run(
            _run_live_band_delegation(
                workspace_root,
                dotenv_rel=args.dotenv,
                room_id=args.room_id,
                agent_name=args.agent_name,
                recipient_agent_name=args.recipient,
                keep=args.keep,
            )
        )

    if args.write_report:
        report_path = resolve_workspace_path(
            ".forgezero/reports/phase6_live_verify.json",
            workspace_root,
        )
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
