"""Unit tests for Phase 10 read-only pre-flight verdicts and env-shadow checks."""

from __future__ import annotations

from forgezero.sandbox_policy import SandboxPolicy
from scripts.ops import preflight_phase10 as pf10
from scripts.ops import preflight_phase_a as pa


def test_sandbox_default_false_and_groq_header_allowlist() -> None:
    assert SandboxPolicy().allow_execution is False
    parsed, tier_hint = pa.parse_groq_rate_limit_headers(
        {
            "x-ratelimit-limit-tokens": "8000",
            "x-ratelimit-remaining-requests": "4",
            "x-ratelimit-reset-requests": "23h",
            "x-ignored-header": "should-not-appear",
        }
    )
    assert "x-ignored-header" not in parsed
    assert parsed["x-ratelimit-limit-tokens"] == "8000"
    assert "8k" in tier_hint.lower() or "free" in tier_hint.lower()


def test_verdicts_fail_closed_on_missing_docker_extra_agents_or_low_rpd() -> None:
    base_sections = {
        "local_environment": {"status": "PASS", "allow_execution_default_false": True},
        "env_hygiene": {"status": "WARN"},
        "docker": {"status": "BLOCKED"},
        "band": {
            "status": "PASS",
            "total_remote_agents": 8,
            "three_keep_authenticated": True,
            "rooms_uncontaminated": True,
        },
        "groq": {
            "status": "PASS",
            "rate_limit_headers": {
                "x-ratelimit-limit-tokens": "8000",
                "x-ratelimit-remaining-requests": "4",
            },
        },
    }
    verdict = pf10.evaluate_phase10_verdicts(
        base_sections,
        live_flags={"docker": True, "band": True, "groq": True},
    )
    assert verdict["phase11_readiness"] == "GO"
    assert verdict["phase13_live_rehearsal_readiness"] == "NO_GO"
    assert verdict["only_three_remote_agents_verified"] is False
    assert "docker_daemon_or_image_blocked" in verdict["blockers"]
    assert "expected_3_remote_agents_got_8" in verdict["blockers"]
    assert "groq_rpd_low_remaining_4" in verdict["blockers"]

    ready_sections = {
        **base_sections,
        "docker": {"status": "PASS"},
        "band": {
            "status": "PASS",
            "total_remote_agents": 3,
            "three_keep_authenticated": True,
            "rooms_uncontaminated": True,
        },
        "groq": {
            "status": "PASS",
            "rate_limit_headers": {
                "x-ratelimit-limit-tokens": "300000",
                "x-ratelimit-remaining-requests": "950",
            },
        },
    }
    go_verdict = pf10.evaluate_phase10_verdicts(
        ready_sections,
        live_flags={"docker": True, "band": True, "groq": True},
    )
    assert go_verdict["phase13_live_rehearsal_readiness"] == "GO"
    assert go_verdict["blockers"] == []
