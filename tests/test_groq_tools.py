"""Unit tests for Phase 2 controlled in-memory tool calling."""

import asyncio
import json

import pytest
from pydantic import BaseModel, SecretStr
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from forgezero.inference import (
    GroqInferenceConfig,
    GroqModelFactory,
    InferenceGateway,
    ToolExecutionError,
    ToolRegistry,
)


class _BoomArgs(BaseModel):
    x: int


def test_tool_registry_allowlist_validation_and_limits() -> None:
    """Registry executes allowlisted tools, validates args, and blocks unknown/excess calls."""
    registry = ToolRegistry.with_demo_multiply(max_calls_per_run=2)
    assert registry.invoke("multiply", {"a": 6, "b": 7}) == json.dumps({"result": 42})
    assert registry.calls_executed == 1

    with pytest.raises(ToolExecutionError, match="not allowlisted"):
        registry.invoke("exec_shell", {"cmd": "whoami"})

    with pytest.raises(ToolExecutionError, match="Invalid arguments"):
        registry.invoke("multiply", {"a": "not_an_int", "b": 2})

    assert registry.invoke("multiply", {"a": 3, "b": 4}) == json.dumps({"result": 12})
    with pytest.raises(ToolExecutionError, match="limit exceeded"):
        registry.invoke("multiply", {"a": 1, "b": 1})


def test_tool_failure_raises_tool_execution_error() -> None:
    """Tool exceptions are wrapped in ToolExecutionError."""
    registry = ToolRegistry(max_calls_per_run=2)
    registry.register(
        name="boom",
        description="Always fails.",
        arg_model=_BoomArgs,
        func=lambda x: 1 // 0,
    )
    with pytest.raises(ToolExecutionError, match="failed"):
        registry.invoke("boom", {"x": 1})


def test_gateway_executes_tool_call_and_associates_result() -> None:
    """Gateway handles model tool-call -> tool-result roundtrip via FunctionModel."""

    def fake_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart(tool_name="multiply", args={"a": 6, "b": 7}, tool_call_id="tc_1")
                ]
            )
        return ModelResponse(parts=[TextPart("The product is 42.")])

    async def _run() -> None:
        cfg = GroqInferenceConfig(api_key=SecretStr("gsk_synthetic_test_key_12345"))
        factory = GroqModelFactory(cfg, model_override=FunctionModel(fake_model))
        gateway = InferenceGateway(cfg, factory=factory)
        registry = ToolRegistry.with_demo_multiply(max_calls_per_run=2)

        res = await gateway.run("Multiply 6 by 7.", tools=registry)
        assert "42" in str(res.output)
        assert res.tool_calls_made == 1
        assert registry.call_log == [("multiply", {"a": 6, "b": 7}, '{"result": 42}')]
        await gateway.aclose()

    asyncio.run(_run())


class _CombinedToolOutput(BaseModel):
    result: int
    used_tool: bool


def test_gateway_combined_tool_calling_and_structured_output() -> None:
    """Combined tools + output_type executes tool call and validates structured output."""

    def combined_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart(tool_name="multiply", args={"a": 6, "b": 7}, tool_call_id="tc_2")
                ]
            )
        return ModelResponse(parts=[TextPart('{"result": 42, "used_tool": true}')])

    async def _run() -> None:
        cfg = GroqInferenceConfig(api_key=SecretStr("gsk_synthetic_test_key_12345"))
        factory = GroqModelFactory(cfg, model_override=FunctionModel(combined_model))
        gateway = InferenceGateway(cfg, factory=factory)
        registry = ToolRegistry.with_demo_multiply(max_calls_per_run=2)

        res = await gateway.run(
            "Multiply 6 by 7 and return JSON.",
            output_type=_CombinedToolOutput,
            tools=registry,
        )
        assert isinstance(res.output, _CombinedToolOutput)
        assert res.output.result == 42
        assert res.output.used_tool is True
        assert res.tool_calls_made == 1
        await gateway.aclose()

    asyncio.run(_run())
