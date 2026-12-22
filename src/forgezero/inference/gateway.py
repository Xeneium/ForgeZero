"""Asynchronous Groq inference gateway with concurrency, retry, and budget controls."""

import asyncio
import json
import logging
import math
import random
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

import groq
import httpx
from pydantic import TypeAdapter
from pydantic_ai import Agent
from pydantic_ai.exceptions import (
    ModelAPIError,
    ModelAuthenticationError,
    ModelConnectionError,
    ModelHTTPError,
    ModelRateLimitError,
    ModelTimeoutError,
    UnexpectedModelBehavior,
    UsageLimitExceeded,
)
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import UsageLimits

from forgezero.inference.budget import RunBudgetTracker
from forgezero.inference.config import GroqInferenceConfig
from forgezero.inference.errors import (
    AuthenticationError,
    BudgetExceededError,
    InferenceConfigError,
    InferenceError,
    InferenceTimeoutError,
    RateLimitError,
    ResponseValidationError,
    TransientInferenceError,
    sanitize_error_message,
)
from forgezero.inference.history import ConversationSession
from forgezero.inference.model_factory import GroqModelFactory
from forgezero.inference.tools import ToolRegistry

logger = logging.getLogger("forgezero.inference")


@dataclass(frozen=True, slots=True)
class InferenceResult[T]:
    """Structured metadata and validated output for an inference request."""

    request_id: str
    session_id: str
    provider: str
    model: str
    output: T
    duration_seconds: float
    retries: int
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None
    estimated_cost_usd: float | None
    tool_calls_made: int
    error_category: str | None = None


