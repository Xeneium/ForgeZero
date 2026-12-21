"""Unit tests for Phase 2 Groq inference configuration and credential hygiene."""

from pathlib import Path

import pytest
from pydantic import SecretStr

from forgezero.inference import (
    ALLOWED_API_ORIGIN,
    ALLOWED_MODEL,
    ALLOWED_PROVIDER,
    AuthenticationError,
    GroqInferenceConfig,
    InferenceConfigError,
    load_inference_config,
    sanitize_error_message,
    validate_inference_config,
)


def test_default_config_targets_groq_gpt_oss_20b() -> None:
    """Valid config selects groq, openai/gpt-oss-20b, and https://api.groq.com."""
    cfg = GroqInferenceConfig(api_key=SecretStr("gsk_synthetic_test_key_12345"))
    validate_inference_config(cfg)
    assert cfg.provider == ALLOWED_PROVIDER
    assert cfg.model == ALLOWED_MODEL
    assert cfg.api_base_url == ALLOWED_API_ORIGIN
    assert cfg.max_concurrency == 1
    assert "gsk_synthetic_test_key_12345" not in repr(cfg)


@pytest.mark.parametrize(
    "overrides",
    [
        {"provider": "openai"},
        {"provider": "ollama"},
        {"model": "gpt-4o"},
        {"model": "llama-3.3-70b-versatile"},
        {"api_base_url": "http://api.groq.com"},
        {"api_base_url": "https://api.openai.com"},
        {"api_base_url": "https://api.groq.com/evil"},
        {"request_timeout_seconds": 0.5},
        {"max_concurrency": 0},
        {"max_retries": -1},
        {"max_requests_per_run": 0},
        {"max_tokens_per_run": 10},
        {"max_output_tokens": 4},
        {"max_run_seconds": 1.0},
        {"max_cost_usd": 0.0},
        {"max_tool_calls_per_request": -1},
    ],
)
def test_invalid_config_rejected(overrides: dict[str, object]) -> None:
    """Alternative providers, models, endpoints, and invalid bounds fail closed."""
    cfg = GroqInferenceConfig(
        api_key=SecretStr("gsk_synthetic_test_key_12345"),
        **overrides,  # type: ignore[arg-type]
    )
    with pytest.raises(InferenceConfigError):
        validate_inference_config(cfg)


@pytest.mark.parametrize("bad_key", ["", "your_groq_api_key_here", "key with spaces"])
def test_missing_or_placeholder_api_key_rejected(bad_key: str) -> None:
    """Missing, placeholder, or malformed API keys raise AuthenticationError."""
    with pytest.raises(AuthenticationError):
        load_inference_config(env={"GROQ_API_KEY": bad_key})


def test_load_config_from_dotenv_ignores_non_groq_secrets(tmp_path: Path) -> None:
    """Explicit dotenv loading retrieves only GROQ_* settings and handles mixed-case keys/BOM."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\ufeffBAND_USER_API_KEY=band_secret_should_not_load\n"
        "FORGEZERO_LLM_PROVIDER=groq\n"
        "GROQ_BASE_URL=https://api.groq.com\n"
        "GROQ_API_Key=gsk_synthetic_dotenv_12345\n"
        "GROQ_MAX_REQUESTS_PER_RUN=4\n",
        encoding="utf-8",
    )
    cfg = load_inference_config(
        env={"GROQ_API_KEY": "gsk_stale_env_key_should_be_overridden"},
        dotenv_path=env_file,
        workspace_root=tmp_path,
        prefer_dotenv=True,
    )
    assert cfg.api_key.get_secret_value() == "gsk_synthetic_dotenv_12345"
    assert cfg.api_base_url == "https://api.groq.com"
    assert cfg.max_requests_per_run == 4


def test_conflicting_alias_keys_rejected() -> None:
    """Conflicting GROQ_PROVIDER and FORGEZERO_LLM_PROVIDER fail closed."""
    with pytest.raises(InferenceConfigError, match="Conflicting"):
        load_inference_config(
            env={
                "GROQ_API_KEY": "gsk_synthetic_test_key_12345",
                "GROQ_PROVIDER": "groq",
                "FORGEZERO_LLM_PROVIDER": "openai",
            }
        )


def test_sanitize_error_message_redacts_secrets() -> None:
    """Sanitizer redacts explicit secrets, gsk_ keys, and Bearer tokens."""
    msg = "Failed with gsk_abc123456789 and Bearer tok_987654321 and custom_secret_val"
    cleaned = sanitize_error_message(msg, secrets=("custom_secret_val",))
    assert "gsk_abc123456789" not in cleaned
    assert "tok_987654321" not in cleaned
    assert "custom_secret_val" not in cleaned
    assert "[REDACTED]" in cleaned
