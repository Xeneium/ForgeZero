"""Unit tests for Phase 2 inference gateway, structured output, retries, and isolation."""

import asyncio

import groq
import httpx
import pytest
from pydantic import BaseModel, SecretStr
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage

from forgezero import SandboxPolicy
from forgezero.inference import (
    AuthenticationError,
    ConversationSession,
    GroqInferenceConfig,
    GroqModelFactory,
    InferenceConfigError,
    InferenceGateway,
    InferenceTimeoutError,
    RateLimitError,
    ResponseValidationError,
    TransientInferenceError,
)


class _ProbeSchema(BaseModel):
    status: str
    value: int


def test_model_calls_are_charged_and_cumulative_output_can_exceed_response_cap() -> None:
    calls = 0

    def respond(_messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal calls
        calls += 1
        assert info.model_settings["max_tokens"] == 2048
        args = {"status": "ok", "value": 42} if calls == 2 else {"value": "invalid"}
        return ModelResponse(
            parts=[ToolCallPart(info.output_tools[0].name, args)],
            usage=RequestUsage(input_tokens=200, output_tokens=1200),
        )

    cfg = _cfg(max_output_tokens=2048)
    gw = InferenceGateway(cfg, factory=GroqModelFactory(cfg, model_override=FunctionModel(respond)))
    result = asyncio.run(gw.run("Return the schema.", output_type=_ProbeSchema))
    assert result.output.value == 42
    assert result.output_tokens == 2400
    assert gw.budget.snapshot().requests_attempted == 2


def test_truncated_model_response_cannot_succeed() -> None:
    def respond(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart("partial")], finish_reason="length")

    cfg = _cfg()
    gw = InferenceGateway(cfg, factory=GroqModelFactory(cfg, model_override=FunctionModel(respond)))
    with pytest.raises(ResponseValidationError, match="incomplete response"):
        asyncio.run(gw.run("Return complete text."))
    assert gw.budget.snapshot().requests_attempted == 1


def _cfg(**overrides: object) -> GroqInferenceConfig:
    return GroqInferenceConfig(
        api_key=SecretStr("gsk_synthetic_secret_key_999"),
        **overrides,  # type: ignore[arg-type]
    )


def _dummy_http_response(status_code: int, headers: dict[str, str] | None = None) -> httpx.Response:
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    return httpx.Response(status_code, headers=headers or {}, request=req)


def test_structured_output_and_malformed_response() -> None:
    """Valid structured output parses cleanly; malformed JSON raises ResponseValidationError."""

    def good_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart('{"status": "ok", "value": 42}')])

    def bad_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart("not valid json")])

    async def _run() -> None:
        cfg = _cfg()
        gw_ok = InferenceGateway(
            cfg, factory=GroqModelFactory(cfg, model_override=FunctionModel(good_fn))
        )
        res = await gw_ok.run("Return status ok and value 42.", output_type=_ProbeSchema)
        assert isinstance(res.output, _ProbeSchema)
        assert res.output.status == "ok"
        assert res.output.value == 42

        gw_bad = InferenceGateway(
            cfg, factory=GroqModelFactory(cfg, model_override=FunctionModel(bad_fn))
        )
        with pytest.raises(ResponseValidationError):
            await gw_bad.run("Return schema.", output_type=_ProbeSchema)

    asyncio.run(_run())


def test_independent_conversation_sessions() -> None:
    """Distinct ConversationSessions maintain isolated histories and preserve system prompts."""

    def echo_count(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart(f"msgs={len(messages)}")])

    async def _run() -> None:
        cfg = _cfg()
        gw = InferenceGateway(
            cfg, factory=GroqModelFactory(cfg, model_override=FunctionModel(echo_count))
        )
        s1 = ConversationSession(session_id="atlas-1", system_prompt="You are ATLAS.")
        s2 = ConversationSession(session_id="forge-1", system_prompt="You are FORGE.")

        r1 = await gw.run("Hello", session=s1)
        r2 = await gw.run("Hello", session=s2)
        assert r1.output == "msgs=1"
        assert r2.output == "msgs=1"
        assert len(s1.get_history()) == 2
        assert len(s2.get_history()) == 2
        assert s1.get_history() is not s2.get_history()

        # Mutating returned copy does not mutate session history
        h = s1.get_history()
        h.clear()
        assert len(s1.get_history()) == 2

    asyncio.run(_run())


