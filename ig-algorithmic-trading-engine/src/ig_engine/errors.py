"""Domain exception hierarchy for the IG Algorithmic Trading Engine."""

from __future__ import annotations


class EngineError(Exception):
    """Base error for all IG engine failures."""


class EndpointNotAllowedError(EngineError):
    """Raised when a configured or requested URL is outside the demo allowlist."""


class LiveEndpointForbiddenError(EndpointNotAllowedError):
    """Raised explicitly when a live IG production endpoint is detected."""


class AuthenticationError(EngineError):
    """Raised when session creation, refresh, or token validation fails."""


class InstrumentNotFoundError(EngineError):
    """Raised when an EPIC cannot be resolved in the instrument catalogue."""


class StreamUnavailableError(EngineError):
    """Raised when the streaming feed is disconnected, stale, or unhealthy."""


class RiskRejectionError(EngineError):
    """Raised when pre-trade validation or risk controls reject an intent."""

    def __init__(self, message: str, reasons: list[str] | None = None) -> None:
        super().__init__(message)
        self.reasons = list(reasons or [])


class ConfirmationError(EngineError):
    """Raised when deal-reference confirmation fails, times out, or is ambiguous."""


class TransportTimeoutError(EngineError):
    """Raised when a broker REST submission times out in an ambiguous state."""
