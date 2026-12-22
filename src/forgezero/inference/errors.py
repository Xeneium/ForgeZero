"""Sanitized error hierarchy for ForgeZero's Groq intelligence layer."""

import re
from collections.abc import Iterable

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?<![A-Za-z0-9_])gsk_[A-Za-z0-9_-]{8,}"),
    re.compile(r"(?<![A-Za-z0-9_])sk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"(?<![A-Za-z0-9_])AIza[0-9A-Za-z_-]{35}"),
    re.compile(r"(?<![A-Za-z0-9_])hf_[A-Za-z0-9]{20,}"),
    re.compile(r"(?<![A-Za-z0-9_])(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"),
    re.compile(r"(?<![A-Za-z0-9_])xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"(?<![A-Za-z0-9_])(?:AKIA|ASIA)[0-9A-Z]{16}"),
    re.compile(r"(?<![A-Za-z0-9_])eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    re.compile(
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)"
    ),
    re.compile(r"(?P<scheme>[a-z][a-z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@", re.IGNORECASE),
    re.compile(r"Bearer\s+[A-Za-z0-9._-]+", re.IGNORECASE),
    re.compile(
        r"(?P<qprefix>[?&](?:api[_-]?key|token|access_token|key|secret)=)[^&\s'\"]+",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:api[_-]?key|client[_-]?secret|secret[_-]?key|access_token|refresh_token|"
        r"auth_token|private[_-]?key|password|passwd)"
        r"\s*[=:]\s*['\"]?[^\s'\",;]{8,}['\"]?",
        re.IGNORECASE,
    ),
)


class InferenceError(RuntimeError):
    """Base error for Groq inference operations."""


class InferenceConfigError(ValueError):
    """Raised when inference configuration violates required constraints."""


class AuthenticationError(InferenceError):
    """Raised on missing, invalid, or rejected credentials (non-retryable)."""


class RateLimitError(InferenceError):
    """Raised when Groq rate limits (HTTP 429) are encountered."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class TransientInferenceError(InferenceError):
    """Raised on transient network or 5xx provider failures."""


class InferenceTimeoutError(InferenceError):
    """Raised when an inference request exceeds its deadline."""


class BudgetExceededError(InferenceError):
    """Raised when request, token, time, or cost budgets are exhausted."""


class ResponseValidationError(InferenceError):
    """Raised when model output fails schema validation."""


class ToolExecutionError(InferenceError):
    """Raised when a tool invocation is unauthorized, malformed, or fails."""


def sanitize_error_message(message: str, secrets: Iterable[str] = ()) -> str:
    """Redact known secret values and common credential patterns from *message*.

    Note: Pattern-based redaction is best-effort and incomplete; unknown secret
    formats or confidential prose cannot be detected reliably.
    """
    sanitized = message
    for secret in secrets:
        if secret:
            sanitized = sanitized.replace(secret, "[REDACTED]")
    for pattern in _SECRET_PATTERNS:
        if "scheme" in pattern.groupindex:
            sanitized = pattern.sub(r"\g<scheme>[REDACTED]@", sanitized)
        elif "qprefix" in pattern.groupindex:
            sanitized = pattern.sub(r"\g<qprefix>[REDACTED]", sanitized)
        else:
            sanitized = pattern.sub("[REDACTED]", sanitized)
    return sanitized
