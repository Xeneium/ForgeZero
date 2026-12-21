"""Unit tests for sliding TPM pacing, tier profiles, retry-after, and PricingConfig."""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from forgezero.inference.budget import (
    GROQ_GPT_OSS_20B_ESTIMATE_PRICING,
    PricingConfig,
    RunBudgetTracker,
    build_tpm_tier_profile,
)
from forgezero.inference.config import GroqInferenceConfig
from forgezero.inference.gateway import _parse_retry_after


def _cfg() -> GroqInferenceConfig:
    return GroqInferenceConfig(
        api_key=SecretStr("gsk_test_synthetic_1234567890"),
        max_requests_per_run=10,
        max_tokens_per_run=50_000,
        max_run_seconds=120.0,
    )


@pytest.mark.anyio
async def test_tpm_window_pacer_waits_when_near_limit() -> None:
    clock = {"now": 100.0}
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock["now"] += seconds

    tracker = RunBudgetTracker(
        _cfg(),
        tpm_limit=7200,
        sleep_fn=fake_sleep,
        time_fn=lambda: clock["now"],
    )
    await tracker.reserve_request(estimated_tokens=1500)
    await tracker.record_outcome(
        succeeded=True, input_tokens=4000, output_tokens=2000, total_tokens=6000
    )

    # Next request needs 2000 tokens -> 6000 + 2000 > 7200 -> waits until 60s window expires.
    await tracker.reserve_request(estimated_tokens=2000)
    assert len(sleeps) == 1
    assert sleeps[0] == pytest.approx(60.0)


def test_pricing_config_opt_in_vs_default_none() -> None:
    default_tracker = RunBudgetTracker(_cfg())
    snap_default = default_tracker.snapshot()
    assert snap_default.estimated_cost_usd is None
    assert snap_default.estimated_list_price_usd is None
    assert snap_default.actual_billed_usd is None


@pytest.mark.anyio
async def test_pricing_config_computes_list_price_estimate() -> None:
    pricing = PricingConfig(
        input_per_1m_usd=GROQ_GPT_OSS_20B_ESTIMATE_PRICING.input_per_1m_usd,
        output_per_1m_usd=GROQ_GPT_OSS_20B_ESTIMATE_PRICING.output_per_1m_usd,
        as_of_date="2026-12-21",
        source_label="unit_test",
    )
    tracker = RunBudgetTracker(_cfg(), pricing_config=pricing)
    await tracker.reserve_request()
    await tracker.record_outcome(succeeded=True, input_tokens=100_000, output_tokens=50_000)
    snap = tracker.snapshot()
    assert snap.estimated_list_price_usd == pytest.approx(0.0225)
    assert snap.actual_billed_usd is None


def test_tpm_tier_profiles_and_retry_after_parsing() -> None:
    free = build_tpm_tier_profile("free")
    dev = build_tpm_tier_profile("developer")
    assert free.tpm_limit == 7200
    assert free.forge_exec_tools is False
    assert dev.tpm_limit is None
    assert dev.forge_exec_tools is True

    assert _parse_retry_after(RuntimeError("try again in 922.5ms")) == pytest.approx(0.9225)
    assert _parse_retry_after(RuntimeError("try again in 7.5s")) == pytest.approx(7.5)
    with pytest.raises(ValueError):
        build_tpm_tier_profile("ultra")  # type: ignore[arg-type]
