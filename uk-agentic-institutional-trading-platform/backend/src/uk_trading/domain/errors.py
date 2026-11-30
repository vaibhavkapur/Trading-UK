"""Typed platform errors.

Every error carries a stable ``code`` used by the API, audit log and tests.
Missing prices, FX or unsupported products are always explicit errors, never
zeros or silent fallbacks.
"""

from __future__ import annotations

from typing import Any, Dict, Optional


class PlatformError(Exception):
    code = "PLATFORM_ERROR"
    http_status = 500

    def __init__(self, message: str, *, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.message = message
        self.details: Dict[str, Any] = dict(details or {})

    def to_dict(self) -> Dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details}


class ValidationFailure(PlatformError):
    code = "VALIDATION_ERROR"
    http_status = 422


class StaleData(PlatformError):
    code = "STALE_DATA"
    http_status = 409


class MissingFX(PlatformError):
    code = "MISSING_FX"
    http_status = 409


class MissingMarketData(PlatformError):
    code = "MISSING_MARKET_DATA"
    http_status = 409


class PolicyDenied(PlatformError):
    code = "POLICY_DENIED"
    http_status = 403


class CapabilityUnsupported(PlatformError):
    code = "CAPABILITY_UNSUPPORTED"
    http_status = 422


class ApprovalExpired(PlatformError):
    code = "APPROVAL_EXPIRED"
    http_status = 409


class ApprovalInvalid(PlatformError):
    code = "APPROVAL_INVALID"
    http_status = 409


class ReconciliationRequired(PlatformError):
    code = "RECONCILIATION_REQUIRED"
    http_status = 409


class KillSwitchActive(PlatformError):
    code = "KILL_SWITCH_ACTIVE"
    http_status = 423


class Forbidden(PlatformError):
    code = "FORBIDDEN"
    http_status = 403


class Unauthenticated(PlatformError):
    code = "UNAUTHENTICATED"
    http_status = 401


class NotFound(PlatformError):
    code = "NOT_FOUND"
    http_status = 404


class Conflict(PlatformError):
    code = "CONFLICT"
    http_status = 409


class ModeViolation(PlatformError):
    code = "MODE_VIOLATION"
    http_status = 403


class IntegrationFailure(PlatformError):
    """A sibling adapter failed, timed out or returned malformed output."""

    code = "INTEGRATION_ERROR"
    http_status = 502


class IntegrationTimeout(IntegrationFailure):
    code = "INTEGRATION_TIMEOUT"
    http_status = 504


class ToolDenied(PlatformError):
    """An agent attempted a tool outside its allowlist (always fails closed)."""

    code = "TOOL_DENIED"
    http_status = 403


class StoreUnavailable(PlatformError):
    """Policy/risk store unavailable: every dependent action fails closed."""

    code = "STORE_UNAVAILABLE"
    http_status = 503
