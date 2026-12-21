"""Unit tests for AtlasPlanner (mocked FunctionModel) and BAND delegation."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from pydantic import SecretStr
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from forgezero.agents.handoffs import parse_band_message
from forgezero.agents.permissions import HandoffType
from forgezero.agents.roles import AgentRole
from forgezero.inference.config import GroqInferenceConfig
from forgezero.inference.gateway import InferenceGateway
from forgezero.planning.models import TaskItem, TaskPlan, TaskStatus
from forgezero.planning.planner import (
    AtlasPlanner,
    PlanningError,
    build_delegation_message,
    delegate_task_via_band,
)
from forgezero.planning.store import TaskStore
from forgezero.planning.tracker import TaskTracker


class _FakeModelFactory:
    def __init__(self, model: FunctionModel) -> None:
        self._model = model

    def get_model(self) -> FunctionModel:
        return self._model

    async def aclose(self) -> None:
        return None


class _FakeBandTransport:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.sent: list[tuple[str, str, tuple[str, ...]]] = []

    async def send_message(
        self,
        room_id: str,
        content: str,
        *,
        mention_ids: tuple[str, ...] = (),
    ) -> str:
        if self.fail:
            raise RuntimeError("simulated BAND outage with gsk_secret_token_123")
        self.sent.append((room_id, content, mention_ids))
        return "msg-band-001"


def _make_gateway(model: FunctionModel) -> InferenceGateway:
    config = GroqInferenceConfig(
        api_key=SecretStr("gsk_test_dummy_key_000000000000"),
        max_output_tokens=2048,
    )
    return InferenceGateway(config, factory=_FakeModelFactory(model))  # type: ignore[arg-type]


def test_atlas_planner_decomposes_goal_via_gateway() -> None:
    draft_payload = {
        "summary": "Two-step plan for a CLI calculator.",
        "tasks": [
            {
                "task_id": "T-001",
                "title": "Implement calculator operations",
                "description": "Add add/sub/mul/div functions and CLI entrypoint.",
                "owner": "FORGE",
                "acceptance_criteria": ["All 4 operations work", "ZeroDivisionError handled"],
                "depends_on": [],
            },
            {
                "task_id": "T-002",
                "title": "Verify calculator tests",
                "description": "Run pytest and ruff checks against committed code.",
                "owner": "SENTINEL",
                "acceptance_criteria": ["Pytest passes", "Ruff clean"],
                "depends_on": ["T-001"],
            },
        ],
    }

    def respond(_messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if info.output_tools:
            return ModelResponse(
                parts=[ToolCallPart(info.output_tools[0].name, json.dumps(draft_payload))]
            )
        return ModelResponse(parts=[TextPart(json.dumps(draft_payload))])

    gateway = _make_gateway(FunctionModel(respond))
    planner = AtlasPlanner(gateway)
    plan, result = asyncio.run(
        planner.decompose_goal(
            plan_id="calc-plan",
            goal="Build a small CLI calculator in Python.",
        )
    )

    assert plan.plan_id == "calc-plan"
    assert len(plan.tasks) == 2
    assert plan.tasks[0].owner == AgentRole.FORGE
    assert plan.tasks[1].depends_on == ["T-001"]
    assert result.model == "openai/gpt-oss-20b"


def test_atlas_planner_rejects_short_goal_and_invalid_output() -> None:
    def respond(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart("not valid json")])

    gateway = _make_gateway(FunctionModel(respond))
    planner = AtlasPlanner(gateway)

    with pytest.raises(PlanningError, match="at least 5 characters"):
        asyncio.run(planner.decompose_goal(plan_id="short", goal="hi"))

    with pytest.raises(PlanningError, match="ATLAS failed to decompose goal"):
        asyncio.run(planner.decompose_goal(plan_id="bad-out", goal="Build a valid web service"))


def test_build_delegation_message_uses_phase4_handoff_envelope() -> None:
    task = TaskItem(
        task_id="T-002",
        title="Implement parser",
        description="Build recursive parser.",
        owner=AgentRole.FORGE,
        acceptance_criteria=["Parser handles nested expressions"],
        depends_on=["T-001"],
        status=TaskStatus.READY,
    )
    envelope, rendered = build_delegation_message(
        task,
        plan_id="demo-plan",
        correlation_id="corr-123",
        recipient_agent_name="FORGE",
        handoff_id="handoff-t002",
    )
    assert envelope.handoff_type == HandoffType.TASK_ASSIGNMENT
    assert envelope.from_role == AgentRole.ATLAS
    assert envelope.to_role == AgentRole.FORGE
    assert rendered.startswith("@FORGE ")

    parsed = parse_band_message(rendered)
    assert parsed.handoff_id == "handoff-t002"
    assert parsed.details["task_id"] == "T-002"
    assert parsed.details["plan_id"] == "demo-plan"


def test_delegate_task_via_band_success_and_rollback(tmp_path: Path) -> None:
    store = TaskStore(tmp_path)
    plan = TaskPlan(
        plan_id="band-demo",
        goal="Test BAND task delegation",
        tasks=[
            TaskItem(
                task_id="T-001",
                title="Implement endpoint",
                description="Build health endpoint.",
                owner=AgentRole.FORGE,
                acceptance_criteria=["GET /health returns 200"],
            )
        ],
    )
    store.save(plan)
    tracker = TaskTracker(plan, store=store)
    tracker.refresh_ready()

    # Failure rolls back READY status and redacts secrets
    failing_transport = _FakeBandTransport(fail=True)
    with pytest.raises(PlanningError) as exc_info:
        asyncio.run(
            delegate_task_via_band(
                tracker=tracker,
                task_id="T-001",
                transport=failing_transport,
                room_id="room-1",
                correlation_id="corr-fail",
                extra_secrets=("gsk_secret_token_123",),
            )
        )
    assert "gsk_secret_token_123" not in str(exc_info.value)
    assert tracker.plan.get_task("T-001").status == TaskStatus.READY
    assert store.load("band-demo").get_task("T-001").status == TaskStatus.READY

    # Success transitions to ASSIGNED and records BAND message_id
    ok_transport = _FakeBandTransport(fail=False)
    receipt = asyncio.run(
        delegate_task_via_band(
            tracker=tracker,
            task_id="T-001",
            transport=ok_transport,
            room_id="room-1",
            correlation_id="corr-ok",
            recipient_agent_name="FORGE",
            mention_ids=("agent-forge-id",),
        )
    )
    assert receipt.message_id == "msg-band-001"
    assert receipt.owner == AgentRole.FORGE
    assert tracker.plan.get_task("T-001").status == TaskStatus.ASSIGNED
    assert store.load("band-demo").get_task("T-001").status == TaskStatus.ASSIGNED
    assert len(ok_transport.sent) == 1
    assert ok_transport.sent[0][2] == ("agent-forge-id",)


def test_verify_planning_live_groq_helper_reads_real_inference_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """_run_live_groq_plan reads InferenceResult.total_tokens and duration_seconds cleanly."""
    from scripts.planning.verify_planning import _run_live_groq_plan

    draft_payload = {
        "summary": "Calculator plan.",
        "tasks": [
            {
                "task_id": "T-001",
                "title": "Build calculator",
                "description": "Implement add/sub/mul/div with zero division handling.",
                "owner": "FORGE",
                "acceptance_criteria": ["Pytest passes"],
                "depends_on": [],
            }
        ],
    }

    def respond(_messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if info.output_tools:
            return ModelResponse(
                parts=[ToolCallPart(info.output_tools[0].name, json.dumps(draft_payload))]
            )
        return ModelResponse(parts=[TextPart(json.dumps(draft_payload))])

    cfg = GroqInferenceConfig(
        api_key=SecretStr("gsk_test_dummy_key_000000000000"),
        max_output_tokens=2048,
    )
    monkeypatch.setattr(
        "scripts.planning.verify_planning.load_inference_config", lambda *a, **kw: cfg
    )
    monkeypatch.setattr(
        "scripts.planning.verify_planning.InferenceGateway",
        lambda c: _make_gateway(FunctionModel(respond)),
    )

    out = asyncio.run(_run_live_groq_plan(tmp_path, dotenv_rel=".env", keep=False))
    assert out["status"] == "LIVE_VERIFIED"
    assert out["model"] == "openai/gpt-oss-20b"
    assert out["task_count"] == 1
    assert "total_tokens" in out
    assert isinstance(out["duration_seconds"], float)


def test_atlas_planner_injects_max_tasks_and_rejects_oversized_plan() -> None:
    seen_prompts: list[str] = []
    oversized = {
        "summary": "Too many tasks.",
        "tasks": [
            {
                "task_id": f"T-00{i}",
                "title": f"Task {i}",
                "description": "Concrete step.",
                "owner": "FORGE",
                "acceptance_criteria": ["Done"],
                "depends_on": [],
            }
            for i in range(1, 5)
        ],
    }

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen_prompts.append(str(messages))
        if info.output_tools:
            return ModelResponse(
                parts=[ToolCallPart(info.output_tools[0].name, json.dumps(oversized))]
            )
        return ModelResponse(parts=[TextPart(json.dumps(oversized))])

    gateway = _make_gateway(FunctionModel(respond))
    planner = AtlasPlanner(gateway, max_tasks=3)
    with pytest.raises(PlanningError, match="exceeding max_tasks=3"):
        asyncio.run(
            planner.decompose_goal(
                plan_id="cap-test",
                goal="Build a small pure-Python utility module.",
            )
        )
    assert any("do NOT exceed 3 tasks" in p for p in seen_prompts)
