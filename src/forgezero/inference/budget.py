"""Run-scoped request, token, time, and cost budget tracker."""

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

from forgezero.inference.config import GroqInferenceConfig
from forgezero.inference.errors import BudgetExceededError


@dataclass(frozen=True, slots=True)
class PricingConfig:
    """Opt-in list-price rates for clearly labeled cost estimates (never actual billing)."""

    input_per_1m_usd: float
    output_per_1m_usd: float
    cached_input_per_1m_usd: float = 0.0
    as_of_date: str = ""
    source_label: str = "manual_estimate"


GROQ_GPT_OSS_20B_ESTIMATE_PRICING = PricingConfig(
    input_per_1m_usd=0.075,
    output_per_1m_usd=0.30,
    cached_input_per_1m_usd=0.0375,
    as_of_date="2026-12-21",
    source_label="Groq published list rate estimate — verify current console pricing",
)


@dataclass(frozen=True, slots=True)
class TpmTierProfile:
    """Tier-specific Groq TPM pacing and output-token defaults (no model fallback)."""

    tier: Literal["free", "developer"]
    tpm_limit: int | None
    forge_max_output_tokens: int
    sentinel_max_output_tokens: int
    forge_exec_tools: bool


def build_tpm_tier_profile(tier: Literal["free", "developer"] = "free") -> TpmTierProfile:
    """Return conservative pacing/token settings for *tier* on openai/gpt-oss-20b."""
    if tier == "developer":
        return TpmTierProfile(
            tier="developer",
            tpm_limit=None,
            forge_max_output_tokens=4096,
            sentinel_max_output_tokens=3072,
            forge_exec_tools=True,
        )
    if tier != "free":
        raise ValueError(f"Unsupported TPM tier {tier!r}; expected 'free' or 'developer'.")
    return TpmTierProfile(
        tier="free",
        tpm_limit=7200,
        forge_max_output_tokens=1536,
        sentinel_max_output_tokens=2048,
        forge_exec_tools=False,
    )


InferenceTierProfile = TpmTierProfile


@dataclass(frozen=True, slots=True)
class _InFlightReservation:
    """Per-request reservation held atomically while provider execution is pending."""

    reservation_id: int
    estimated_tokens: int
    estimated_input_tokens: int | None
    estimated_output_tokens: int | None
    estimated_cost_usd: float


@dataclass(frozen=True, slots=True)
class UsageSnapshot:
    """Point-in-time snapshot of run-level inference usage."""

    requests_attempted: int
    requests_succeeded: int
    requests_failed: int
    in_flight: int
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None
    elapsed_seconds: float
    estimated_cost_usd: float | None
    usage_complete: bool
    estimated_list_price_usd: float | None = None
    actual_billed_usd: float | None = None
    reserved_in_flight_tokens: int = 0
    unknown_reserved_tokens: int = 0


