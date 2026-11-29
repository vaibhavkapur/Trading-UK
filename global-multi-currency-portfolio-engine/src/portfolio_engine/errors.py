"""Domain exceptions for the Global Multi-Currency Portfolio Engine."""

from __future__ import annotations


class PortfolioEngineError(Exception):
    """Base exception for all portfolio accounting domain errors."""


class ValidationError(PortfolioEngineError):
    """Raised when an input event, currency, timestamp, or configuration is invalid."""


class UnbalancedEntryError(PortfolioEngineError):
    """Raised when a journal entry fails per-currency debit/credit balance checks."""


class DuplicateEventConflictError(PortfolioEngineError):
    """Raised when an event_id is replayed with a different payload fingerprint."""


class InsufficientPositionError(PortfolioEngineError):
    """Raised when a sell exceeds held quantity and shorting is disabled."""


class MissingFxRateError(PortfolioEngineError):
    """Raised when no valid as-of FX path exists to translate into base currency."""


class StaleFxRateError(MissingFxRateError):
    """Raised when only stale FX quotes exist relative to the configured staleness limit."""


class MissingPriceError(PortfolioEngineError):
    """Raised when an open position lacks a valid as-of market price."""


class StalePriceError(MissingPriceError):
    """Raised when an instrument's market price exceeds configured staleness bounds."""


class ReconciliationError(PortfolioEngineError):
    """Raised when an accounting invariant or reconciliation check fails."""
