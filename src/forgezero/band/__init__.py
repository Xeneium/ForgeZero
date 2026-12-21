"""Official BAND SDK communication layer for ForgeZero."""

from forgezero.band.bridge import (
    DiagnosticReplyOutcome,
    DiagnosticResponder,
    DiagnosticRoomManager,
)
from forgezero.band.config import (
    ALLOWED_BAND_REST_ORIGINS,
    ALLOWED_BAND_WS_ORIGINS,
    DEFAULT_BAND_REST_URL,
    DEFAULT_BAND_WS_URL,
    BandConfig,
    load_band_config,
    validate_band_config,
)
from forgezero.band.credentials import AgentCredentialRecord, CredentialStore
from forgezero.band.errors import (
    BandAuthenticationError,
    BandConfigError,
    BandConnectionError,
    BandError,
    BandMessageError,
    BandReconciliationError,
    BandRegistrationError,
    BandRoomError,
    sanitize_band_error,
)
from forgezero.band.events import (
    BoundedDeduplicator,
    InboundBandMessage,
    parse_and_validate_event,
    should_respond,
    summarize_event_schema,
)
from forgezero.band.provisioning import (
    AgentProvisioningStatus,
    BandProvisioner,
    RegistrationState,
)
from forgezero.band.transport import BandAgentTransport, ConnectionState

__all__ = [
    "ALLOWED_BAND_REST_ORIGINS",
    "ALLOWED_BAND_WS_ORIGINS",
    "AgentCredentialRecord",
    "AgentProvisioningStatus",
    "BandAgentTransport",
    "BandAuthenticationError",
    "BandConfig",
    "BandConfigError",
    "BandConnectionError",
    "BandError",
    "BandMessageError",
    "BandProvisioner",
    "BandReconciliationError",
    "BandRegistrationError",
    "BandRoomError",
    "BoundedDeduplicator",
    "ConnectionState",
    "CredentialStore",
    "DEFAULT_BAND_REST_URL",
    "DEFAULT_BAND_WS_URL",
    "DiagnosticReplyOutcome",
    "DiagnosticResponder",
    "DiagnosticRoomManager",
    "InboundBandMessage",
    "RegistrationState",
    "load_band_config",
    "parse_and_validate_event",
    "sanitize_band_error",
    "should_respond",
    "summarize_event_schema",
    "validate_band_config",
]
