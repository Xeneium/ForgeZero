"""Unit tests for Phase 7 SentinelTestGenerator and AST sanity hygiene."""

from __future__ import annotations

import asyncio
import hashlib
import json

import pytest
from pydantic import SecretStr
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from forgezero.agents.roles import AgentRole
from forgezero.inference.config import GroqInferenceConfig
from forgezero.inference.gateway import InferenceGateway
from forgezero.planning.models import TaskItem
from forgezero.verification.test_generator import (
    SentinelTestGenerator,
    TestGenerationError,
    validate_generated_test_code,
)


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


def _sample_task() -> TaskItem:
    return TaskItem(
        task_id="T-001",
        title="Implement adder",
        description="Provide add(a, b) returning sum.",
        owner=AgentRole.FORGE,
        acceptance_criteria=["add(2, 3) returns 5", "add(-1, 1) returns 0"],
    )


def test_sentinel_test_generator_produces_hashed_suite() -> None:
    test_code = "from calc import add\n\n\ndef test_add() -> None:\n    assert add(2, 3) == 5\n"
    payload = {
        "test_filename": "test_calc_acceptance.py",
        "test_code": test_code,
        "criteria_covered": ["add(2, 3) returns 5"],
    }

    def respond(_messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        assert info.output_tools
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, json.dumps(payload))])

    gen = SentinelTestGenerator(_make_gateway(FunctionModel(respond)))
    suite, result = asyncio.run(
        gen.generate_for_task(
            task=_sample_task(),
            public_interface="calc.py: add(a: int, b: int) -> int",
        )
    )
    assert suite.test_filename == "test_calc_acceptance.py"
    assert suite.code_sha256 == hashlib.sha256(test_code.encode("utf-8")).hexdigest()
    assert result.model == "openai/gpt-oss-20b"


@pytest.mark.parametrize(
    ("bad_code", "match"),
    [
        ("def test_bad( -> None:\n    pass\n", "invalid Python syntax"),
        ("def helper() -> int:\n    return 1\n", r"at least one 'test_\*'"),
        ("import socket\ndef test_net() -> None:\n    pass\n", "Disallowed import"),
        ("import urllib.request\ndef test_net() -> None:\n    pass\n", "Disallowed import"),
        ("import os\ndef test_cmd() -> None:\n    os.system('echo hi')\n", "os.system"),
        ("def test_eval() -> None:\n    eval('1+1')\n", "Disallowed call"),
        ("def test_env() -> None:\n    p = '.env'\n    assert p\n", ".env"),
    ],
)
def test_validate_generated_test_code_rejects_unsafe_or_invalid(bad_code: str, match: str) -> None:
    with pytest.raises(TestGenerationError, match=match):
        validate_generated_test_code(bad_code)


def test_generator_rejects_unsafe_llm_output() -> None:
    payload = {
        "test_filename": "test_evil_acceptance.py",
        "test_code": "import socket\ndef test_net() -> None:\n    assert True\n",
        "criteria_covered": ["c1"],
    }

    def respond(_messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, json.dumps(payload))])

    gen = SentinelTestGenerator(_make_gateway(FunctionModel(respond)))
    with pytest.raises(TestGenerationError, match="Disallowed import"):
        asyncio.run(gen.generate_for_task(task=_sample_task()))


def test_generator_retries_invalid_syntax_once() -> None:
    calls = 0

    def respond(_messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal calls
        calls += 1
        code = "def test_bad(:\n pass" if calls == 1 else "def test_ok():\n    assert True\n"
        payload = {
            "test_filename": "test_acceptance.py",
            "test_code": code,
            "criteria_covered": ["criterion"],
        }
        assert info.output_tools
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, json.dumps(payload))])

    gateway = _make_gateway(FunctionModel(respond))
    gen = SentinelTestGenerator(gateway)
    suite, _ = asyncio.run(gen.generate_for_task(task=_sample_task()))
    assert calls == 2
    assert gateway.budget.snapshot().requests_attempted == 2
    assert "test_ok" in suite.test_code


def test_generator_stops_after_two_invalid_syntax_results() -> None:
    calls = 0

    def respond(_messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal calls
        calls += 1
        assert info.output_tools
        payload = {
            "test_filename": "test_acceptance.py",
            "test_code": "def test_invalid(:\n pass",
            "criteria_covered": ["criterion"],
        }
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, json.dumps(payload))])

    gateway = _make_gateway(FunctionModel(respond))
    gen = SentinelTestGenerator(gateway)
    with pytest.raises(TestGenerationError, match="invalid Python syntax"):
        asyncio.run(gen.generate_for_task(task=_sample_task()))
    assert calls == 2
    assert gateway.budget.snapshot().requests_attempted == 2
