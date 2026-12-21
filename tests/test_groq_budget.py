"""Unit tests for Phase 2 run-scoped budget tracking."""

import asyncio

import pytest
from pydantic import SecretStr

from forgezero.inference import BudgetExceededError, GroqInferenceConfig, RunBudgetTracker


def _cfg(**overrides: object) -> GroqInferenceConfig:
    return GroqInferenceConfig(
        api_key=SecretStr("gsk_synthetic_test_key_12345"),
        **overrides,  # type: ignore[arg-type]
    )


def test_request_and_concurrent_reservation_limits() -> None:
    """In-flight reservations prevent concurrent callers from exceeding request budget."""

    async def _run() -> None:
        tracker = RunBudgetTracker(_cfg(max_requests_per_run=2))
        await tracker.reserve_request()
        await tracker.reserve_request()
        with pytest.raises(BudgetExceededError, match="Request budget exhausted"):
            await tracker.reserve_request()
        await tracker.record_outcome(succeeded=True, input_tokens=10, output_tokens=5)
        snap = tracker.snapshot()
        assert snap.requests_attempted == 1
        assert snap.in_flight == 1

    asyncio.run(_run())


def test_token_and_cost_limits_and_unknown_usage() -> None:
    """Token/cost budgets enforce limits; unknown usage stays None rather than zero."""

    async def _run() -> None:
        t_unknown = RunBudgetTracker(_cfg())
        await t_unknown.reserve_request()
        await t_unknown.record_outcome(succeeded=True)
        snap_unknown = t_unknown.snapshot()
        assert snap_unknown.total_tokens is None
        assert snap_unknown.estimated_cost_usd is None
        assert snap_unknown.usage_complete is False

        t_priced = RunBudgetTracker(
            _cfg(max_tokens_per_run=100, max_cost_usd=0.001),
            input_price_per_million=10.0,
            output_price_per_million=10.0,
        )
        await t_priced.reserve_request()
        await t_priced.record_outcome(succeeded=True, input_tokens=60, output_tokens=60)
        snap = t_priced.snapshot()
        assert snap.total_tokens == 120
        assert snap.estimated_cost_usd is not None
        assert snap.usage_complete is True
        with pytest.raises(BudgetExceededError):
            await t_priced.reserve_request()

    asyncio.run(_run())


def test_elapsed_time_budget_exhaustion() -> None:
    """Elapsed run-time budget blocks new requests once exceeded."""

    async def _run() -> None:
        tracker = RunBudgetTracker(_cfg(max_run_seconds=5.0))
        tracker._started_at -= 10.0  # noqa: SLF001
        with pytest.raises(BudgetExceededError, match="Run time budget exhausted"):
            await tracker.reserve_request()

    asyncio.run(_run())


def test_projected_token_cost_and_unknown_usage_reservations() -> None:
    """Concurrent in-flight reservations and unknown usage prevent overspending limits."""

    async def _run() -> None:
        # Concurrent token reservation prevents overcommitting max_tokens_per_run.
        t_tok = RunBudgetTracker(_cfg(max_requests_per_run=5, max_tokens_per_run=1000))
        r1 = await t_tok.reserve_request(estimated_tokens=600)
        with pytest.raises(BudgetExceededError, match="Token budget exhausted"):
            await t_tok.reserve_request(estimated_tokens=600)
        assert t_tok.snapshot().reserved_in_flight_tokens == 600

        # Unknown usage retains conservative reservation so repeated failures hit limit.
        await t_tok.record_outcome(succeeded=False, reservation_id=r1)
        snap1 = t_tok.snapshot()
        assert snap1.total_tokens is None
        assert snap1.usage_complete is False
        assert snap1.reserved_in_flight_tokens == 0
        assert snap1.unknown_reserved_tokens == 600
        with pytest.raises(BudgetExceededError, match="Token budget exhausted"):
            await t_tok.reserve_request(estimated_tokens=500)

        # Partial usage (total_tokens only) reserves conservative remainder.
        t_partial = RunBudgetTracker(_cfg(max_requests_per_run=5, max_tokens_per_run=1000))
        rp = await t_partial.reserve_request(estimated_tokens=600)
        await t_partial.record_outcome(succeeded=True, total_tokens=200, reservation_id=rp)
        assert t_partial.snapshot().unknown_reserved_tokens == 400
        with pytest.raises(BudgetExceededError, match="Token budget exhausted"):
            await t_partial.reserve_request(estimated_tokens=500)

        # Projected cost reservation blocks concurrent requests exceeding max_cost_usd.
        t_cost = RunBudgetTracker(
            _cfg(max_requests_per_run=5, max_tokens_per_run=100_000, max_cost_usd=0.01),
            input_price_per_million=10.0,
            output_price_per_million=20.0,
        )
        rc1 = await t_cost.reserve_request(estimated_input_tokens=200, estimated_output_tokens=200)
        # 200*10/1e6 + 200*20/1e6 = $0.006 -> second $0.006 request exceeds $0.01.
        with pytest.raises(BudgetExceededError, match="Estimated cost budget exhausted"):
            await t_cost.reserve_request(estimated_input_tokens=200, estimated_output_tokens=200)
        # Releasing pre-dispatch frees capacity cleanly.
        await t_cost.release_reservation(reservation_id=rc1)
        rc2 = await t_cost.reserve_request(estimated_input_tokens=200, estimated_output_tokens=200)
        await t_cost.record_outcome(succeeded=False, reservation_id=rc2)
        with pytest.raises(BudgetExceededError, match="Estimated cost budget exhausted"):
            await t_cost.reserve_request(estimated_input_tokens=200, estimated_output_tokens=200)

        # TPM window accounts for in-flight reserved tokens.
        sleeps: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)
            if len(sleeps) >= 2:
                raise BudgetExceededError("stopped_waiting")

        t_tpm = RunBudgetTracker(
            _cfg(max_requests_per_run=5, max_tokens_per_run=50_000),
            tpm_limit=1000,
            sleep_fn=fake_sleep,
        )
        await t_tpm.reserve_request(estimated_tokens=700)
        with pytest.raises(BudgetExceededError, match="stopped_waiting"):
            await t_tpm.reserve_request(estimated_tokens=500)
        assert len(sleeps) == 2

    asyncio.run(_run())
