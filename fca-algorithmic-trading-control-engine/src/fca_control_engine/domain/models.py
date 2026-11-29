from __future__ import annotations

from dataclasses import dataclass, field, is_dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN, ROUND_HALF_UP
from enum import Enum
import hashlib
import json
from typing import Any, Dict, FrozenSet, List, Optional, Tuple


ROUNDING_MODES = {
    "ROUND_HALF_EVEN": ROUND_HALF_EVEN,
    "ROUND_HALF_UP": ROUND_HALF_UP,
}

MONEY_QUANT = Decimal("0.01")
BPS_QUANT = Decimal("0.01")
TEN_THOUSAND = Decimal("10000")


def to_decimal(value: Any, field_name: str = "value") -> Decimal:
    """Parse an exact Decimal from string, int, or Decimal. Rejects raw floats to prevent binary drift."""
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(f"{field_name} must be finite")
        return value
    if isinstance(value, bool):
        raise ValueError(f"{field_name} cannot be a boolean")
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            raise ValueError(f"{field_name} cannot be empty")
        try:
            parsed = Decimal(stripped)
        except InvalidOperation as exc:
            raise ValueError(f"Invalid decimal for {field_name}: {value!r}") from exc
        if not parsed.is_finite():
            raise ValueError(f"{field_name} must be finite")
        return parsed
    raise ValueError(
        f"{field_name} must be str, int, or Decimal (got {type(value).__name__}); floats are disallowed for exact accounting"
    )


def quantize_money(amount: Decimal, rounding_mode: str = "ROUND_HALF_EVEN") -> Decimal:
    """Round a monetary quantity to 2 decimal places (GBP minor unit) using the configured rounding mode."""
    mode = ROUNDING_MODES.get(rounding_mode)
    if mode is None:
        raise ValueError(f"Unsupported rounding_mode: {rounding_mode!r}")
    return amount.quantize(MONEY_QUANT, rounding=mode)


def quantize_bps(bps: Decimal, rounding_mode: str = "ROUND_HALF_EVEN") -> Decimal:
    """Round basis points to 2 decimal places using the configured rounding mode."""
    mode = ROUNDING_MODES.get(rounding_mode)
    if mode is None:
        raise ValueError(f"Unsupported rounding_mode: {rounding_mode!r}")
    return bps.quantize(BPS_QUANT, rounding=mode)


