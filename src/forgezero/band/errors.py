"""Sanitized error hierarchy for ForgeZero's BAND communication layer."""

import re
from collections.abc import Iterable

from forgezero.inference.errors import sanitize_error_message

_BAND_SECRET_PATTERN = re.compile(r"band_[A-Za-z0-9_-]{8,}")
_URL_TOKEN_PATTERN = re.compile(
    r"([?&](?:token|access_token|api_key|key|secret)=)[^&\s]+", re.IGNORECASE
)


class BandError(RuntimeError):
    """Base error for BAND operations."""


class BandConfigError(ValueError):
    """Raised when BAND configuration violates required constraints."""


class BandAuthenticationError(BandError):
    """Raised when BAND user or agent credentials are missing, invalid, or mismatched."""


class BandRegistrationError(BandError):
    """Raised when remote agent registration or response parsing fails."""


class BandReconciliationError(BandError):
    """Raised when remote and local agent state require manual reconciliation."""


class BandConnectionError(BandError):
    """Raised when BAND REST or WebSocket connectivity fails."""


class BandRoomError(BandError):
    """Raised when BAND room discovery, creation, or membership fails."""


class BandMessageError(BandError):
    """Raised when BAND message validation or delivery fails."""


def sanitize_band_error(message: str, secrets: Iterable[str] = ()) -> str:
    """Redact BAND/Groq credentials, query tokens, and token patterns from *message*."""
    cleaned = sanitize_error_message(message, secrets=secrets)
    cleaned = _BAND_SECRET_PATTERN.sub("[REDACTED]", cleaned)
    return _URL_TOKEN_PATTERN.sub(r"\1[REDACTED]", cleaned)
