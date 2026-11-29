"""Domain exception hierarchy — every safety and reliability control fails closed."""

from __future__ import annotations

from typing import Any, Dict, Optional


class GatewayError(Exception):
    """Base error for all Unified UK Broker Gateway failures."""

    code: str = "GATEWAY_ERROR"
    http_status: int = 400

    def __init__(self, message: str, *, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.message = message
        self.details: Dict[str, Any] = details or {}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "error_code": self.code,
            "message": self.message,
            "details": self.details,
        }


class SafetyGuardrailError(GatewayError):
    code = "SAFETY_GUARDRAIL_VIOLATION"
    http_status = 403


class InvalidDecimalError(GatewayError):
    code = "INVALID_DECIMAL_CONTRACT"
    http_status = 422


class InvalidStateTransitionError(GatewayError):
    code = "INVALID_STATE_TRANSITION"
    http_status = 409


class ExplicitRoutingRequiredError(GatewayError):
    code = "EXPLICIT_BROKER_ROUTING_REQUIRED"
    http_status = 422


class CapabilityNotSupportedError(GatewayError):
    code = "CAPABILITY_NOT_SUPPORTED"
    http_status = 422


class InstrumentNotFoundError(GatewayError):
    code = "INSTRUMENT_NOT_FOUND"
    http_status = 404


class CredentialStaleError(GatewayError):
    code = "CREDENTIAL_STALE_OR_MISSING"
    http_status = 401


class MarketDataStaleError(GatewayError):
    code = "MARKET_DATA_STALE_OR_UNENTITLED"
    http_status = 412


class PreTradeRiskError(GatewayError):
    code = "PRE_TRADE_RISK_REJECTED"
    http_status = 422


class IdempotencyConflictError(GatewayError):
    code = "IDEMPOTENCY_PAYLOAD_CONFLICT"
    http_status = 409


class AmbiguousOrderError(GatewayError):
    code = "AMBIGUOUS_ORDER_RECONCILIATION_REQUIRED"
    http_status = 409


class CircuitBreakerOpenError(GatewayError):
    code = "BROKER_CIRCUIT_BREAKER_OPEN"
    http_status = 503


class BrokerTransportError(GatewayError):
    """Transient transport error where submission outcome may be ambiguous."""

    code = "BROKER_TRANSPORT_ERROR"
    http_status = 502

    def __init__(
        self,
        message: str,
        *,
        ambiguous: bool = False,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message, details=details)
        self.ambiguous = ambiguous


class BrokerRejectionError(GatewayError):
    """Explicit synchronous rejection from a broker (order definitely not accepted)."""

    code = "BROKER_ORDER_REJECTED"
    http_status = 422


class OrderNotFoundError(GatewayError):
    code = "ORDER_NOT_FOUND"
    http_status = 404