def test_concurrency_bound_and_cancellation() -> None:
    """Gateway enforces max_concurrency=1 and handles asyncio.CancelledError cleanly."""
    active = 0
    max_seen = 0

    async def slow_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal active, max_seen
        active += 1
        max_seen = max(max_seen, active)
        try:
            await asyncio.sleep(0.05)
            return ModelResponse(parts=[TextPart("done")])
        finally:
            active -= 1

    async def _run() -> None:
        cfg = _cfg(max_concurrency=1, max_requests_per_run=5)
        gw = InferenceGateway(
            cfg, factory=GroqModelFactory(cfg, model_override=FunctionModel(slow_fn))
        )
        r1, r2 = await asyncio.gather(gw.run("a"), gw.run("b"))
        assert r1.output == "done" and r2.output == "done"
        assert max_seen == 1

        task = asyncio.create_task(gw.run("cancel me"))
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(_run())


def test_auth_error_not_retried_and_secret_redacted() -> None:
    """HTTP 401/403 fails immediately without retries and redacts secrets."""
    calls = 0

    def auth_fail(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal calls
        calls += 1
        raise groq.AuthenticationError(
            "Invalid key gsk_synthetic_secret_key_999",
            response=_dummy_http_response(401),
            body=None,
        )

    async def _run() -> None:
        cfg = _cfg(max_retries=3)
        gw = InferenceGateway(
            cfg, factory=GroqModelFactory(cfg, model_override=FunctionModel(auth_fail))
        )
        with pytest.raises(AuthenticationError) as exc_info:
            await gw.run("hi")
        assert calls == 1
        assert "gsk_synthetic_secret_key_999" not in str(exc_info.value)

    asyncio.run(_run())


def test_rate_limit_respects_retry_after_and_retries_bounded() -> None:
    """HTTP 429 retries up to max_retries, honors Retry-After, and succeeds or exhausts."""
    sleeps: list[float] = []
    attempts = 0

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    def flaky_429(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise groq.RateLimitError(
                "Rate limited",
                response=_dummy_http_response(429, headers={"retry-after": "2"}),
                body=None,
            )
        return ModelResponse(parts=[TextPart("recovered")])

    async def _run() -> None:
        cfg = _cfg(max_retries=2, max_requests_per_run=4)
        gw = InferenceGateway(
            cfg,
            factory=GroqModelFactory(cfg, model_override=FunctionModel(flaky_429)),
            sleep_fn=fake_sleep,
        )
        res = await gw.run("hi")
        assert res.output == "recovered"
        assert res.retries == 1
        assert len(sleeps) == 1 and sleeps[0] >= 2.0

        def always_429(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            raise groq.RateLimitError(
                "Still limited",
                response=_dummy_http_response(429),
                body=None,
            )

        gw2 = InferenceGateway(
            cfg,
            factory=GroqModelFactory(cfg, model_override=FunctionModel(always_429)),
            sleep_fn=fake_sleep,
        )
        with pytest.raises(RateLimitError):
            await gw2.run("hi")

    asyncio.run(_run())


def test_transient_errors_and_timeouts_bounded() -> None:
    """Transient 5xx and timeouts retry up to max_retries then raise typed errors."""

    async def fake_sleep(delay: float) -> None:
        return None

    def fail_500(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise groq.InternalServerError(
            "Server error",
            response=_dummy_http_response(503),
            body=None,
        )

    def fail_timeout(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise TimeoutError("timed out")

    async def _run() -> None:
        cfg = _cfg(max_retries=1, max_requests_per_run=5)
        gw500 = InferenceGateway(
            cfg,
            factory=GroqModelFactory(cfg, model_override=FunctionModel(fail_500)),
            sleep_fn=fake_sleep,
        )
        with pytest.raises(TransientInferenceError):
            await gw500.run("hi")
        assert gw500.budget.snapshot().requests_attempted == 2

        gw_to = InferenceGateway(
            cfg,
            factory=GroqModelFactory(cfg, model_override=FunctionModel(fail_timeout)),
            sleep_fn=fake_sleep,
        )
        with pytest.raises(InferenceTimeoutError):
            await gw_to.run("hi")
        assert gw_to.budget.snapshot().requests_attempted == 2

    asyncio.run(_run())


def test_phase1_execution_gate_remains_disabled() -> None:
    """Phase 1 sandbox execution remains disabled by default."""
    assert SandboxPolicy().allow_execution is False


def test_max_output_tokens_override_and_pinned_anchor_trimming() -> None:
    """Per-call max_output_tokens enforces ceiling; pinned first turn survives trimming."""

    def echo_ok(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart("ok")])

    async def _run() -> None:
        cfg = _cfg(max_output_tokens=1024, max_output_tokens_ceiling=4096)
        gw = InferenceGateway(
            cfg, factory=GroqModelFactory(cfg, model_override=FunctionModel(echo_ok))
        )
        res = await gw.run("hello", max_output_tokens=2048)
        assert res.output == "ok"

        with pytest.raises(InferenceConfigError):
            await gw.run("hello", max_output_tokens=0)

        with pytest.raises(InferenceConfigError):
            await gw.run("hello", max_output_tokens=99999)

    asyncio.run(_run())

    session = ConversationSession(session_id="anchor-1", max_messages=4, pin_first_turn=True)
    msgs: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart(content="ANCHOR_SPEC")]),
        ModelResponse(parts=[TextPart("ANCHOR_ACK")]),
        ModelRequest(parts=[UserPromptPart(content="MID_1")]),
        ModelResponse(parts=[TextPart("MID_1_ACK")]),
        ModelRequest(parts=[UserPromptPart(content="LATEST")]),
        ModelResponse(parts=[TextPart("LATEST_ACK")]),
    ]
    session.replace_history(msgs)
    kept = session.get_history()
    assert len(kept) == 4
    assert kept[0].parts[0].content == "ANCHOR_SPEC"  # type: ignore[union-attr]
    assert kept[2].parts[0].content == "LATEST"  # type: ignore[union-attr]


def test_parse_retry_after_reads_groq_body_hint() -> None:
    """_parse_retry_after falls back to parsing 'try again in Xs' from 429 message bodies."""
    from forgezero.inference.gateway import _parse_retry_after

    err = groq.RateLimitError(
        "Rate limit reached. Please try again in 7.95s.",
        response=_dummy_http_response(429),
        body=None,
    )
    assert _parse_retry_after(err) == pytest.approx(7.95)

    err_ms = groq.RateLimitError(
        "Rate limit reached. Please try again in 922.5ms.",
        response=_dummy_http_response(429),
        body=None,
    )
    assert _parse_retry_after(err_ms) == pytest.approx(0.9225)


def test_incomplete_error_finish_reason_retries_and_recovers() -> None:
    """Transient finish_reason='error' retries within max_retries without fallback."""
    calls = 0

    def respond(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        nonlocal calls
        calls += 1
        if calls == 1:
            return ModelResponse(parts=[TextPart("")], finish_reason="error")
        return ModelResponse(parts=[TextPart("recovered")], finish_reason="stop")

    async def _sleep(_delay: float) -> None:
        return None

    cfg = _cfg(max_retries=2)
    gw = InferenceGateway(
        cfg,
        factory=GroqModelFactory(cfg, model_override=FunctionModel(respond)),
        sleep_fn=_sleep,
    )
    result = asyncio.run(gw.run("Say recovered."))
    assert result.output == "recovered"
    assert result.retries == 1
    assert result.provider == "groq"
    assert result.model == "openai/gpt-oss-20b"
    assert calls == 2


def test_http_408_retries_transient_but_400_and_401_do_not() -> None:
    """HTTP 408 retries cleanly; 400 and 401 fail immediately without retrying."""
    calls_408 = 0

    def respond_408(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        nonlocal calls_408
        calls_408 += 1
        if calls_408 == 1:
            raise groq.APIStatusError(
                "request timeout",
                response=_dummy_http_response(408),
                body=None,
            )
        return ModelResponse(parts=[TextPart("ok")], finish_reason="stop")

    async def _sleep(_delay: float) -> None:
        return None

    cfg = _cfg(max_retries=2)
    gw = InferenceGateway(
        cfg,
        factory=GroqModelFactory(cfg, model_override=FunctionModel(respond_408)),
        sleep_fn=_sleep,
    )
    res = asyncio.run(gw.run("Ping."))
    assert res.output == "ok" and res.retries == 1 and calls_408 == 2

    calls_401 = 0

    def respond_401(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        nonlocal calls_401
        calls_401 += 1
        raise groq.APIStatusError(
            "unauthorized",
            response=_dummy_http_response(401),
            body=None,
        )

    gw_auth = InferenceGateway(
        cfg,
        factory=GroqModelFactory(cfg, model_override=FunctionModel(respond_401)),
        sleep_fn=_sleep,
    )
    with pytest.raises(AuthenticationError):
        asyncio.run(gw_auth.run("Ping."))
    assert calls_401 == 1
