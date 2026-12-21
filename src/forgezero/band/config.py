"""Validated configuration and credential loading for BAND communication."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from pydantic import SecretStr

from forgezero.band.errors import BandAuthenticationError, BandConfigError
from forgezero.env import EnvParseError, load_env_mapping

ALLOWED_BAND_REST_ORIGINS = frozenset({"https://app.band.ai", "https://api.band.ai"})
ALLOWED_BAND_WS_ORIGINS = frozenset({"wss://app.band.ai", "wss://api.band.ai"})

DEFAULT_BAND_REST_URL = "https://app.band.ai"
DEFAULT_BAND_WS_URL = "wss://app.band.ai/api/v1/socket/websocket"

_PLACEHOLDER_KEYS = frozenset({"", "your_band_user_api_key_here", "changeme", "placeholder"})


@dataclass(frozen=True, slots=True)
class BandConfig:
    """Fail-closed configuration for official BAND SDK communication."""

    user_api_key: SecretStr | None = field(default=None, repr=False)
    rest_url: str = DEFAULT_BAND_REST_URL
    ws_url: str = DEFAULT_BAND_WS_URL
    connect_timeout_seconds: float = 15.0
    request_timeout_seconds: float = 15.0
    max_reconnect_attempts: int = 2
    max_messages_per_run: int = 1
    max_response_tokens: int = 512
    max_message_bytes: int = 16384
    room_id: str | None = None
    diagnostic_room_name: str = "ForgeZero Diagnostic"
    sender_name: str = "forgezero_probe_sender"
    responder_name: str = "forgezero_probe_responder"


def validate_band_config(config: BandConfig, *, require_user_key: bool = False) -> None:
    """Validate BAND HTTPS/WSS origins, timeouts, limits, and optional user credentials."""
    rest_parsed = urlparse(config.rest_url)
    rest_origin = f"{rest_parsed.scheme}://{rest_parsed.netloc}"
    if rest_parsed.scheme != "https" or rest_origin not in ALLOWED_BAND_REST_ORIGINS:
        raise BandConfigError(
            f"Unauthorized BAND REST URL '{config.rest_url}'; origin must be in "
            f"{sorted(ALLOWED_BAND_REST_ORIGINS)}."
        )

    ws_parsed = urlparse(config.ws_url)
    ws_origin = f"{ws_parsed.scheme}://{ws_parsed.netloc}"
    if ws_parsed.scheme != "wss" or ws_origin not in ALLOWED_BAND_WS_ORIGINS:
        raise BandConfigError(
            f"Unauthorized BAND WebSocket URL '{config.ws_url}'; origin must be in "
            f"{sorted(ALLOWED_BAND_WS_ORIGINS)}."
        )

    if require_user_key:
        if config.user_api_key is None:
            raise BandAuthenticationError("BAND_USER_API_KEY is required.")
        raw = config.user_api_key.get_secret_value().strip()
        if raw.lower() in _PLACEHOLDER_KEYS or any(ch.isspace() for ch in raw):
            raise BandAuthenticationError(
                "BAND_USER_API_KEY is missing, placeholder, or malformed."
            )
    elif config.user_api_key is not None:
        raw = config.user_api_key.get_secret_value().strip()
        if raw.lower() in _PLACEHOLDER_KEYS or any(ch.isspace() for ch in raw):
            raise BandAuthenticationError("BAND_USER_API_KEY is placeholder or malformed.")

    if not (1.0 <= config.connect_timeout_seconds <= 120.0):
        raise BandConfigError("connect_timeout_seconds must be between 1.0 and 120.0.")

    if not (1.0 <= config.request_timeout_seconds <= 120.0):
        raise BandConfigError("request_timeout_seconds must be between 1.0 and 120.0.")

    if not (0 <= config.max_reconnect_attempts <= 10):
        raise BandConfigError("max_reconnect_attempts must be between 0 and 10.")

    if not (1 <= config.max_messages_per_run <= 50):
        raise BandConfigError("max_messages_per_run must be between 1 and 50.")

    if not (16 <= config.max_response_tokens <= 4096):
        raise BandConfigError("max_response_tokens must be between 16 and 4096.")

    if not (256 <= config.max_message_bytes <= 65536):
        raise BandConfigError("max_message_bytes must be between 256 and 65536.")


def load_band_config(
    env: Mapping[str, str] | None = None,
    *,
    dotenv_path: str | Path | None = None,
    workspace_root: str | Path | None = None,
    require_user_key: bool = False,
    prefer_dotenv: bool = False,
) -> BandConfig:
    """Load and validate BandConfig from *env* and optional workspace-local *dotenv_path*."""
    try:
        merged = load_env_mapping(
            env,
            dotenv_path=dotenv_path,
            workspace_root=workspace_root,
            allowed_prefixes=("BAND_",),
            prefer_dotenv=prefer_dotenv,
        )
    except EnvParseError as exc:
        raise BandConfigError(str(exc)) from exc

    def _parse_float(name: str, default: float) -> float:
        raw = merged.get(name)
        if raw is None or raw == "":
            return default
        try:
            return float(raw)
        except ValueError as exc:
            raise BandConfigError(f"Invalid float for {name}.") from exc

    def _parse_int(name: str, default: int) -> int:
        raw = merged.get(name)
        if raw is None or raw == "":
            return default
        try:
            return int(raw)
        except ValueError as exc:
            raise BandConfigError(f"Invalid integer for {name}.") from exc

    raw_key = merged.get("BAND_USER_API_KEY")
    rest_url = (
        merged.get("BAND_API_BASE_URL")
        or merged.get("BAND_REST_URL")
        or merged.get("BAND_BASE_URL")
        or DEFAULT_BAND_REST_URL
    )
    ws_url = merged.get("BAND_WS_URL") or DEFAULT_BAND_WS_URL

    config = BandConfig(
        user_api_key=SecretStr(raw_key) if raw_key else None,
        rest_url=rest_url,
        ws_url=ws_url,
        connect_timeout_seconds=_parse_float("BAND_CONNECT_TIMEOUT_SECONDS", 15.0),
        request_timeout_seconds=_parse_float("BAND_REQUEST_TIMEOUT_SECONDS", 15.0),
        max_reconnect_attempts=_parse_int("BAND_MAX_RECONNECT_ATTEMPTS", 2),
        max_messages_per_run=_parse_int("BAND_MAX_MESSAGES_PER_RUN", 1),
        max_response_tokens=_parse_int("BAND_MAX_RESPONSE_TOKENS", 512),
        room_id=merged.get("BAND_ROOM_ID") or None,
    )
    validate_band_config(config, require_user_key=require_user_key)
    return config
