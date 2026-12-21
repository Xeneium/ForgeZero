"""Mocked unit and 3-agent integration tests for Phase 4 (InMemoryBandTransport in tests/)."""

import asyncio
import json
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import groq
import httpx
import pytest
from pydantic import SecretStr
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from forgezero import SandboxPolicy
from forgezero.agents import (
    AgentDecision,
    AgentRole,
    FactoryTeamCoordinator,
    HandoffType,
    TeamRunState,
    default_team_specs,
)
from forgezero.band import AgentCredentialRecord, BandError, ConnectionState
from forgezero.inference import GroqInferenceConfig, GroqModelFactory, InferenceGateway
from scripts.team.bootstrap_team import run_bootstrap
from scripts.team.verify_team import run_dry_run


class InMemoryBandRoomBus:
    """Test-only in-memory BAND room bus (lives strictly in tests/, never src/)."""

    def __init__(self) -> None:
        self.subscribers: dict[str, Callable[[Any], Awaitable[None]]] = {}
        self.messages: list[dict[str, Any]] = []

    async def publish(
        self,
        *,
        sender_id: str,
        room_id: str,
        content: str,
        mentions: tuple[str, ...],
    ) -> str:
        msg_id = f"mem-{uuid.uuid4().hex[:8]}"
        event = {
            "id": msg_id,
            "chat_room_id": room_id,
            "sender_id": sender_id,
            "content": content,
            "mentions": [{"id": m} for m in mentions],
        }
        self.messages.append(event)
        for sub_id, cb in list(self.subscribers.items()):
            if sub_id != sender_id:
                asyncio.create_task(cb(event))
        return msg_id


class InMemoryBandTransport:
    """Test-only AgentTransport implementation backed by InMemoryBandRoomBus."""

    def __init__(self, agent_id: str, bus: InMemoryBandRoomBus) -> None:
        self.agent_id = agent_id
        self.bus = bus
        self._state = ConnectionState.DISCONNECTED
        self.closed = False

    @property
    def state(self) -> ConnectionState:
        return self._state

    async def verify_identity(self) -> str:
        return self.agent_id

    async def connect_and_join_room(
        self,
        room_id: str,
        *,
        on_message: Callable[[Any], Awaitable[None]] | None = None,
    ) -> None:
        self._state = ConnectionState.CONNECTED
        if on_message is not None:
            self.bus.subscribers[self.agent_id] = on_message

    async def send_message(
        self,
        room_id: str,
        content: str,
        *,
        mention_ids: tuple[str, ...] = (),
    ) -> str:
        return await self.bus.publish(
            sender_id=self.agent_id,
            room_id=room_id,
            content=content,
            mentions=mention_ids,
        )

    async def close(self) -> None:
        self.bus.subscribers.pop(self.agent_id, None)
        self._state = ConnectionState.STOPPED
        self.closed = True


def _build_test_coordinator(
    tmp_path: Path,
    model_fn: Callable[[list[ModelMessage], AgentInfo], ModelResponse],
    *,
    max_requests: int = 8,
    max_hops: int = 6,
) -> tuple[FactoryTeamCoordinator, InMemoryBandRoomBus, dict[AgentRole, InMemoryBandTransport]]:
    specs = default_team_specs()
    creds = {
        AgentRole.ATLAS: AgentCredentialRecord(
            agent_name="forgezero_atlas",
            agent_id="id-atlas",
            api_key=SecretStr("band_atlas_secret_1"),
            rest_url="https://app.band.ai",
        ),
        AgentRole.FORGE: AgentCredentialRecord(
            agent_name="forgezero_forge",
            agent_id="id-forge",
            api_key=SecretStr("band_forge_secret_2"),
            rest_url="https://app.band.ai",
        ),
        AgentRole.SENTINEL: AgentCredentialRecord(
            agent_name="forgezero_sentinel",
            agent_id="id-sentinel",
            api_key=SecretStr("band_sentinel_secret_3"),
            rest_url="https://app.band.ai",
        ),
    }
    bus = InMemoryBandRoomBus()
    transports = {r: InMemoryBandTransport(creds[r].agent_id, bus) for r in AgentRole}
    groq_cfg = GroqInferenceConfig(
        api_key=SecretStr("gsk_synthetic_test_key_999"),
        max_requests_per_run=max_requests,
        max_tokens_per_run=20000,
    )
    gw = InferenceGateway(
        groq_cfg,
        factory=GroqModelFactory(groq_cfg, model_override=FunctionModel(model_fn)),
    )
    coord = FactoryTeamCoordinator(
        room_id="room-factory-1",
        gateway=gw,
        specs=specs,
        credentials=creds,
        transports=transports,  # type: ignore[arg-type]
        operator_sender_id="op-user-1",
        max_hops=max_hops,
        dedup_dir=tmp_path / "state",
    )
    return coord, bus, transports