def parse_utc(value: Any, field_name: str = "timestamp_utc") -> datetime:
    """Parse an ISO-8601 UTC timestamp. Requires explicit UTC offset ('Z' or '+00:00')."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ValueError(f"{field_name} must be timezone-aware UTC")
        return value.astimezone(timezone.utc)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty ISO-8601 UTC string")
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid ISO-8601 timestamp for {field_name}: {value!r}") from exc
    if dt.tzinfo is None:
        raise ValueError(f"{field_name} must include UTC timezone offset ('Z' or '+00:00')")
    return dt.astimezone(timezone.utc)


def format_utc(dt: datetime) -> str:
    """Format a timezone-aware datetime as canonical ISO-8601 UTC string with 'Z' suffix."""
    utc_dt = dt.astimezone(timezone.utc)
    if utc_dt.microsecond:
        return utc_dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def serialize_value(obj: Any) -> Any:
    """Deterministically convert domain objects, Decimals, datetimes, Enums, and sets to JSON-safe structures."""
    if obj is None or isinstance(obj, (bool, int, str)):
        return obj
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, datetime):
        return format_utc(obj)
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, (set, frozenset)):
        return sorted(serialize_value(item) for item in obj)
    if isinstance(obj, (list, tuple)):
        return [serialize_value(item) for item in obj]
    if isinstance(obj, dict):
        return {str(k): serialize_value(v) for k, v in sorted(obj.items(), key=lambda kv: str(kv[0]))}
    if is_dataclass(obj):
        return {
            field_name: serialize_value(getattr(obj, field_name))
            for field_name in obj.__dataclass_fields__
        }
    return str(obj)


def canonical_json(obj: Any) -> str:
    return json.dumps(serialize_value(obj), sort_keys=True, separators=(",", ":"))


def canonical_sha256(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class StrategyStatus(str, Enum):
    APPROVED = "APPROVED"
    TESTING = "TESTING"
    SUSPENDED = "SUSPENDED"
    RETIRED = "RETIRED"


class DecisionStatus(str, Enum):
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    BLOCKED_FAIL_CLOSED = "BLOCKED_FAIL_CLOSED"
    RECONCILIATION_REQUIRED = "RECONCILIATION_REQUIRED"


class ReservationStatus(str, Enum):
    RESERVED = "RESERVED"
    COMMITTED = "COMMITTED"
    RELEASED = "RELEASED"
    AMBIGUOUS_PENDING_RECONCILIATION = "AMBIGUOUS_PENDING_RECONCILIATION"


class ExecutionStatus(str, Enum):
    FILLED = "FILLED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    REJECTED = "REJECTED"
    AMBIGUOUS_TIMEOUT = "AMBIGUOUS_TIMEOUT"


class EngineMode(str, Enum):
    RUNNING = "RUNNING"
    DEGRADED_FAIL_CLOSED = "DEGRADED_FAIL_CLOSED"
    GLOBAL_HALTED = "GLOBAL_HALTED"


class AlertSeverity(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


@dataclass(frozen=True)
class ChangeApproval:
    change_id: str
    requested_by: str
    approved_by: str
    approved_utc: datetime
    ticket_ref: str
    test_evidence_ref: str
    summary: str


@dataclass(frozen=True)
class StrategyLimits:
    max_order_quantity: Decimal
    max_order_notional_gbp: Decimal
    max_gross_notional_gbp: Decimal
    price_collar_bps: Decimal
    max_messages_per_window: int
    allowed_instruments: FrozenSet[str] = field(default_factory=frozenset)


@dataclass(frozen=True)
class PolicyVersion:
    policy_version: str
    effective_utc: datetime
    base_currency: str
    rounding_mode: str
    max_quote_age_seconds: int
    global_max_gross_notional_gbp: Decimal
    global_max_messages_per_window: int
    rate_limit_window_seconds: int
    default_price_collar_bps: Decimal
    restricted_instruments: FrozenSet[str]
    strategy_limits: Dict[str, StrategyLimits]
    change_approval: ChangeApproval
    checksum_sha256: str


@dataclass(frozen=True)
class StrategyRecord:
    strategy_id: str
    strategy_version: str
    name: str
    owner: str
    status: StrategyStatus
    approved_by: Optional[str]
    approved_utc: Optional[datetime]
    change_id: str
    test_evidence_ref: str


@dataclass(frozen=True)
class ControlMapping:
    control_id: str
    theme: str
    title: str
    description: str
    owner_role: str
    enforcement_point: str
    failure_mode: str
    required_evidence: Tuple[str, ...]


@dataclass(frozen=True)
class ControlMatrix:
    matrix_version: str
    effective_utc: datetime
    reference_source: str
    disclaimer: str
    applicability_assumptions: Tuple[str, ...]
    controls: Tuple[ControlMapping, ...]

    def by_id(self) -> Dict[str, ControlMapping]:
        return {c.control_id: c for c in self.controls}


@dataclass(frozen=True)
class MarketQuote:
    instrument: str
    currency: str
    bid: Decimal
    ask: Decimal
    mid: Decimal
    timestamp_utc: datetime
    source: str = "SYNTHETIC_FIXTURE"


@dataclass(frozen=True)
class OrderIntent:
    intent_id: str
    idempotency_key: str
    correlation_id: str
    strategy_id: str
    instrument: str
    side: Side
    quantity: Decimal
    limit_price: Decimal
    currency: str
    timestamp_utc: datetime
    risk_reducing: bool = False

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "OrderIntent":
        side_raw = str(data["side"]).upper()
        try:
            side = Side(side_raw)
        except ValueError as exc:
            raise ValueError(f"Unsupported side: {side_raw!r}") from exc
        return cls(
            intent_id=str(data["intent_id"]),
            idempotency_key=str(data.get("idempotency_key") or data["intent_id"]),
            correlation_id=str(data["correlation_id"]),
            strategy_id=str(data["strategy_id"]),
            instrument=str(data["instrument"]),
            side=side,
            quantity=to_decimal(data["quantity"], "quantity"),
            limit_price=to_decimal(data["limit_price"], "limit_price"),
            currency=str(data.get("currency", "GBP")).upper(),
            timestamp_utc=parse_utc(data["timestamp_utc"], "timestamp_utc"),
            risk_reducing=bool(data.get("risk_reducing", False)),
        )


@dataclass(frozen=True)
class CheckResult:
    control_id: str
    check_name: str
    passed: bool
    code: str
    message: str
    details: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ExposureReservation:
    reservation_id: str
    intent_id: str
    idempotency_key: str
    correlation_id: str
    strategy_id: str
    instrument: str
    notional_gbp: Decimal
    status: ReservationStatus
    created_utc: datetime
    updated_utc: datetime
    venue_order_id: Optional[str] = None
    notes: str = ""


@dataclass(frozen=True)
class ExecutionResult:
    status: ExecutionStatus
    venue_order_id: Optional[str]
    filled_quantity: Decimal
    filled_notional_gbp: Decimal
    message: str


@dataclass(frozen=True)
class ControlDecision:
    intent_id: str
    idempotency_key: str
    correlation_id: str
    policy_version: str
    policy_checksum: str
    strategy_id: str
    strategy_version: Optional[str]
    status: DecisionStatus
    notional_gbp: Optional[Decimal]
    reservation_id: Optional[str]
    execution_result: Optional[ExecutionResult]
    checks: Tuple[CheckResult, ...]
    decided_utc: datetime
    engine_mode: EngineMode
    reference_quote_utc: Optional[datetime] = None
    reference_mid_price: Optional[Decimal] = None


@dataclass(frozen=True)
class HaltRecord:
    scope: str  # "GLOBAL" or strategy_id
    actor: str
    reason: str
    incident_ticket: str
    correlation_id: str
    halted_utc: datetime


@dataclass(frozen=True)
class RestartAuthorisation:
    requested_by: str
    approved_by: str
    incident_ticket: str
    reconciliation_confirmed: bool
    reason: str
    correlation_id: str
    requested_utc: datetime
    strategy_id: Optional[str] = None


@dataclass(frozen=True)
class AlertEvent:
    alert_id: str
    timestamp_utc: datetime
    severity: AlertSeverity
    control_id: str
    code: str
    message: str
    correlation_id: str
    strategy_id: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AuditEvent:
    seq: int
    timestamp_utc: datetime
    event_type: str
    correlation_id: str
    policy_version: str
    actor: str
    payload: Dict[str, Any]
    prev_hash: str
    event_hash: str
