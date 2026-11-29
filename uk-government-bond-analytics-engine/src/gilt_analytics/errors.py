"""Domain-specific exception hierarchy for the UK Government Bond Analytics Engine."""

from __future__ import annotations


class GiltAnalyticsError(Exception):
    """Base exception for all UK gilt analytics errors."""


class ValidationError(GiltAnalyticsError):
    """Raised when an instrument, market input, or portfolio fails contract validation."""


class UnsupportedInstrumentError(ValidationError):
    """Raised when an unsupported bond type (e.g., index-linked gilt) is submitted."""


class StaleDataError(GiltAnalyticsError):
    """Raised when fixture or market data exceeds configured staleness thresholds."""


class ConvergenceError(GiltAnalyticsError):
    """Raised when a numerical solver (YTM, Z-spread, bootstrap) fails to converge."""


class CurveBootstrapError(GiltAnalyticsError):
    """Raised when GBP yield curve construction or bootstrapping fails."""


class RiskLimitBreachError(GiltAnalyticsError):
    """Raised when a portfolio breaches configured risk or concentration limits."""