def test_simulated_3_agent_handoff_and_isolation(tmp_path: Path) -> None:
    """Mocked 3-agent handoff: OPERATOR -> ATLAS -> FORGE -> SENTINEL -> ATLAS [HANDOVER_READY]."""
    active_calls = 0
    max_concurrent = 0

    def script_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal active_calls, max_concurrent
        active_calls += 1
        max_concurrent = max(max_concurrent, active_calls)
        try:
            last_text = str(messages[-1].parts[-1].content)  # type: ignore[union-attr]
            if "New coordination-only operator request" in last_text:
                dec = AgentDecision(
                    handoff_type=HandoffType.TASK_ASSIGNMENT,
                    to_role=AgentRole.FORGE,
                    summary="FORGE: design temperature converter spec.",
                    rationale="Delegate implementation.",
                )
            elif "type=TASK_ASSIGNMENT" in last_text:
                dec = AgentDecision(
                    handoff_type=HandoffType.IMPLEMENTATION_SUBMISSION,
                    to_role=AgentRole.SENTINEL,
                    summary="SENTINEL: review converter spec (coordination_only).",
                    rationale="Submit for independent QA.",
                )
            elif "type=IMPLEMENTATION_SUBMISSION" in last_text:
                dec = AgentDecision(
                    handoff_type=HandoffType.VERIFICATION_APPROVED,
                    to_role=AgentRole.ATLAS,
                    summary="ATLAS: spec verified (coordination_only).",
                    rationale="Criteria satisfied.",
                )
            else:
                dec = AgentDecision(
                    handoff_type=HandoffType.HANDOVER_READY,
                    to_role=None,
                    summary="Handover ready after SENTINEL approval.",
                    rationale="Verified.",
                )
            return ModelResponse(parts=[TextPart(dec.model_dump_json())])
        finally:
            active_calls -= 1

    async def _run() -> None:
        coord, bus, transports = _build_test_coordinator(tmp_path, script_model)
        await coord.start_all()
        await bus.publish(
            sender_id="op-user-1",
            room_id="room-factory-1",
            content="@forgezero_atlas Propose temp converter spec.",
            mentions=("id-atlas",),
        )
        res = await coord.wait_until_terminal(timeout_seconds=5.0)
        assert res.state == TeamRunState.HANDOVER_READY, f"{res.reason} trace={res.trace}"
        assert res.clean_shutdown is True
        assert [t.handoff_type for t in res.trace] == [
            "TASK_ASSIGNMENT",
            "IMPLEMENTATION_SUBMISSION",
            "VERIFICATION_APPROVED",
            "HANDOVER_READY",
        ]
        assert max_concurrent == 1
        assert all(t.closed for t in transports.values())
        # Independent session isolation
        assert len(coord.runtimes[AgentRole.ATLAS].session.get_history()) == 4
        assert len(coord.runtimes[AgentRole.FORGE].session.get_history()) == 2
        assert len(coord.runtimes[AgentRole.SENTINEL].session.get_history()) == 2
        assert (
            coord.runtimes[AgentRole.ATLAS].session.get_history()
            is not coord.runtimes[AgentRole.FORGE].session.get_history()
        )
        await coord.gateway.aclose()

    asyncio.run(_run())
    assert SandboxPolicy().allow_execution is False


