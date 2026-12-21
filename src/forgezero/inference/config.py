"""Validated configuration and credential loading for Groq inference."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from pydantic import SecretStr

from forgezero.env import EnvParseError, load_env_mapping
from forgezero.inference.errors import AuthenticationError, InferenceConfigError

ALLOWED_PROVIDER = "groq"
ALLOWED_MODEL = "openai/gpt-oss-20b"
ALLOWED_API_ORIGIN = "https://api.groq.com"

_PLACEHOLDER_KEYS = frozenset({"", "your_groq_api_key_here", "changeme", "placeholder"})
_FORGEZERO_INFERENCE_KEYS = (
    "FORGEZERO_LLM_PROVIDER",
    "FORGEZERO_MAX_INFERENCE_CONCURRENCY",
    "FORGEZERO_REQUEST_TIMEOUT_SECONDS",
)


@dataclass(frozen=True, slots=True)
class GroqInferenceConfig:
    """Fail-closed configuration for Groq-hosted openai/gpt-oss-20b inference."""

    api_key: SecretStr = field(repr=False)
    provider: str = ALLOWED_PROVIDER
    model: str = ALLOWED_MODEL
    api_base_url: str = ALLOWED_API_ORIGIN
    request_timeout_seconds: float = 30.0
    max_concurrency: int = 1
    max_retries: int = 2
    max_requests_per_run: int = 6
    max_tokens_per_run: int = 8000
    max_output_tokens: int = 1024
    max_output_tokens_ceiling: int = 8192
    max_run_seconds: float = 120.0
    max_cost_usd: float | None = 0.50
    max_tool_calls_per_request: int = 4


def validate_inference_config(config: GroqInferenceConfig) -> None:
    """Validate provider, model, HTTPS endpoint, credentials, and numeric bounds."""
    if config.provider != ALLOWED_PROVIDER:
        raise InferenceConfigError(
            f"Unsupported provider '{config.provider}'; only '{ALLOWED_PROVIDER}' is permitted."
        )

    if config.model != ALLOWED_MODEL:
        raise InferenceConfigError(
            f"Unsupported model '{config.model}'; only '{ALLOWED_MODEL}' is permitted."
        )

    parsed = urlparse(config.api_base_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    if parsed.scheme != "https" or origin != ALLOWED_API_ORIGIN or parsed.path not in {"", "/"}:
        raise InferenceConfigError(
            f"Unauthorized API endpoint '{config.api_base_url}'; must be '{ALLOWED_API_ORIGIN}'."
        )

    raw_key = config.api_key.get_secret_value().strip()
    if raw_key.lower() in _PLACEHOLDER_KEYS or any(ch.isspace() for ch in raw_key):
        raise AuthenticationError("GROQ_API_KEY is missing, placeholder, or malformed.")

    if not (1.0 <= config.request_timeout_seconds <= 120.0):
        raise InferenceConfigError("request_timeout_seconds must be between 1.0 and 120.0.")

    if not (1 <= config.max_concurrency <= 10):
        raise InferenceConfigError("max_concurrency must be between 1 and 10.")

    if not (0 <= config.max_retries <= 5):
        raise InferenceConfigError("max_retries must be between 0 and 5.")

    if not (1 <= config.max_requests_per_run <= 100):
        raise InferenceConfigError("max_requests_per_run must be between 1 and 100.")

    if not (100 <= config.max_tokens_per_run <= 200_000):
        raise InferenceConfigError("max_tokens_per_run must be between 100 and 200000.")

    if not (16 <= config.max_output_tokens <= 65_536):
        raise InferenceConfigError("max_output_tokens must be between 16 and 65536.")

    if not (config.max_output_tokens <= config.max_output_tokens_ceiling <= 65_536):
        raise InferenceConfigError(
            "max_output_tokens_ceiling must be between max_output_tokens and 65536."
        )

    if not (5.0 <= config.max_run_seconds <= 600.0):
        raise InferenceConfigError("max_run_seconds must be between 5.0 and 600.0.")

    if config.max_cost_usd is not None and config.max_cost_usd <= 0:
        raise InferenceConfigError("max_cost_usd must be positive when set.")

    if not (0 <= config.max_tool_calls_per_request <= 16):
        raise InferenceConfigError("max_tool_calls_per_request must be between 0 and 16.")


def _resolve_alias(
    merged: Mapping[str, str],
    primary: str,
    alias: str,
    default: str,
) -> str:
    p_val = merged.get(primary)
    a_val = merged.get(alias)
    if p_val and a_val and p_val != a_val:
        raise InferenceConfigError(
            f"Conflicting configuration values for '{primary}' and '{alias}'."
        )
    return p_val or a_val or default


def load_inference_config(
    env: Mapping[str, str] | None = None,
    *,
    dotenv_path: str | Path | None = None,
    workspace_root: str | Path | None = None,
    prefer_dotenv: bool = False,
) -> GroqInferenceConfig:
    """Load and validate GroqInferenceConfig from *env* (and optional *dotenv_path*)."""
    try:
        merged = load_env_mapping(
            env,
            dotenv_path=dotenv_path,
            workspace_root=workspace_root,
            allowed_prefixes=("GROQ_",),
            allowed_keys=_FORGEZERO_INFERENCE_KEYS,
            prefer_dotenv=prefer_dotenv,
        )
    except EnvParseError as exc:
        raise InferenceConfigError(str(exc)) from exc

    api_key = merged.get("GROQ_API_KEY", "")
    if not api_key:
        raise AuthenticationError("GROQ_API_KEY is required in the environment.")

    def _parse_float(names: tuple[str, ...], default: float) -> float:
        vals: list[tuple[str, float]] = []
        for name in names:
            raw = merged.get(name)
            if raw is not None and raw != "":
                try:
                    vals.append((name, float(raw)))
                except ValueError as exc:
                    raise InferenceConfigError(f"Invalid float for {name}.") from exc
        if len(vals) > 1 and len({v for _, v in vals}) > 1:
            raise InferenceConfigError(
                f"Conflicting float values for {' and '.join(n for n, _ in vals)}."
            )
        return vals[0][1] if vals else default

    def _parse_int(names: tuple[str, ...], default: int) -> int:
        vals: list[tuple[str, int]] = []
        for name in names:
            raw = merged.get(name)
            if raw is not None and raw != "":
                try:
                    vals.append((name, int(raw)))
                except ValueError as exc:
                    raise InferenceConfigError(f"Invalid integer for {name}.") from exc
        if len(vals) > 1 and len({v for _, v in vals}) > 1:
            raise InferenceConfigError(
                f"Conflicting integer values for {' and '.join(n for n, _ in vals)}."
            )
        return vals[0][1] if vals else default

    raw_cost = merged.get("GROQ_MAX_COST_USD")
    max_cost: float | None = 0.50
    if raw_cost is not None and raw_cost != "":
        max_cost = _parse_float(("GROQ_MAX_COST_USD",), 0.50)

    provider = _resolve_alias(merged, "GROQ_PROVIDER", "FORGEZERO_LLM_PROVIDER", ALLOWED_PROVIDER)
    api_base_url = _resolve_alias(merged, "GROQ_API_BASE_URL", "GROQ_BASE_URL", ALLOWED_API_ORIGIN)

    config = GroqInferenceConfig(
        api_key=SecretStr(api_key),
        provider=provider,
        model=merged.get("GROQ_MODEL", ALLOWED_MODEL),
        api_base_url=api_base_url,
        request_timeout_seconds=_parse_float(
            ("GROQ_REQUEST_TIMEOUT_SECONDS", "FORGEZERO_REQUEST_TIMEOUT_SECONDS"), 30.0
        ),
        max_concurrency=_parse_int(
            ("GROQ_MAX_CONCURRENCY", "FORGEZERO_MAX_INFERENCE_CONCURRENCY"), 1
        ),
        max_retries=_parse_int(("GROQ_MAX_RETRIES",), 2),
        max_requests_per_run=_parse_int(("GROQ_MAX_REQUESTS_PER_RUN",), 6),
        max_tokens_per_run=_parse_int(("GROQ_MAX_TOKENS_PER_RUN",), 8000),
        max_output_tokens=_parse_int(("GROQ_MAX_OUTPUT_TOKENS",), 1024),
        max_output_tokens_ceiling=_parse_int(("GROQ_MAX_OUTPUT_TOKENS_CEILING",), 8192),
        max_run_seconds=_parse_float(("GROQ_MAX_RUN_SECONDS",), 120.0),
        max_cost_usd=max_cost,
    )
    validate_inference_config(config)
    return config
