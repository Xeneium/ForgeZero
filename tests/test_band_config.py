"""Unit tests for Phase 3 BAND configuration and credential hygiene."""

from pathlib import Path

import pytest
from pydantic import SecretStr

from forgezero.band import (
    DEFAULT_BAND_REST_URL,
    DEFAULT_BAND_WS_URL,
    BandAuthenticationError,
    BandConfig,
    BandConfigError,
    load_band_config,
    sanitize_band_error,
    validate_band_config,
)


def test_default_band_config_valid() -> None:
    """Default BAND config targets official HTTPS/WSS endpoints and hides secrets in repr."""
    cfg = BandConfig(user_api_key=SecretStr("band_synthetic_user_key_12345"))
    validate_band_config(cfg, require_user_key=True)
    assert cfg.rest_url == DEFAULT_BAND_REST_URL
    assert cfg.ws_url == DEFAULT_BAND_WS_URL
    assert "band_synthetic_user_key_12345" not in repr(cfg)


@pytest.mark.parametrize(
    "overrides",
    [
        {"rest_url": "http://app.band.ai"},
        {"rest_url": "https://evil.example.com"},
        {"ws_url": "ws://app.band.ai/api/v1/socket/websocket"},
        {"ws_url": "wss://evil.example.com/socket"},
        {"connect_timeout_seconds": 0.5},
        {"request_timeout_seconds": 0.5},
        {"max_reconnect_attempts": -1},
        {"max_messages_per_run": 0},
        {"max_response_tokens": 4},
        {"max_message_bytes": 64},
    ],
)
def test_invalid_band_config_rejected(overrides: dict[str, object]) -> None:
    """Unauthorized endpoints and invalid numeric bounds fail closed."""
    cfg = BandConfig(**overrides)  # type: ignore[arg-type]
    with pytest.raises(BandConfigError):
        validate_band_config(cfg, require_user_key=False)


def test_missing_or_placeholder_band_user_key_rejected() -> None:
    """Missing or placeholder BAND_USER_API_KEY raises BandAuthenticationError when required."""
    with pytest.raises(BandAuthenticationError):
        load_band_config(env={}, require_user_key=True)

    with pytest.raises(BandAuthenticationError):
        load_band_config(
            env={"BAND_USER_API_KEY": "your_band_user_api_key_here"},
            require_user_key=True,
        )


def test_load_band_config_from_dotenv_ignores_groq_keys(tmp_path: Path) -> None:
    """BAND config loader reads only BAND_* keys from workspace-local .env."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\ufeffGROQ_API_Key=gsk_should_not_be_loaded\n"
        "BAND_REST_URL=https://app.band.ai\n"
        "BAND_WS_URL=wss://app.band.ai/api/v1/socket/websocket\n"
        "BAND_USER_API_KEY=band_synthetic_user_key_999\n",
        encoding="utf-8",
    )
    cfg = load_band_config(
        env={}, dotenv_path=env_file, workspace_root=tmp_path, require_user_key=True
    )
    assert cfg.user_api_key is not None
    assert cfg.user_api_key.get_secret_value() == "band_synthetic_user_key_999"


def test_sanitize_band_error_redacts_band_tokens() -> None:
    """Sanitizer redacts band_* tokens and explicit secrets."""
    raw = "Auth failed for band_abc123456789 with custom_tok"
    cleaned = sanitize_band_error(raw, secrets=("custom_tok",))
    assert "band_abc123456789" not in cleaned
    assert "custom_tok" not in cleaned
    assert "[REDACTED]" in cleaned
