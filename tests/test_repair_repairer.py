"""Unit tests for Phase 8 ForgeRepairer with mocked FunctionModel and real Git repo."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from pydantic import SecretStr
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from forgezero.agents.roles import AgentRole
from forgezero.inference.config import GroqInferenceConfig
from forgezero.inference.gateway import InferenceGateway
from forgezero.planning.models import TaskItem, TaskStatus
from forgezero.repair.repairer import ForgeRepairer
from forgezero.tools.git_ops import GitTools
from forgezero.tools.registry import build_role_tool_registry
from forgezero.tools.workspace import WorkspaceTools
from forgezero.verification.models import DefectItem, DefectReport, DefectSeverity


class _FakeModelFactory:
    def __init__(self, model: FunctionModel) -> None:
        self._model = model

    def get_model(self) -> FunctionModel:
        return self._model

    async def aclose(self) -> None:
        return None


def _make_gateway(model: FunctionModel) -> InferenceGateway:
    cfg = GroqInferenceConfig(
        api_key=SecretStr("gsk_test_dummy_key_000000000000"),
        max_output_tokens=2048,
    )
    return InferenceGateway(cfg, factory=_FakeModelFactory(model))  # type: ignore[arg-type]


def _sample_task_and_defect(sha: str) -> tuple[TaskItem, DefectReport]:
    task = TaskItem(
        task_id="T-001",
        title="Fix calc",
        description="Fix c_to_f formula.",
        owner=AgentRole.FORGE,
        acceptance_criteria=["c_to_f(0) == 32"],
        status=TaskStatus.CHANGES_REQUESTED,
    )
    defect = DefectReport(
        report_id="rep-1",
        task_id="T-001",
        commit_sha=sha,
        summary="c_to_f returned wrong value",
        defects=[
            DefectItem(
                defect_id="D-001",
                severity=DefectSeverity.HIGH,
                source_check="pytest",
                criterion_ref="T-001",
                summary="FAILED test_c_to_f",
                evidence_excerpt="AssertionError: 0 != 32",
            )
        ],
        reproduction_command="pytest -q",
    )
    return task, defect


def test_forge_repairer_commits_new_sha_and_detects_no_change_and_mismatch(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git = GitTools(repo, workspace_root=tmp_path)
    ws = WorkspaceTools(repo, workspace_root=tmp_path)
    git.init_repo()
    ws.write_file("calc.py", "def c_to_f(c: float) -> float:\n    return c\n")
    sha_a = str(git.git_commit("Commit A")["commit_sha"])

    task, defect = _sample_task_and_defect(sha_a)
    forge_tools = build_role_tool_registry(
        AgentRole.FORGE,
        task_workspace=repo,
        workspace_root=tmp_path,
    )

    # 1. Valid repair advances HEAD
    def respond_fix(_messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        ws.write_file("calc.py", "def c_to_f(c: float) -> float:\n    return (c * 9 / 5) + 32\n")
        c_res = git.git_commit("Commit B fix")
        new_sha = str(c_res["commit_sha"])
        payload = {
            "summary": "Fixed c_to_f formula.",
            "root_cause": "Missing scale and offset.",
            "commit_sha": new_sha,
        }
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, json.dumps(payload))])

    rep1 = ForgeRepairer(
        gateway=_make_gateway(FunctionModel(respond_fix)),
        git_tools=git,
        forge_tools=forge_tools,
    )
    out1 = asyncio.run(
        rep1.attempt_repair(
            task=task,
            base_commit_sha=sha_a,
            defect_report=defect,
            attempt_number=1,
        )
    )
    assert out1.error is None
    assert out1.no_change is False
    assert out1.new_commit_sha is not None and out1.new_commit_sha != sha_a

    # 2. Unchanged HEAD returns no_change=True
    sha_b = out1.new_commit_sha

    def respond_noop(_messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        payload = {
            "summary": "No changes made.",
            "root_cause": "Unclear.",
            "commit_sha": None,
        }
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, json.dumps(payload))])

    rep2 = ForgeRepairer(
        gateway=_make_gateway(FunctionModel(respond_noop)),
        git_tools=git,
        forge_tools=forge_tools,
    )
    out2 = asyncio.run(
        rep2.attempt_repair(
            task=task,
            base_commit_sha=sha_b,
            defect_report=defect,
            attempt_number=1,
        )
    )
    assert out2.no_change is True

    # 3. Mismatched claimed commit_sha is rejected
    def respond_mismatch(_messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        ws.write_file("calc.py", "def c_to_f(c: float) -> float:\n    return (c * 9/5) + 32.0\n")
        git.git_commit("Commit C")
        payload = {
            "summary": "Fixed.",
            "root_cause": "Scale.",
            "commit_sha": "deadbeef",
        }
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, json.dumps(payload))])

    rep3 = ForgeRepairer(
        gateway=_make_gateway(FunctionModel(respond_mismatch)),
        git_tools=git,
        forge_tools=forge_tools,
    )
    out3 = asyncio.run(
        rep3.attempt_repair(
            task=task,
            base_commit_sha=sha_b,
            defect_report=defect,
            attempt_number=1,
        )
    )
    assert out3.error is not None and "does not match actual Git HEAD" in out3.error


def test_forge_repairer_redacts_secrets_in_errors(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git = GitTools(repo, workspace_root=tmp_path)
    ws = WorkspaceTools(repo, workspace_root=tmp_path)
    git.init_repo()
    ws.write_file("calc.py", "x = 1\n")
    sha_a = str(git.git_commit("Initial")["commit_sha"])
    task, defect = _sample_task_and_defect(sha_a)
    forge_tools = build_role_tool_registry(
        AgentRole.FORGE,
        task_workspace=repo,
        workspace_root=tmp_path,
    )

    def respond_boom(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        raise RuntimeError("boom with gsk_canary_secret_123456")

    rep = ForgeRepairer(
        gateway=_make_gateway(FunctionModel(respond_boom)),
        git_tools=git,
        forge_tools=forge_tools,
        extra_secrets=("gsk_canary_secret_123456",),
    )
    out = asyncio.run(
        rep.attempt_repair(
            task=task,
            base_commit_sha=sha_a,
            defect_report=defect,
            attempt_number=1,
        )
    )
    assert out.error is not None
    assert "gsk_canary_secret_123456" not in out.error
