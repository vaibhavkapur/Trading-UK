"""Deterministic domain and transport exceptions."""

from __future__ import annotations

from typing import Optional


class SaxoEngineError(Exception):
    """Base error with machine-readable error code and optional correlation ID."""

    code: str = "SAXO_ENGINE_ERROR"

    def __init__(
        self,
        message: str,
        *,
        code: Optional[str] = None,
        correlation_id: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code
        self.correlation_id = correlation_id


class LiveEndpointForbiddenError(SaxoEngineError):
    """Raised when a live (non-SIM) Saxo endpoint or environment is configured."""

    code = "LIVE_ENDPOINT_FORBIDDEN"


class TokenExpiredError(SaxoEngineError):
    """Raised deterministically when an OAuth token is expired and cannot be refreshed."""

    code = "TOKEN_EXPIRED"


class TokenRefreshError(SaxoEngineError):
    """Raised when refreshing an OAuth token fails."""

    code = "TOKEN_REFRESH_FAILED"


class InvalidInstrumentKeyError(SaxoEngineError):
    """Raised when a UIC or AssetType is syntactically or semantically invalid."""

    code = "INVALID_INSTRUMENT_KEY"


class InstrumentNotFoundError(SaxoEngineError):
    """Raised when a valid (UIC, AssetType) pair does not exist in reference data."""

    code = "INSTRUMENT_NOT_FOUND"


class MarketDataUnavailableError(SaxoEngineError):
    """Raised when SIM market data is unavailable and fixture fallback is disabled or absent."""

    code = "MARKET_DATA_UNAVAILABLE"


class OrderValidationError(SaxoEngineError):
    """Raised when an order intent fails pre-trade validation before reaching the broker."""

    code = "ORDER_VALIDATION_FAILED"


class StaleMarketDataError(OrderValidationError):
    """Raised when quote data exceeds the configured staleness threshold."""

    code = "STALE_MARKET_DATA"


class AmbiguousExecutionError(SaxoEngineError):
    """Raised when broker submission outcome is unknown and requires reconciliation before retry."""

    code = "AMBIGUOUS_EXECUTION_RECON_REQUIRED"


class ReconciliationError(SaxoEngineError):
    """Raised when broker reconciliation encounters an unrecoverable state."""

    code = "RECONCILIATION_ERROR"