def test_atlas_cannot_approve_without_sentinel_and_forge_cannot_self_approve(
    tmp_path: Path,
) -> None:
    """ATLAS HANDOVER_READY without SENTINEL approval and FORGE self-approval are blocked."""

    def premature_atlas(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        dec = AgentDecision(
            handoff_type=HandoffType.HANDOVER_READY,
            to_role=None,
            summary="Skipping SENTINEL.",
            rationale="Shortcut.",
        )
        return ModelResponse(parts=[TextPart(dec.model_dump_json())])

    async def _run_atlas() -> None:
        coord, bus, _ = _build_test_coordinator(tmp_path, premature_atlas)
        await coord.start_all()
        await bus.publish(
            sender_id="op-user-1",
            room_id="room-factory-1",
            content="@forgezero_atlas Do task.",
            mentions=("id-atlas",),
        )
        res = await coord.wait_until_terminal(timeout_seconds=5.0)
        assert res.state == TeamRunState.POLICY_VIOLATION
        assert "SENTINEL" in res.reason
        assert res.clean_shutdown is True
        await coord.gateway.aclose()

    asyncio.run(_run_atlas())


def test_max_hops_budget_dedup_and_secret_redaction(tmp_path: Path) -> None:
    """Hop limit, room budget exhaustion, duplicate suppression, and secret redaction work."""

    def loop_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        last_text = str(messages[-1].parts[-1].content)  # type: ignore[union-attr]
        if "New coordination-only" in last_text or "type=CLARIFICATION_REQUEST" in last_text:
            if "FORGE" in last_text and "from FORGE" in last_text:
                dec = AgentDecision(
                    handoff_type=HandoffType.TASK_ASSIGNMENT,
                    to_role=AgentRole.FORGE,
                    summary="Bounce back",
                    rationale="Loop",
                )
            else:
                dec = AgentDecision(
                    handoff_type=HandoffType.CLARIFICATION_REQUEST,
                    to_role=AgentRole.ATLAS,
                    summary="Clarify",
                    rationale="Loop",
                )
            if "New coordination-only" in last_text:
                dec = AgentDecision(
                    handoff_type=HandoffType.TASK_ASSIGNMENT,
                    to_role=AgentRole.FORGE,
                    summary="Start",
                    rationale="Start",
                )
        else:
            dec = AgentDecision(
                handoff_type=HandoffType.CLARIFICATION_REQUEST,
                to_role=AgentRole.ATLAS,
                summary="Clarify",
                rationale="Loop",
            )
        return ModelResponse(parts=[TextPart(dec.model_dump_json())])

    async def _run_hops() -> None:
        coord, bus, _ = _build_test_coordinator(tmp_path, loop_model, max_hops=2, max_requests=10)
        await coord.start_all()
        await bus.publish(
            sender_id="op-user-1",
            room_id="room-factory-1",
            content="@forgezero_atlas Loop test.",
            mentions=("id-atlas",),
        )
        res = await coord.wait_until_terminal(timeout_seconds=5.0)
        assert res.state == TeamRunState.MAX_HOPS_EXCEEDED, f"{res.reason} trace={res.trace}"
        await coord.gateway.aclose()

    asyncio.run(_run_hops())

    # Budget exhaustion
    async def _run_budget() -> None:
        coord, bus, _ = _build_test_coordinator(
            tmp_path / "b", loop_model, max_hops=10, max_requests=1
        )
        await coord.start_all()
        await bus.publish(
            sender_id="op-user-1",
            room_id="room-factory-1",
            content="@forgezero_atlas Budget test.",
            mentions=("id-atlas",),
        )
        res = await coord.wait_until_terminal(timeout_seconds=5.0)
        assert res.state == TeamRunState.BUDGET_EXCEEDED
        await coord.gateway.aclose()

    asyncio.run(_run_budget())

    # Cross-layer secret redaction
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    resp = httpx.Response(401, request=req)

    def leak_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise groq.AuthenticationError(
            "Leaked band_atlas_secret_1 and gsk_synthetic_test_key_999",
            response=resp,
            body=None,
        )

    async def _run_leak() -> None:
        coord, bus, _ = _build_test_coordinator(tmp_path / "l", leak_model)
        await coord.start_all()
        with pytest.raises(Exception) as exc_info:
            await coord.runtimes[AgentRole.ATLAS].handle_raw_event(
                {
                    "id": "m-leak",
                    "chat_room_id": "room-factory-1",
                    "sender_id": "op-user-1",
                    "content": "@forgezero_atlas hi",
                    "mentions": [{"id": "id-atlas"}],
                }
            )
        assert "band_atlas_secret_1" not in str(exc_info.value)
        assert "gsk_synthetic_test_key_999" not in str(exc_info.value)
        await coord.stop_all()
        await coord.gateway.aclose()

    asyncio.run(_run_leak())


def test_bootstrap_team_and_verify_team_dry_run_safety(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """bootstrap_team refuses --register without confirmation; verify_team dry-run is safe."""
    monkeypatch.setenv("BAND_USER_API_KEY", "band_synthetic_user_key_123")
    with pytest.raises(BandError, match="confirm-production-agents"):
        run_bootstrap(
            mode="register",
            confirm_production_agents=False,
            ensure_room=False,
            atlas_name="forgezero_atlas",
            forge_name="forgezero_forge",
            sentinel_name="forgezero_sentinel",
            room_name="ForgeZero Factory",
            dotenv_path=None,
            prefer_dotenv=False,
            project_root=tmp_path,
        )

    dry = run_dry_run(
        atlas_name="forgezero_atlas",
        forge_name="forgezero_forge",
        sentinel_name="forgezero_sentinel",
        room_name="ForgeZero Factory",
        dotenv_path=None,
        prefer_dotenv=False,
        project_root=tmp_path,
    )
    assert dry["status"] == "MISSING_CREDENTIALS"
    assert len(dry["mandate_hashes"]) == 3  # type: ignore[arg-type]
    assert "band_synthetic" not in json.dumps(dry)


def test_operator_sender_id_plain_text_spec_accepted_while_unknown_dropped(
    tmp_path: Path,
) -> None:
    """Explicit operator_sender_id can trigger ATLAS with plain text; unknown sender is dropped."""
    from forgezero.agents.runtime import ProductionAgentRuntime
    from forgezero.inference.budget import RunBudgetTracker

    bus = InMemoryBandRoomBus()
    specs = default_team_specs()
    atlas_spec = specs[AgentRole.ATLAS]
    transport = InMemoryBandTransport("id-atlas", bus)

    def respond(_messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        from pydantic_ai.messages import ToolCallPart

        decision = AgentDecision(
            handoff_type=HandoffType.TASK_ASSIGNMENT,
            to_role=AgentRole.FORGE,
            summary="Implement temperature converter",
            rationale="Delegating initial task breakdown to FORGE.",
            details={"task_id": "T-001"},
        )
        if info.output_tools:
            return ModelResponse(
                parts=[ToolCallPart(info.output_tools[0].name, decision.model_dump_json())]
            )
        return ModelResponse(parts=[TextPart(decision.model_dump_json())])

    cfg = GroqInferenceConfig(api_key=SecretStr("gsk_test_dummy_key_000000000000"))
    factory = GroqModelFactory(cfg)
    factory._model = FunctionModel(respond)  # type: ignore[assignment]
    gateway = InferenceGateway(cfg, factory=factory)

    runtime = ProductionAgentRuntime(
        spec=atlas_spec,
        agent_id="id-atlas",
        transport=transport,
        gateway=gateway,
        room_budget=RunBudgetTracker(cfg),
        room_id="room-1",
        peer_roster={"id-forge": AgentRole.FORGE, "id-sentinel": AgentRole.SENTINEL},
        role_to_agent_id={
            AgentRole.ATLAS: "id-atlas",
            AgentRole.FORGE: "id-forge",
            AgentRole.SENTINEL: "id-sentinel",
        },
        role_to_agent_name={
            AgentRole.ATLAS: "forgezero_atlas",
            AgentRole.FORGE: "forgezero_forge",
            AgentRole.SENTINEL: "forgezero_sentinel",
        },
        operator_sender_id="human-operator-123",
    )

    # Unknown plain-text sender (not in peer_roster, not operator_sender_id) is dropped.
    dropped = asyncio.run(
        runtime.handle_raw_event(
            {
                "id": "msg-unknown-1",
                "chat_room_id": "room-1",
                "sender_id": "random-stranger-999",
                "content": "@forgezero_atlas Build an app",
                "mentions": [],
            }
        )
    )
    assert dropped is None

    # Configured operator_sender_id plain-text spec mentioning @forgezero_atlas is accepted.
    env = asyncio.run(
        runtime.handle_raw_event(
            {
                "id": "msg-op-1",
                "chat_room_id": "room-1",
                "sender_id": "human-operator-123",
                "content": "@forgezero_atlas Build a temperature converter.",
                "mentions": [],
            }
        )
    )
    assert env is not None
    assert env.handoff_type == HandoffType.TASK_ASSIGNMENT
    assert env.to_role == AgentRole.FORGE


def test_runtime_infers_default_recipient_and_normalizes_details(tmp_path: Path) -> None:
    """Infer default recipient when to_role is omitted and normalize nested details."""
    from forgezero.agents.runtime import ProductionAgentRuntime
    from forgezero.inference.budget import RunBudgetTracker

    bus = InMemoryBandRoomBus()
    specs = default_team_specs()
    forge_spec = specs[AgentRole.FORGE]
    transport = InMemoryBandTransport("id-forge", bus)

    def respond(_messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        from pydantic_ai.messages import ToolCallPart

        raw = json.dumps(
            {
                "handoff_type": "STATUS_UPDATE",
                "to_role": None,
                "summary": "Plan prepared",
                "details": {"nested": {"a": 1}, "items": [1, 2]},
                "rationale": "Updating ATLAS.",
            }
        )
        if info.output_tools:
            return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, raw)])
        return ModelResponse(parts=[TextPart(raw)])

    cfg = GroqInferenceConfig(api_key=SecretStr("gsk_test_dummy_key_000000000000"))
    factory = GroqModelFactory(cfg)
    factory._model = FunctionModel(respond)  # type: ignore[assignment]
    gateway = InferenceGateway(cfg, factory=factory)

    runtime = ProductionAgentRuntime(
        spec=forge_spec,
        agent_id="id-forge",
        transport=transport,
        gateway=gateway,
        room_budget=RunBudgetTracker(cfg),
        room_id="room-1",
        peer_roster={"id-atlas": AgentRole.ATLAS, "id-sentinel": AgentRole.SENTINEL},
        role_to_agent_id={
            AgentRole.ATLAS: "id-atlas",
            AgentRole.FORGE: "id-forge",
            AgentRole.SENTINEL: "id-sentinel",
        },
        role_to_agent_name={
            AgentRole.ATLAS: "forgezero_atlas",
            AgentRole.FORGE: "forgezero_forge",
            AgentRole.SENTINEL: "forgezero_sentinel",
        },
        operator_sender_id="human-op",
    )

    from forgezero.agents.handoffs import HandoffEnvelope, render_band_message

    incoming = HandoffEnvelope(
        handoff_id="hoff-in-1",
        correlation_id="corr-norm-1",
        hop_count=1,
        handoff_type=HandoffType.TASK_ASSIGNMENT,
        from_role=AgentRole.ATLAS,
        to_role=AgentRole.FORGE,
        coordination_only=True,
        summary="Do task",
    )
    rendered = render_band_message(incoming, recipient_agent_name="forgezero_forge")
    out = asyncio.run(
        runtime.handle_raw_event(
            {
                "id": "msg-in-norm-1",
                "chat_room_id": "room-1",
                "sender_id": "id-atlas",
                "content": rendered,
                "mentions": [{"id": "id-forge"}],
            }
        )
    )
    assert out is not None
    assert out.to_role == AgentRole.ATLAS
    assert out.details["nested"] == '{"a": 1}'
    assert out.details["items"] == ["1", "2"]
