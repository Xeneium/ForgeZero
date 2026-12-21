"""Unit/integration tests for Phase 9 ProductionRehearsalRunner (mocks strictly in tests/)."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

from forgezero.agents.release_roles import ReleaseRole
from forgezero.agents.roles import AgentRole, default_team_specs
from forgezero.band.credentials import AgentCredentialRecord
from forgezero.band.transport import ConnectionState
from forgezero.inference.config import GroqInferenceConfig
from forgezero.inference.gateway import InferenceGateway
from forgezero.rehearsal import ProductionRehearsalRunner, RehearsalConfig, RehearsalState
from forgezero.rehearsal.extended_team import PREFIX, ExtendedTeam
from forgezero.sandbox import SandboxController, SandboxExecutionResult
from forgezero.sandbox_policy import SandboxPolicy
from forgezero.tools.git_ops import GitTools
from forgezero.tools.workspace import WorkspaceTools


class _InMemoryBandRoomBus:
    """Test-only in-memory BAND room bus (lives strictly inside tests/)."""

    def __init__(self) -> None:
        self.subscribers: dict[str, Callable[[Any], Awaitable[None]]] = {}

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
        for sub_id, cb in list(self.subscribers.items()):
            if sub_id != sender_id:
                if f"\n{PREFIX}" in content:
                    await cb(event | {"sender_id": "unexpected-sender"})
                    await cb(event | {"chat_room_id": "unrelated-room"})
                    await cb(event | {"content": content.replace(PREFIX, f"{PREFIX}old-")})
                await cb(event)
                if f"\n{PREFIX}" in content:
                    await cb(event)
        return msg_id


class _InMemoryBandTransport:
    """Test-only transport double (lives strictly inside tests/)."""

    def __init__(self, agent_id: str, bus: _InMemoryBandRoomBus) -> None:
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
        self.closed = True
        self._state = ConnectionState.DISCONNECTED


class _FakeModelFactory:
    def __init__(self, model: FunctionModel) -> None:
        self._model = model

    def get_model(self) -> FunctionModel:
        return self._model

    async def aclose(self) -> None:
        return None


def _make_creds() -> dict[AgentRole, AgentCredentialRecord]:
    specs = default_team_specs()
    return {
        AgentRole.ATLAS: AgentCredentialRecord(
            agent_name=specs[AgentRole.ATLAS].agent_name,
            agent_id="id-atlas",
            api_key=SecretStr("band_dummy_atlas_key_0000"),
            rest_url="https://app.band.ai",
        ),
        AgentRole.FORGE: AgentCredentialRecord(
            agent_name=specs[AgentRole.FORGE].agent_name,
            agent_id="id-forge",
            api_key=SecretStr("band_dummy_forge_key_0000"),
            rest_url="https://app.band.ai",
        ),
        AgentRole.SENTINEL: AgentCredentialRecord(
            agent_name=specs[AgentRole.SENTINEL].agent_name,
            agent_id="id-sentinel",
            api_key=SecretStr("band_dummy_sentinel_key_0000"),
            rest_url="https://app.band.ai",
        ),
    }


def test_production_runner_rejects_mock_transport_by_default(tmp_path: Path) -> None:
    bus = _InMemoryBandRoomBus()
    creds = _make_creds()
    transports = {r: _InMemoryBandTransport(creds[r].agent_id, bus) for r in AgentRole}
    cfg = GroqInferenceConfig(api_key=SecretStr("gsk_test_dummy_key_000000000000"))
    gw = InferenceGateway(
        cfg,
        factory=_FakeModelFactory(FunctionModel(lambda m, i: ModelResponse(parts=[]))),  # type: ignore[arg-type]
    )
    with pytest.raises(TypeError, match="real BandAgentTransport"):
        ProductionRehearsalRunner(
            config=RehearsalConfig(
                run_id="reh-failclosed",
                spec_text="Build a standard-library ledger module with tests.",
            ),
            workspace_root=tmp_path,
            room_id="room-1",
            operator_sender_id="op-1",
            gateway=gw,
            credentials=creds,
            transports=transports,
            sandbox_controller=SandboxController(tmp_path),
            allow_test_transport=False,
        )


@pytest.mark.parametrize(
    "mode",
    ["legacy", "six-roles", "stale-review", "missing-dependency-review", "closed", "restart"],
)
def test_rehearsal_orchestrator_organic_defect_repair_and_audit(tmp_path: Path, mode: str) -> None:
    """UNIT TESTED: full flow with organic Commit A rejection -> FORGE repair -> audit."""
    bus = _InMemoryBandRoomBus()
    creds = _make_creds()
    transports = {r: _InMemoryBandTransport(creds[r].agent_id, bus) for r in AgentRole}
    run_id = "reh-unit-01"
    repo_dir = tmp_path / ".forgezero" / "tmp" / f"phase9_rehearsal_{run_id}" / "repo"

    state = {"forge_impl_done": False}
    image = "sha256:" + "a" * 64
    extra_transports = {}
    extended = None
    if mode != "legacy":
        extra_credentials = {
            role: AgentCredentialRecord(
                agent_name=role.agent_name,
                agent_id=f"seat-{role.value}",
                api_key=SecretStr(f"fixture-credential-{role.value}"),
                rest_url="https://app.band.ai",
            )
            for role in ReleaseRole
        }
        extra_transports = {
            role: _InMemoryBandTransport(credential.agent_id, bus)
            for role, credential in extra_credentials.items()
        }
        extended = ExtendedTeam(
            credentials=extra_credentials,
            transports=extra_transports,  # type: ignore[arg-type]
            verified_image=image,
        )

    def respond(_messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        assert info.output_tools
        tool_name = info.output_tools[0].name
        schema_props = info.output_tools[0].parameters_json_schema.get("properties", {})
        prompt = next(
            str(part.content)
            for message in reversed(_messages)
            if isinstance(message, ModelRequest)
            for part in message.parts
            if isinstance(part, UserPromptPart)
        )

        if "requirements" in schema_props:
            assert not info.function_tools
            payload = {
                "requirements": ["REQ-1: value() returns 42"],
                "acceptance_criteria": ["Call value() and compare the result to 42"],
            }
            return ModelResponse(parts=[ToolCallPart(tool_name, json.dumps(payload))])

        if "evidence_id" in schema_props:
            assert not info.function_tools
            data = json.loads(prompt)
            checks = data.get("checks", data)
            payload = {
                "verdict": "APPROVED",
                "commit_sha": checks["commit_sha"],
                "evidence_id": (
                    "0" * 64
                    if mode == "stale-review" and "checks" in data
                    else checks["evidence_id"]
                ),
                "evidence": ["Reviewed the fixture evidence."],
            }
            return ModelResponse(parts=[ToolCallPart(tool_name, json.dumps(payload))])

        if "tasks" in schema_props:
            if extended:
                assert "REQ-1" in prompt
            # ATLAS TaskPlanDraft
            payload = {
                "summary": "Single implementation task for ledger.",
                "tasks": [
                    {
                        "task_id": "T-001",
                        "title": "Implement ledger module",
                        "description": "Implement parse_csv_entries in ledger.py.",
                        "owner": "FORGE",
                        "acceptance_criteria": ["Rejects negative amounts with ValueError"],
                        "depends_on": [],
                    }
                ],
            }
            return ModelResponse(parts=[ToolCallPart(tool_name, json.dumps(payload))])

        if "test_code" in schema_props:
            if extended:
                assert "REQ-1" in prompt
            # SENTINEL GeneratedTestDraft
            payload = {
                "test_filename": "test_ledger_acc.py",
                "test_code": (
                    "from ledger import value\n\n\n"
                    "def test_ok() -> None:\n"
                    "    assert value() == 42\n"
                ),
                "criteria_covered": ["Rejects negative amounts with ValueError"],
            }
            return ModelResponse(parts=[ToolCallPart(tool_name, json.dumps(payload))])

        if "root_cause" in schema_props:
            # FORGE RepairDecisionDraft
            git = GitTools(repo_dir, workspace_root=tmp_path)
            ws = WorkspaceTools(repo_dir, workspace_root=tmp_path)
            ws.write_file("ledger.py", "def value() -> int:\n    return 42\n")
            c_res = git.git_commit("Commit B fixed")
            payload = {
                "summary": "Fixed return value to 42.",
                "root_cause": "Returned 0 instead of 42.",
                "commit_sha": str(c_res["commit_sha"]),
            }
            return ModelResponse(parts=[ToolCallPart(tool_name, json.dumps(payload))])

        # FORGE ForgeImplementationDraft (initially buggy!)
        state["forge_impl_done"] = True
        git = GitTools(repo_dir, workspace_root=tmp_path)
        ws = WorkspaceTools(repo_dir, workspace_root=tmp_path)
        ws.write_file("ledger.py", "def value() -> int:\n    return 0\n")
        if mode == "missing-dependency-review":
            ws.write_file("requirements.txt", "unreviewed-dependency==1.0\n")
        c_res = git.git_commit("Commit A buggy")
        payload = {
            "summary": "Initial ledger implementation.",
            "commit_sha": str(c_res["commit_sha"]),
        }
        return ModelResponse(parts=[ToolCallPart(tool_name, json.dumps(payload))])

    cfg = GroqInferenceConfig(
        api_key=SecretStr("gsk_test_dummy_key_000000000000"),
        max_requests_per_run=20,
        max_tokens_per_run=50000,
    )
    gw = InferenceGateway(
        cfg,
        factory=_FakeModelFactory(FunctionModel(respond)),  # type: ignore[arg-type]
    )

    ctrl = SandboxController(
        tmp_path, policy=SandboxPolicy(allow_execution=mode != "closed", image=image)
    )

    def fake_run(
        task_workspace: str | Path,
        operation: str,
        args: tuple[str, ...] | list[str] = (),
        **kwargs: object,
    ) -> SandboxExecutionResult:
        assert mode not in {"closed", "restart"}, "Unverified or ambiguous work must stop"
        if operation == "python_version":
            return SandboxExecutionResult(
                exit_code=0,
                stdout="Python 3.13.18\n",
                stderr="",
                truncated=False,
                timed_out=False,
                cleanup_ok=True,
                container_name="mock-pf",
                command=("docker", "run"),
            )
        if operation == "pytest":
            code = (Path(task_workspace) / "ledger.py").read_text(encoding="utf-8")
            if "return 42" in code:
                return SandboxExecutionResult(
                    exit_code=0,
                    stdout="1 passed\n",
                    stderr="",
                    truncated=False,
                    timed_out=False,
                    cleanup_ok=True,
                    container_name="mock-pt-ok",
                    command=("docker", "run"),
                )
            return SandboxExecutionResult(
                exit_code=1,
                stdout="FAILED .sentinel_tests/test_ledger_acc.py::test_ok\n",
                stderr="AssertionError: 0 != 42\n",
                truncated=False,
                timed_out=False,
                cleanup_ok=True,
                container_name="mock-pt-fail",
                command=("docker", "run"),
            )
        return SandboxExecutionResult(
            exit_code=0,
            stdout="All checks passed!\n",
            stderr="",
            truncated=False,
            timed_out=False,
            cleanup_ok=True,
            container_name="mock-rf",
            command=("docker", "run"),
        )

    ctrl.run = fake_run  # type: ignore[method-assign]

    async def dispatch_op(room_id: str, content: str, mention_ids: tuple[str, ...]) -> str:
        return await bus.publish(
            sender_id="op-human-1",
            room_id=room_id,
            content=content,
            mentions=mention_ids,
        )

    runner = ProductionRehearsalRunner(
        config=RehearsalConfig(
            run_id=run_id,
            spec_text="Build a standard-library ledger module returning value() == 42.",
            max_repair_attempts=2,
        ),
        workspace_root=tmp_path,
        room_id="room-reh-1",
        operator_sender_id="op-human-1",
        gateway=gw,
        credentials=creds,
        transports=transports,
        sandbox_controller=ctrl,
        allow_test_transport=True,
        execution_mode="unit_test_mocked",
        keep_workspace=True,
        extended_team=extended,
    )
    if mode == "restart":
        journal = tmp_path / ".forgezero" / "reports" / f"extended-{run_id}.jsonl"
        journal.parent.mkdir(parents=True)
        journal.write_text('{"status":"STARTED"}\n')
        repo_dir.mkdir(parents=True)
        (repo_dir / "preserved.txt").write_text("partial evidence")
    out = asyncio.run(runner.execute(dispatch_operator_message=dispatch_op))

    if mode in {"closed", "restart"}:
        assert out.report.final_state in {RehearsalState.EXECUTION_BLOCKED, RehearsalState.FAILED}
        assert out.usage.total_requests == 0
        assert not bus.subscribers
        if mode == "restart":
            assert (repo_dir / "preserved.txt").read_text() == "partial evidence"
            assert journal.read_text() == '{"status":"STARTED"}\n'
        return

    if mode in {"stale-review", "missing-dependency-review"}:
        assert out.report.final_state == RehearsalState.EXECUTION_BLOCKED
        assert extended is not None and extended.artifact is None
        assert all(transport.closed for transport in extra_transports.values())
        return
    assert out.report.final_state == RehearsalState.HANDOVER_READY, out.report.failure_reason
    if extended:
        assert extended.artifact is not None
        assert (tmp_path / extended.artifact / "ledger.py").read_text() == (
            "def value() -> int:\n    return 42\n"
        )
        assert all(transport.closed for transport in extra_transports.values())
        journal = (tmp_path / ".forgezero" / "reports" / f"extended-{run_id}.jsonl").read_text()
        assert all(role.value in journal for role in ReleaseRole)
        assert out.report.final_commit_sha in journal
        assert "fixture-credential" not in journal
        assert out.usage.total_requests >= 7
    assert out.report.autonomous_clean is False  # unit test transport never claims live!
    assert out.report.organic_defects_detected == 1
    assert out.report.organic_repairs_completed == 1
    assert out.report.post_run_audit.passed is True
    assert out.report.clean_shutdown is True
    assert out.report.allow_execution_default is False
    assert all(t.closed for t in transports.values())
    assert out.manifest is not None
    assert out.transcript.source == "band-sdk-transcript"
    assert out.transcript.band_desktop_export is False
    assert out.usage.total_requests >= 4
    assert out.usage.by_agent["ATLAS"].requests_succeeded >= 1
    assert out.usage.by_agent["FORGE"].requests_succeeded >= 2
    assert out.usage.by_agent["SENTINEL"].requests_succeeded >= 1
    assert SandboxPolicy().allow_execution is False


def _make_basic_runner(
    tmp_path: Path,
    *,
    run_id: str = "reh-sec-01",
    max_inbox_size: int = 4,
    sender_rate_limit: int = 3,
    sender_rate_window_seconds: float = 10.0,
) -> tuple[ProductionRehearsalRunner, _InMemoryBandRoomBus, dict[AgentRole, AgentCredentialRecord]]:
    from forgezero.band.events import BoundedDeduplicator

    bus = _InMemoryBandRoomBus()
    creds = _make_creds()
    transports = {r: _InMemoryBandTransport(creds[r].agent_id, bus) for r in AgentRole}
    cfg = GroqInferenceConfig(api_key=SecretStr("gsk_test_dummy_key_000000000000"))
    gw = InferenceGateway(
        cfg,
        factory=_FakeModelFactory(FunctionModel(lambda m, i: ModelResponse(parts=[]))),  # type: ignore[arg-type]
    )
    runner = ProductionRehearsalRunner(
        config=RehearsalConfig(
            run_id=run_id,
            spec_text="Build a standard-library ledger module with tests.",
        ),
        workspace_root=tmp_path,
        room_id="room-sec",
        operator_sender_id="op-1",
        gateway=gw,
        credentials=creds,
        transports=transports,
        sandbox_controller=SandboxController(tmp_path),
        allow_test_transport=True,
        execution_mode="unit_test_mocked",
        max_inbox_size=max_inbox_size,
        sender_rate_limit=sender_rate_limit,
        sender_rate_window_seconds=sender_rate_window_seconds,
    )
    for role in AgentRole:
        runner.dedups[role] = BoundedDeduplicator(max_entries=128)
    return runner, bus, creds


def test_inbound_queue_bounds_rate_limit_cancellation_and_recovery(tmp_path: Path) -> None:
    """FZ-02: mentions filtered, per-sender rate limited, overflow fails closed, cancel safe."""
    import time as _time

    runner, _, creds = _make_basic_runner(
        tmp_path, max_inbox_size=3, sender_rate_limit=2, sender_rate_window_seconds=10.0
    )
    forge_handler = runner._make_inbound_handler(AgentRole.FORGE)  # noqa: SLF001

    async def _run() -> None:
        # Unmentioned peer chatter is ignored before queueing or rate-limiting.
        await forge_handler(
            {
                "id": "chatter-1",
                "chat_room_id": "room-sec",
                "sender_id": creds[AgentRole.ATLAS].agent_id,
                "content": "hello unrelated room message",
                "mentions": [],
            }
        )
        assert runner.inboxes[AgentRole.FORGE].qsize() == 0

        # Substring-spoofed mention name is ignored.
        await forge_handler(
            {
                "id": "spoof-mention",
                "chat_room_id": "room-sec",
                "sender_id": creds[AgentRole.ATLAS].agent_id,
                "content": "@forgezero_forge_evil look here",
                "mentions": [],
            }
        )
        assert runner.inboxes[AgentRole.FORGE].qsize() == 0

        # Flood from SENTINEL is capped at sender_rate_limit=2 without blocking ATLAS.
        for i in range(5):
            await forge_handler(
                {
                    "id": f"flood-{i}",
                    "chat_room_id": "room-sec",
                    "sender_id": creds[AgentRole.SENTINEL].agent_id,
                    "content": "@forgezero_forge spam",
                    "mentions": [{"id": creds[AgentRole.FORGE].agent_id}],
                }
            )
        assert runner._rate_limited_events == 3  # noqa: SLF001
        assert runner.inboxes[AgentRole.FORGE].qsize() == 2
        assert runner._inbox_overflow is False  # noqa: SLF001
        # Rate-limited message IDs were not poisoned into deduplicator.
        assert runner.dedups[AgentRole.FORGE].contains("flood-4") is False

        # Legitimate message from ATLAS still enters queue.
        await forge_handler(
            {
                "id": "atlas-valid",
                "chat_room_id": "room-sec",
                "sender_id": creds[AgentRole.ATLAS].agent_id,
                "content": "@forgezero_forge valid task",
                "mentions": [{"id": creds[AgentRole.FORGE].agent_id}],
            }
        )
        assert runner.inboxes[AgentRole.FORGE].qsize() == 3

        # Next distinct message overflows max_inbox_size=3 and fails closed.
        await forge_handler(
            {
                "id": "atlas-overflow",
                "chat_room_id": "room-sec",
                "sender_id": creds[AgentRole.ATLAS].agent_id,
                "content": "@forgezero_forge overflow",
                "mentions": [{"id": creds[AgentRole.FORGE].agent_id}],
            }
        )
        assert runner._inbox_overflow is True  # noqa: SLF001
        with pytest.raises(RuntimeError, match="inbox capacity exceeded"):
            await runner._wait_for_operator_spec(_time.monotonic() + 1.0)  # noqa: SLF001

        # Cancellation leaves no lingering wait errors.
        runner._inbox_overflow = False  # noqa: SLF001
        wait_task = asyncio.create_task(
            runner._wait_for_operator_spec(_time.monotonic() + 5.0)  # noqa: SLF001
        )
        await asyncio.sleep(0.01)
        wait_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await wait_task

    asyncio.run(_run())


def test_wait_for_handoff_binds_run_task_sender_commit_message_and_replay(tmp_path: Path) -> None:
    """FZ-03: stale, cross-run, cross-task, wrong-sender, wrong-commit, duplicate handoffs fail."""
    import time as _time

    from forgezero.agents.handoffs import HandoffEnvelope, render_band_message
    from forgezero.agents.permissions import HandoffType
    from forgezero.band.events import InboundBandMessage
    from forgezero.rehearsal.orchestrator import _build_correlation_id

    runner, _, creds = _make_basic_runner(tmp_path, run_id="reh-bind-01", max_inbox_size=16)
    commit_ok = "a" * 40
    commit_bad = "b" * 40
    corr = _build_correlation_id("reh-bind-01", "T-001")
    expected = HandoffEnvelope.model_validate(
        {
            "handoff_id": "p9-expected-01",
            "correlation_id": corr,
            "hop_count": 2,
            "handoff_type": HandoffType.IMPLEMENTATION_SUBMISSION.value,
            "from_role": AgentRole.FORGE.value,
            "to_role": AgentRole.SENTINEL.value,
            "coordination_only": False,
            "summary": "Submitted commit",
            "details": {"task_id": "T-001", "commit_sha": commit_ok},
            "evidence_refs": [f"commit:{commit_ok[:12]}"],
        },
        context={"allow_verified_execution": True},
    )
    rendered_ok = render_band_message(expected, recipient_agent_name="forgezero_sentinel")
    runner._sent_handoffs[expected.handoff_id] = ("msg-exact-1", rendered_ok)  # noqa: SLF001

    def _msg(
        mid: str,
        sender_id: str,
        env: HandoffEnvelope,
        *,
        content: str | None = None,
    ) -> InboundBandMessage:
        return InboundBandMessage(
            message_id=mid,
            room_id="room-sec",
            sender_id=sender_id,
            sender_name=None,
            content=content or render_band_message(env, recipient_agent_name="forgezero_sentinel"),
            mentions=(creds[AgentRole.SENTINEL].agent_id,),
        )

    async def _run() -> None:
        inbox = runner.inboxes[AgentRole.SENTINEL]
        # Wrong run / correlation
        env_wrong_corr = expected.model_copy(
            update={"correlation_id": _build_correlation_id("other-run", "T-001")}
        )
        await inbox.put(_msg("msg-exact-1", creds[AgentRole.FORGE].agent_id, env_wrong_corr))
        # Wrong task
        env_wrong_task = expected.model_copy(
            update={"details": {"task_id": "T-999", "commit_sha": commit_ok}}
        )
        await inbox.put(_msg("msg-exact-1", creds[AgentRole.FORGE].agent_id, env_wrong_task))
        # Wrong commit
        env_wrong_commit = expected.model_copy(
            update={
                "details": {"task_id": "T-001", "commit_sha": commit_bad},
                "evidence_refs": [f"commit:{commit_bad[:12]}"],
            }
        )
        await inbox.put(_msg("msg-exact-1", creds[AgentRole.FORGE].agent_id, env_wrong_commit))
        # Wrong sender
        await inbox.put(_msg("msg-exact-1", creds[AgentRole.ATLAS].agent_id, expected))
        # Wrong message_id (stale/replayed transport ID with identical envelope JSON)
        await inbox.put(_msg("msg-replay-999", creds[AgentRole.FORGE].agent_id, expected))
        # Tampered wrapper text outside JSON fence
        await inbox.put(
            _msg(
                "msg-exact-1",
                creds[AgentRole.FORGE].agent_id,
                expected,
                content=rendered_ok + "\nextra injected text",
            )
        )
        # Authentic handoff arrives last
        await inbox.put(_msg("msg-exact-1", creds[AgentRole.FORGE].agent_id, expected))

        got = await runner._wait_for_handoff(  # noqa: SLF001
            role=AgentRole.SENTINEL,
            expected_types=frozenset({HandoffType.IMPLEMENTATION_SUBMISSION}),
            expected=expected,
            expected_task_id="T-001",
            expected_commit_sha=commit_ok,
            deadline=_time.monotonic() + 2.0,
        )
        assert got == expected
        assert runner._rejected_handoffs == 6  # noqa: SLF001

        # Replaying an already-consumed handoff_id fails closed
        with pytest.raises(RuntimeError, match="already consumed"):
            await runner._wait_for_handoff(  # noqa: SLF001
                role=AgentRole.SENTINEL,
                expected_types=frozenset({HandoffType.IMPLEMENTATION_SUBMISSION}),
                expected=expected,
                deadline=_time.monotonic() + 1.0,
            )

        # Cross-run correlation ID refused upfront
        cross_run = expected.model_copy(
            update={
                "handoff_id": "p9-cross-run-1",
                "correlation_id": _build_correlation_id("other-run", "T-001"),
            }
        )
        runner._sent_handoffs[cross_run.handoff_id] = ("msg-x", rendered_ok)  # noqa: SLF001
        with pytest.raises(ValueError, match="active run"):
            await runner._wait_for_handoff(  # noqa: SLF001
                role=AgentRole.SENTINEL,
                expected_types=frozenset({HandoffType.IMPLEMENTATION_SUBMISSION}),
                expected=cross_run,
                deadline=_time.monotonic() + 1.0,
            )

    asyncio.run(_run())


def test_dependency_gate_supported_unsupported_missing_and_clean(tmp_path: Path) -> None:
    """FZ-08: ecosystem gate returns VERIFIED, FAILED, or UNKNOWN fail-closed."""
    import hashlib

    from forgezero.rehearsal.extended_team import DependencyEvidence, evaluate_dependency_gate

    snap = tmp_path / "snap"
    snap.mkdir()
    commit = "c" * 40

    # Clean pure-stdlib deliverable -> VERIFIED with coverage boundary note
    (snap / "app.py").write_text("import json\nVALUE = json.dumps({})\n", encoding="utf-8")
    clean = evaluate_dependency_gate(["app.py"], commit_sha=commit, snapshot_dir=snap)
    assert clean.status == "VERIFIED"
    assert "cannot guarantee" in clean.coverage_boundary.lower()

    # Supported manifest without evidence -> UNKNOWN
    req = snap / "uv.lock"
    req.write_text("version = 1\n", encoding="utf-8")
    req_sha = hashlib.sha256(req.read_bytes()).hexdigest()
    missing = evaluate_dependency_gate(["app.py", "uv.lock"], commit_sha=commit, snapshot_dir=snap)
    assert missing.status == "UNKNOWN"
    assert missing.supported_manifests["uv.lock"] == "python"

    # Matching VERIFIED evidence -> VERIFIED
    verified_ev = DependencyEvidence(
        commit_sha=commit,
        status="VERIFIED",
        reviewed_manifests={"uv.lock": req_sha},
        reviewer="security-reviewer",
    )
    ok = evaluate_dependency_gate(
        ["app.py", "uv.lock"],
        commit_sha=commit,
        snapshot_dir=snap,
        evidence=verified_ev,
    )
    assert ok.status == "VERIFIED"

    # Failed evidence -> FAILED
    failed_ev = verified_ev.model_copy(update={"status": "FAILED"})
    bad = evaluate_dependency_gate(
        ["app.py", "uv.lock"],
        commit_sha=commit,
        snapshot_dir=snap,
        evidence=failed_ev,
    )
    assert bad.status == "FAILED"

    # Wrong commit SHA or hash -> UNKNOWN
    stale_ev = verified_ev.model_copy(update={"commit_sha": "d" * 40})
    stale = evaluate_dependency_gate(
        ["app.py", "uv.lock"],
        commit_sha=commit,
        snapshot_dir=snap,
        evidence=stale_ev,
    )
    assert stale.status == "UNKNOWN"

    # Unsupported lockfile/vendored artifact -> UNKNOWN even with verified evidence
    (snap / "custom.lock").write_text("dep=1\n", encoding="utf-8")
    unsup = evaluate_dependency_gate(
        ["app.py", "uv.lock", "custom.lock"],
        commit_sha=commit,
        snapshot_dir=snap,
        evidence=verified_ev,
    )
    assert unsup.status == "UNKNOWN"
    assert "custom.lock" in unsup.unsupported_manifests

    # Undeclared non-stdlib Python import -> UNKNOWN
    (snap / "uses_ext.py").write_text("import nonexistent_third_party_pkg\n", encoding="utf-8")
    imp = evaluate_dependency_gate(["uses_ext.py"], commit_sha=commit, snapshot_dir=snap)
    assert imp.status == "UNKNOWN"
    assert "nonexistent_third_party_pkg" in imp.undeclared_imports