class RunBudgetTracker:
    """Async-safe budget tracker with in-flight request reservation.

    Note: Application-side token and cost limits are local safeguards and
    estimates; they do not replace provider-side billing caps.
    """

    def __init__(
        self,
        config: GroqInferenceConfig,
        *,
        input_price_per_million: float | None = None,
        output_price_per_million: float | None = None,
        pricing_config: PricingConfig | None = None,
        tpm_limit: int | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        time_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config
        self._pricing_config = pricing_config
        self._input_price = (
            pricing_config.input_per_1m_usd
            if pricing_config is not None
            else input_price_per_million
        )
        self._output_price = (
            pricing_config.output_per_1m_usd
            if pricing_config is not None
            else output_price_per_million
        )
        self._tpm_limit = tpm_limit
        self._sleep = sleep_fn
        self._time = time_fn
        self._token_window: deque[tuple[float, int]] = deque()
        self._lock = asyncio.Lock()
        self._started_at = self._time()
        self._requests_attempted = 0
        self._requests_succeeded = 0
        self._requests_failed = 0
        self._in_flight = 0
        self._in_flight_tokens = 0
        self._in_flight_cost_usd = 0.0
        self._unknown_reserved_tokens = 0
        self._unknown_reserved_cost_usd = 0.0
        self._reservations: dict[int, _InFlightReservation] = {}
        self._reservation_order: deque[int] = deque()
        self._next_reservation_id = 1
        self._known_input_tokens = 0
        self._known_output_tokens = 0
        self._known_total_tokens = 0
        self._has_any_usage = False
        self._has_unknown_usage = False

    def _prune_window(self, now: float) -> int:
        cutoff = now - 60.0
        while self._token_window and self._token_window[0][0] <= cutoff:
            self._token_window.popleft()
        return sum(tokens for _, tokens in self._token_window)

    def _estimate_cost(self, *, allow_partial: bool = False) -> float | None:
        if (
            self._input_price is None
            or self._output_price is None
            or not self._has_any_usage
            or (self._has_unknown_usage and not allow_partial)
        ):
            return None
        return (self._known_input_tokens / 1_000_000.0) * self._input_price + (
            self._known_output_tokens / 1_000_000.0
        ) * self._output_price

    def _estimate_request_cost(
        self,
        *,
        estimated_tokens: int,
        estimated_input_tokens: int | None,
        estimated_output_tokens: int | None,
    ) -> float:
        if self._input_price is None or self._output_price is None:
            return 0.0
        if estimated_input_tokens is not None and estimated_output_tokens is not None:
            return (estimated_input_tokens / 1_000_000.0) * self._input_price + (
                estimated_output_tokens / 1_000_000.0
            ) * self._output_price
        max_rate = max(self._input_price, self._output_price)
        return (estimated_tokens / 1_000_000.0) * max_rate

    def _pop_reservation_locked(self, reservation_id: int | None) -> _InFlightReservation | None:
        if reservation_id is not None:
            res = self._reservations.pop(reservation_id, None)
            if res is not None:
                try:
                    self._reservation_order.remove(reservation_id)
                except ValueError:
                    pass
            return res
        while self._reservation_order:
            oldest_id = self._reservation_order.popleft()
            res = self._reservations.pop(oldest_id, None)
            if res is not None:
                return res
        return None

    async def reserve_request(
        self,
        *,
        estimated_tokens: int = 0,
        estimated_input_tokens: int | None = None,
        estimated_output_tokens: int | None = None,
    ) -> int:
        """Atomically reserve request, token, TPM, and estimated-cost capacity."""
        if estimated_tokens < 0:
            raise ValueError("estimated_tokens must be non-negative.")
        if estimated_input_tokens is not None and estimated_input_tokens < 0:
            raise ValueError("estimated_input_tokens must be non-negative.")
        if estimated_output_tokens is not None and estimated_output_tokens < 0:
            raise ValueError("estimated_output_tokens must be non-negative.")

        projected_tokens = estimated_tokens
        if estimated_input_tokens is not None and estimated_output_tokens is not None:
            projected_tokens = max(
                projected_tokens, estimated_input_tokens + estimated_output_tokens
            )
        projected_cost = self._estimate_request_cost(
            estimated_tokens=projected_tokens,
            estimated_input_tokens=estimated_input_tokens,
            estimated_output_tokens=estimated_output_tokens,
        )

        while True:
            wait_seconds = 0.0
            async with self._lock:
                now = self._time()
                elapsed = now - self._started_at
                if elapsed >= self._config.max_run_seconds:
                    raise BudgetExceededError(
                        f"Run time budget exhausted ({elapsed:.2f}s >= "
                        f"{self._config.max_run_seconds}s)."
                    )

                projected_requests = self._requests_attempted + self._in_flight + 1
                if projected_requests > self._config.max_requests_per_run:
                    raise BudgetExceededError(
                        f"Request budget exhausted ({self._requests_attempted} attempted, "
                        f"{self._in_flight} in-flight, max {self._config.max_requests_per_run})."
                    )

                committed_tokens = (
                    self._known_total_tokens
                    + self._unknown_reserved_tokens
                    + self._in_flight_tokens
                )
                if committed_tokens >= self._config.max_tokens_per_run or (
                    projected_tokens > 0
                    and committed_tokens + projected_tokens > self._config.max_tokens_per_run
                ):
                    raise BudgetExceededError(
                        f"Token budget exhausted ({committed_tokens} committed/reserved + "
                        f"{projected_tokens} projected > {self._config.max_tokens_per_run})."
                    )

                if (
                    self._input_price is not None
                    and self._output_price is not None
                    and self._config.max_cost_usd is not None
                ):
                    known_cost = self._estimate_cost(allow_partial=True) or 0.0
                    committed_cost = (
                        known_cost + self._unknown_reserved_cost_usd + self._in_flight_cost_usd
                    )
                    if committed_cost >= self._config.max_cost_usd or (
                        projected_cost > 0.0
                        and committed_cost + projected_cost > self._config.max_cost_usd
                    ):
                        raise BudgetExceededError(
                            f"Estimated cost budget exhausted (${committed_cost:.4f} "
                            f"committed/reserved + ${projected_cost:.4f} projected > "
                            f"${self._config.max_cost_usd:.4f})."
                        )

                if self._tpm_limit is not None and projected_tokens > 0:
                    used_in_window = self._prune_window(now) + self._in_flight_tokens
                    if (
                        used_in_window > 0
                        and used_in_window + projected_tokens > self._tpm_limit
                        and (self._token_window or self._in_flight_tokens > 0)
                    ):
                        if self._token_window:
                            oldest_ts = self._token_window[0][0]
                            wait_seconds = max(0.05, min((oldest_ts + 60.0) - now, 60.0))
                        else:
                            wait_seconds = 0.25
                        if elapsed + wait_seconds >= self._config.max_run_seconds:
                            raise BudgetExceededError(
                                "Run time budget would be exhausted waiting for TPM window."
                            )
                    else:
                        return self._add_reservation_locked(
                            projected_tokens,
                            estimated_input_tokens,
                            estimated_output_tokens,
                            projected_cost,
                        )
                else:
                    return self._add_reservation_locked(
                        projected_tokens,
                        estimated_input_tokens,
                        estimated_output_tokens,
                        projected_cost,
                    )

            if wait_seconds > 0.0:
                await self._sleep(wait_seconds)

    def _add_reservation_locked(
        self,
        estimated_tokens: int,
        estimated_input_tokens: int | None,
        estimated_output_tokens: int | None,
        estimated_cost_usd: float,
    ) -> int:
        rid = self._next_reservation_id
        self._next_reservation_id += 1
        self._reservations[rid] = _InFlightReservation(
            reservation_id=rid,
            estimated_tokens=estimated_tokens,
            estimated_input_tokens=estimated_input_tokens,
            estimated_output_tokens=estimated_output_tokens,
            estimated_cost_usd=estimated_cost_usd,
        )
        self._reservation_order.append(rid)
        self._in_flight += 1
        self._in_flight_tokens += estimated_tokens
        self._in_flight_cost_usd += estimated_cost_usd
        return rid

    async def wait_for_tpm_headroom(self, needed_tokens: int) -> float:
        """Sleep until the sliding 60s TPM window can accommodate *needed_tokens*."""
        if self._tpm_limit is None or needed_tokens <= 0:
            return 0.0
        total_slept = 0.0
        while True:
            async with self._lock:
                now = self._time()
                used = self._prune_window(now) + self._in_flight_tokens
                if (
                    used <= 0
                    or used + needed_tokens <= self._tpm_limit
                    or (not self._token_window and self._in_flight_tokens == 0)
                ):
                    return total_slept
                if self._token_window:
                    oldest_ts = self._token_window[0][0]
                    wait_seconds = max(0.25, min((oldest_ts + 60.5) - now, 61.0))
                else:
                    wait_seconds = 0.25
                elapsed = now - self._started_at
                if elapsed + wait_seconds >= self._config.max_run_seconds:
                    raise BudgetExceededError(
                        "Run time budget would be exhausted waiting for TPM headroom."
                    )
            await self._sleep(wait_seconds)
            total_slept += wait_seconds

    async def release_reservation(self, *, reservation_id: int | None = None) -> None:
        """Release capacity when another budget denies a request before it is sent."""
        async with self._lock:
            res = self._pop_reservation_locked(reservation_id)
            if self._in_flight > 0:
                self._in_flight -= 1
            if res is not None:
                self._in_flight_tokens = max(0, self._in_flight_tokens - res.estimated_tokens)
                self._in_flight_cost_usd = max(
                    0.0, self._in_flight_cost_usd - res.estimated_cost_usd
                )

    async def record_outcome(
        self,
        *,
        succeeded: bool,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        total_tokens: int | None = None,
        reservation_id: int | None = None,
    ) -> None:
        """Finalize an in-flight request reservation and reconcile actual or unknown usage."""
        async with self._lock:
            res = self._pop_reservation_locked(reservation_id)
            res_tokens = res.estimated_tokens if res is not None else 0
            res_cost = res.estimated_cost_usd if res is not None else 0.0
            if self._in_flight > 0:
                self._in_flight -= 1
            if res is not None:
                self._in_flight_tokens = max(0, self._in_flight_tokens - res_tokens)
                self._in_flight_cost_usd = max(0.0, self._in_flight_cost_usd - res_cost)

            self._requests_attempted += 1
            if succeeded:
                self._requests_succeeded += 1
            else:
                self._requests_failed += 1

            recorded_total: int | None = None
            if input_tokens is not None and output_tokens is not None:
                self._has_any_usage = True
                self._known_input_tokens += input_tokens
                self._known_output_tokens += output_tokens
                resolved_total = (
                    total_tokens if total_tokens is not None else input_tokens + output_tokens
                )
                self._known_total_tokens += resolved_total
                recorded_total = resolved_total
            elif total_tokens is not None:
                self._has_any_usage = True
                self._known_total_tokens += total_tokens
                self._has_unknown_usage = True
                unaccounted = max(0, res_tokens - total_tokens)
                self._unknown_reserved_tokens += unaccounted
                if self._input_price is not None and self._output_price is not None:
                    max_rate = max(self._input_price, self._output_price)
                    known_partial_cost = (total_tokens / 1_000_000.0) * max_rate
                    self._unknown_reserved_cost_usd += max(0.0, res_cost - known_partial_cost)
                recorded_total = max(total_tokens, res_tokens)
            else:
                self._has_unknown_usage = True
                self._unknown_reserved_tokens += res_tokens
                self._unknown_reserved_cost_usd += res_cost
                recorded_total = res_tokens

            if self._tpm_limit is not None and recorded_total is not None and recorded_total > 0:
                self._token_window.append((self._time(), recorded_total))

    def snapshot(self) -> UsageSnapshot:
        """Return a point-in-time usage snapshot (unknown tokens stay None)."""
        elapsed = self._time() - self._started_at
        est_cost = self._estimate_cost()
        return UsageSnapshot(
            requests_attempted=self._requests_attempted,
            requests_succeeded=self._requests_succeeded,
            requests_failed=self._requests_failed,
            in_flight=self._in_flight,
            input_tokens=self._known_input_tokens if self._has_any_usage else None,
            output_tokens=self._known_output_tokens if self._has_any_usage else None,
            total_tokens=self._known_total_tokens if self._has_any_usage else None,
            elapsed_seconds=elapsed,
            estimated_cost_usd=est_cost,
            usage_complete=self._has_any_usage and not self._has_unknown_usage,
            estimated_list_price_usd=est_cost if self._pricing_config is not None else None,
            actual_billed_usd=None,
            reserved_in_flight_tokens=self._in_flight_tokens,
            unknown_reserved_tokens=self._unknown_reserved_tokens,
        )
