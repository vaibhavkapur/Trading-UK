"""Structured exception hierarchy for the Trading 212 trading engine."""

from __future__ import annotations

from typing import Optional


class T212EngineError(Exception):
    """Base exception for all engine errors."""


class HostNotAllowedError(T212EngineError):
    """Raised when a URL points outside the Trading 212 demo host allowlist."""


class CredentialsMissingError(T212EngineError):
    """Raised when external demo mode is requested without required credentials."""


class UnsupportedCapabilityError(T212EngineError):
    """Raised when an unsupported account type, order type, or feature is requested."""


class ValidationError(T212EngineError):
    """Raised when instrument, currency, quantity, price, or risk validation fails."""


class StaleDataError(ValidationError):
    """Raised when market quote or FX data exceeds configured staleness bounds."""


class RateLimitExceededError(T212EngineError):
    """Raised when HTTP 429 retries are exhausted or wait exceeds configured ceiling."""

    def __init__(
        self,
        message: str,
        *,
        endpoint: str,
        retry_after_seconds: Optional[float] = None,
        attempts: int = 0,
    ) -> None:
        super().__init__(message)
        self.endpoint = endpoint
        self.retry_after_seconds = retry_after_seconds
        self.attempts = attempts


class TransportError(T212EngineError):
    """Base class for HTTP transport failures."""


class AmbiguousOrderOutcomeError(TransportError):
    """Raised when an order mutation ends in an ambiguous transport/HTTP outcome.

    Examples: socket timeout after request dispatch, connection reset, or 502/503/504.
    Callers MUST reconcile broker state rather than blindly retrying.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: Optional[int] = None,
        reason: str = "ambiguous_transport_error",
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.reason = reason


class BrokerAPIError(TransportError):
    """Raised on deterministic non-2xx HTTP responses from Trading 212."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        endpoint: str,
        body: str = "",
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.endpoint = endpoint
        self.body = body


class ReconciliationError(T212EngineError):
    """Raised when order or cash/portfolio reconciliation cannot complete cleanly."""