def _sanitize_retry_after(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    fval = float(value)
    if not math.isfinite(fval):
        return None
    return max(0.0, min(fval, 60.0))


def _parse_retry_after(exc: Exception) -> float | None:
    response = getattr(exc, "response", None)
    if response is not None:
        raw = response.headers.get("retry-after")
        if raw is not None:
            try:
                return _sanitize_retry_after(float(raw))
            except ValueError:
                pass
    match_ms = re.search(r"try again in ([0-9]+(?:\.[0-9]+)?)ms", str(exc), re.IGNORECASE)
    if match_ms:
        try:
            ms_val = float(match_ms.group(1))
            if not math.isfinite(ms_val):
                return None
            return max(0.25, min(ms_val / 1000.0, 30.0))
        except ValueError:
            return None
    match = re.search(r"try again in ([0-9]+(?:\.[0-9]+)?)s", str(exc), re.IGNORECASE)
    if match:
        try:
            s_val = float(match.group(1))
            if not math.isfinite(s_val):
                return None
            return max(0.0, min(s_val, 30.0))
        except ValueError:
            return None
    return None


def _compute_backoff(attempt: int, retry_after: float | None = None) -> float:
    base = min(0.5 * (2**attempt), 8.0)
    jitter = random.uniform(0.0, 0.25)  # noqa: S311
    delay = base + jitter
    if retry_after is not None:
        delay = max(delay, retry_after + 1.0)
    return min(delay, 45.0)


def _extract_json_object(raw_text: str) -> str:
    """Strip optional code fences and return the outermost JSON object substring."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if len(lines) >= 2 and lines[-1].strip().startswith("```"):
            cleaned = "\n".join(lines[1:-1]).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        return cleaned[start : end + 1]
    return cleaned


def _estimate_input_tokens(messages: Sequence[ModelMessage]) -> int:
    total_chars = 0
    for msg in messages:
        for part in getattr(msg, "parts", ()):
            content = getattr(part, "content", None)
            if isinstance(content, str):
                total_chars += len(content)
            elif content is not None:
                total_chars += len(str(content))
            args = getattr(part, "args", None)
            if args is not None:
                total_chars += len(str(args))
    return max(64, total_chars // 3)


class _BudgetedModel(WrapperModel):
    """Charge tool-loop and validation requests individually, including failures."""

    def __init__(
        self, model: Model, budgets: Sequence[RunBudgetTracker], estimated_output_tokens: int
    ) -> None:
        super().__init__(model)
        self.budgets = budgets
        self.estimated_output_tokens = estimated_output_tokens
        self.responses_received = 0

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        est_input = _estimate_input_tokens(messages)
        est_output = self.estimated_output_tokens
        est_total = est_input + est_output
        reserved: list[tuple[RunBudgetTracker, int]] = []
        try:
            for budget in self.budgets:
                rid = await budget.reserve_request(
                    estimated_tokens=est_total,
                    estimated_input_tokens=est_input,
                    estimated_output_tokens=est_output,
                )
                reserved.append((budget, rid))
        except BaseException:
            for budget, rid in reserved:
                await budget.release_reservation(reservation_id=rid)
            raise

        response = None
        try:
            response = await super().request(messages, model_settings, model_request_parameters)
            self.responses_received += 1
            if response.finish_reason == "error":
                raise TransientInferenceError("Groq returned an incomplete response (error).")
            if response.finish_reason in {"length", "content_filter"}:
                raise ResponseValidationError(
                    f"Groq returned an incomplete response ({response.finish_reason})."
                )
            return response
        finally:
            usage = response.usage if response is not None else None
            finish_ok = response is not None and response.finish_reason != "error"
            measured = finish_ok and usage is not None and not usage.unmeasured_requests
            for budget, rid in reserved:
                await budget.record_outcome(
                    succeeded=finish_ok,
                    input_tokens=usage.input_tokens if measured else None,
                    output_tokens=usage.output_tokens if measured else None,
                    reservation_id=rid,
                )


class InferenceGateway:
    """Shared async gateway for Groq inference with budgets, retries, and redaction."""

    def __init__(
        self,
        config: GroqInferenceConfig,
        *,
        factory: GroqModelFactory | None = None,
        budget: RunBudgetTracker | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        reasoning_effort: Literal["low", "medium", "high"] | None = None,
        use_prompted_output: bool = False,
    ) -> None:
        self.config = config
        self.factory = factory if factory is not None else GroqModelFactory(config)
        self.budget = budget if budget is not None else RunBudgetTracker(config)
        self._semaphore = asyncio.Semaphore(config.max_concurrency)
        self._sleep = sleep_fn
        self._reasoning_effort = reasoning_effort
        self._use_prompted_output = use_prompted_output

    def _sanitize(self, text: str, extra_secrets: Iterable[str] = ()) -> str:
        return sanitize_error_message(
            text,
            secrets=(self.config.api_key.get_secret_value(), *extra_secrets),
        )

    async def aclose(self) -> None:
        """Close underlying model factory resources."""
        await self.factory.aclose()

    async def run[T](
        self,
        prompt: str,
        *,
        session: ConversationSession | None = None,
        output_type: type[T] = str,  # type: ignore[assignment]
        tools: ToolRegistry | None = None,
        max_output_tokens: int | None = None,
        extra_secrets: Iterable[str] = (),
        budgets: Sequence[RunBudgetTracker] = (),
    ) -> InferenceResult[T]:
        """Execute an asynchronous inference request under concurrency, retry, and budget guards."""
        effective_max_tokens = (
            self.config.max_output_tokens if max_output_tokens is None else max_output_tokens
        )
        if (
            effective_max_tokens < 16
            or effective_max_tokens > self.config.max_output_tokens_ceiling
        ):
            raise InferenceConfigError(
                f"max_output_tokens override ({effective_max_tokens}) must be between 16 and "
                f"{self.config.max_output_tokens_ceiling}."
            )

        extra_tuple = tuple(extra_secrets)
        request_id = f"req-{uuid.uuid4().hex[:12]}"
        session_id = session.session_id if session is not None else "ephemeral"
        started = time.monotonic()

        toolsets = []
        if tools is not None:
            tools.reset_run_counts()
            toolsets.append(tools.build_pydantic_toolset())

        active_budgets = tuple(budgets) if budgets else (self.budget,)
        model = _BudgetedModel(self.factory.get_model(), active_budgets, effective_max_tokens)
        plain_json_mode = self._use_prompted_output and tools is None and output_type is not str
        resolved_prompt = prompt
        if plain_json_mode:
            adapter = TypeAdapter(output_type)
            schema_json = json.dumps(adapter.json_schema(), separators=(",", ":"))
            resolved_prompt = (
                f"{prompt}\n\n"
                "Respond with ONLY a single valid JSON object matching this JSON Schema "
                "(no markdown fences, no extra prose):\n"
                f"{schema_json}"
            )
        agent: Agent[None, T] = Agent(
            model,
            system_prompt=session.system_prompt if session is not None else (),
            output_type=str if plain_json_mode else output_type,  # type: ignore[arg-type]
            toolsets=toolsets,
            retries=1,
        )

        usage_limits = UsageLimits(
            request_limit=max(1, self.config.max_requests_per_run),
            tool_calls_limit=(
                self.config.max_tool_calls_per_request
                if (tools is not None or output_type is not str)
                else 0
            ),
            total_tokens_limit=self.config.max_tokens_per_run,
        )
        model_settings: ModelSettings = {"max_tokens": effective_max_tokens}
        if self._reasoning_effort is not None:
            model_settings["groq_reasoning_effort"] = self._reasoning_effort  # type: ignore[typeddict-unknown-key]

        retries_used = 0
        last_error: InferenceError | None = None

        for attempt in range(self.config.max_retries + 1):
            succeeded = False
            in_tok: int | None = None
            out_tok: int | None = None
            tot_tok: int | None = None
            err_cat: str | None = None

            try:
                async with self._semaphore:
                    history = session.get_history() if session is not None else None
                    result = await asyncio.wait_for(
                        agent.run(
                            resolved_prompt,
                            message_history=history,
                            model_settings=model_settings,
                            usage_limits=usage_limits,
                        ),
                        timeout=self.config.request_timeout_seconds,
                    )

                usage = result.usage
                in_tok = getattr(usage, "input_tokens", None)
                out_tok = getattr(usage, "output_tokens", None)
                tot_tok = getattr(usage, "total_tokens", None)
                if usage.unmeasured_requests:
                    in_tok = out_tok = tot_tok = None
                succeeded = True

                parsed_output: T = result.output
                if plain_json_mode:
                    raw_str = str(result.output)
                    json_blob = _extract_json_object(raw_str)
                    try:
                        parsed_output = TypeAdapter(output_type).validate_json(json_blob)
                    except Exception as parse_exc:
                        err_cat = "response_validation_error"
                        raise ResponseValidationError(
                            self._sanitize(
                                f"Plain-JSON output failed schema validation: {parse_exc}",
                                extra_tuple,
                            )
                        ) from parse_exc
                if session is not None and not plain_json_mode:
                    session.replace_history(result.all_messages())

                duration = time.monotonic() - started
                snap = active_budgets[0].snapshot()
                logger.info(
                    "inference_ok request_id=%s session_id=%s provider=%s model=%s "
                    "duration=%.3fs retries=%d total_tokens=%s",
                    request_id,
                    session_id,
                    self.config.provider,
                    self.config.model,
                    duration,
                    retries_used,
                    tot_tok,
                )
                return InferenceResult(
                    request_id=request_id,
                    session_id=session_id,
                    provider=self.config.provider,
                    model=self.config.model,
                    output=parsed_output,
                    duration_seconds=duration,
                    retries=retries_used,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    total_tokens=tot_tok,
                    estimated_cost_usd=snap.estimated_cost_usd,
                    tool_calls_made=tools.calls_executed if tools is not None else 0,
                    error_category=None,
                )

            except asyncio.CancelledError:
                err_cat = "cancelled"
                raise

            except (groq.AuthenticationError, ModelAuthenticationError) as exc:
                err_cat = "authentication_error"
                raise AuthenticationError(
                    self._sanitize(f"Groq authentication failed: {exc}", extra_tuple)
                ) from exc

            except groq.PermissionDeniedError as exc:
                err_cat = "permission_denied"
                raise AuthenticationError(
                    self._sanitize(f"Groq permission denied: {exc}", extra_tuple)
                ) from exc

            except (groq.RateLimitError, ModelRateLimitError) as exc:
                err_cat = "rate_limit"
                retry_after = (
                    _parse_retry_after(exc)
                    if isinstance(exc, groq.RateLimitError)
                    else _sanitize_retry_after(getattr(exc, "retry_after", None))
                )
                last_error = RateLimitError(
                    self._sanitize(f"Groq rate limit exceeded: {exc}", extra_tuple),
                    retry_after=retry_after,
                )
                if attempt >= self.config.max_retries or (tools and model.responses_received):
                    raise last_error from exc
                retries_used += 1
                await self._sleep(_compute_backoff(attempt, retry_after))

            except (TimeoutError, httpx.TimeoutException, ModelTimeoutError) as exc:
                err_cat = "timeout"
                last_error = InferenceTimeoutError(
                    self._sanitize(f"Inference request timed out: {exc}", extra_tuple)
                )
                if attempt >= self.config.max_retries or (tools and model.responses_received):
                    raise last_error from exc
                retries_used += 1
                await self._sleep(_compute_backoff(attempt))

            except (
                TransientInferenceError,
                groq.APIConnectionError,
                groq.InternalServerError,
                ModelConnectionError,
            ) as exc:
                err_cat = "transient_error"
                last_error = (
                    exc
                    if isinstance(exc, TransientInferenceError)
                    else TransientInferenceError(
                        self._sanitize(f"Transient Groq API error: {exc}", extra_tuple)
                    )
                )
                if attempt >= self.config.max_retries or (tools and model.responses_received):
                    raise last_error from exc
                retries_used += 1
                await self._sleep(_compute_backoff(attempt))

            except (groq.APIStatusError, ModelHTTPError) as exc:
                status = getattr(exc, "status_code", 0)
                if status in (401, 403):
                    err_cat = "authentication_error"
                    raise AuthenticationError(
                        self._sanitize(f"Groq auth error ({status}): {exc}", extra_tuple)
                    ) from exc
                if status == 429:
                    err_cat = "rate_limit"
                    retry_after = _parse_retry_after(exc)
                    last_error = RateLimitError(
                        self._sanitize(f"Groq rate limit exceeded: {exc}", extra_tuple),
                        retry_after=retry_after,
                    )
                    if attempt >= self.config.max_retries or (tools and model.responses_received):
                        raise last_error from exc
                    retries_used += 1
                    await self._sleep(_compute_backoff(attempt, retry_after))
                elif (
                    status >= 500
                    or status == 408
                    or (
                        status == 400
                        and ("output_parse_failed" in str(exc) or "tool_use_failed" in str(exc))
                    )
                ):
                    is_parse_or_tool_400 = status == 400
                    err_cat = (
                        "server_error"
                        if status >= 500
                        else (
                            "request_timeout"
                            if status == 408
                            else (
                                "tool_use_failed"
                                if "tool_use_failed" in str(exc)
                                else "output_parse_failed"
                            )
                        )
                    )
                    last_error = TransientInferenceError(
                        self._sanitize(f"Groq transient error ({status}): {exc}", extra_tuple)
                    )
                    retry_cap = (
                        min(self.config.max_retries, 1)
                        if is_parse_or_tool_400
                        else self.config.max_retries
                    )
                    if attempt >= retry_cap or (tools and model.responses_received):
                        raise last_error from exc
                    retries_used += 1
                    await self._sleep(_compute_backoff(attempt))
                else:
                    err_cat = f"api_status_{status}"
                    raise InferenceError(
                        self._sanitize(f"Groq API error ({status}): {exc}", extra_tuple)
                    ) from exc

            except ModelAPIError as exc:
                err_cat = "model_api_error"
                raise InferenceError(
                    self._sanitize(f"Groq model API error: {exc}", extra_tuple)
                ) from exc

            except UsageLimitExceeded as exc:
                err_cat = "budget_exceeded"
                raise BudgetExceededError(self._sanitize(str(exc), extra_tuple)) from exc

            except UnexpectedModelBehavior as exc:
                err_cat = "response_validation_error"
                raise ResponseValidationError(
                    self._sanitize(f"Model response failed validation: {exc}", extra_tuple)
                ) from exc

            finally:
                if not succeeded and err_cat is not None:
                    logger.warning(
                        "inference_attempt_failed request_id=%s session_id=%s attempt=%d "
                        "error_category=%s",
                        request_id,
                        session_id,
                        attempt + 1,
                        err_cat,
                    )

        if last_error is None:
            raise InferenceError("Inference failed without recording an error.")
        raise last_error
