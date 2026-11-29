"""Exact-decimal domain types, enums, and UTC timestamp utilities."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from enum import Enum
from typing import Any, Callable, Dict, List, Optional


MONEY_QUANTUM = Decimal("0.01")
PRICE_QUANTUM = Decimal("0.0001")
RATE_QUANTUM = Decimal("0.000001")


def quantize_money(value: Decimal) -> Decimal:
    """Round monetary amounts to 2 decimal places using ROUND_HALF_UP."""
    return value.quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP)


def quantize_price(value: Decimal) -> Decimal:
    """Round quote prices/distances to 4 decimal places using ROUND_HALF_UP."""
    return value.quantize(PRICE_QUANTUM, rounding=ROUND_HALF_UP)


def parse_utc(value: str) -> datetime:
    """Parse an ISO-8601 UTC timestamp string into an aware UTC datetime."""
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_utc(dt: datetime) -> str:
    """Format a datetime as an ISO-8601 UTC string with trailing Z."""
    utc_dt = dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_now() -> datetime:
    """Default system UTC clock."""
    return datetime.now(timezone.utc)


ClockFn = Callable[[], datetime]


class ProductType(str, Enum):
    CFD = "CFD"
    SPREAD_BET = "SPREAD_BET"


class MarketStatus(str, Enum):
    TRADEABLE = "TRADEABLE"
    CLOSED = "CLOSED"
    EDITS_ONLY = "EDITS_ONLY"
    ON_AUCTION = "ON_AUCTION"
    OFFLINE = "OFFLINE"
    SUSPENDED = "SUSPENDED"


class Direction(str, Enum):
    BUY = "BUY"
    SELL = "SELL"

    def opposite(self) -> "Direction":
        return Direction.SELL if self is Direction.BUY else Direction.BUY


class OrderAction(str, Enum):
    OPEN = "OPEN"
    CLOSE = "CLOSE"


class OrderType(str, Enum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"


class DistanceUnit(str, Enum):
    POINTS = "POINTS"
    PERCENTAGE = "PERCENTAGE"


class MarginFactorUnit(str, Enum):
    PERCENTAGE = "PERCENTAGE"
    POINTS = "POINTS"


class DealStatus(str, Enum):
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"


class PositionStatus(str, Enum):
    OPEN = "OPEN"
    CLOSED = "CLOSED"


class StreamState(str, Enum):
    DISCONNECTED = "DISCONNECTED"
    CONNECTING = "CONNECTING"
    CONNECTED = "CONNECTED"
    RECONNECTING = "RECONNECTING"


@dataclass(frozen=True)
class DealingRules:
    min_deal_size: Decimal
    max_deal_size: Decimal
    size_increment: Decimal
    min_normal_stop_or_limit_distance: Decimal
    min_normal_stop_or_limit_distance_unit: DistanceUnit
    min_controlled_risk_stop_distance: Decimal
    min_controlled_risk_stop_distance_unit: DistanceUnit
    max_stop_or_limit_distance: Decimal
    max_stop_or_limit_distance_unit: DistanceUnit
    min_step_distance: Decimal
    market_order_preference: str = "AVAILABLE_DEFAULT_ON"
    trailing_stops_preference: str = "AVAILABLE"

    def min_stop_distance_in_points(
        self, reference_price: Decimal, guaranteed_stop: bool = False
    ) -> Decimal:
        """Convert minimum stop/limit rule into quote points."""
        if guaranteed_stop:
            raw = self.min_controlled_risk_stop_distance
            unit = self.min_controlled_risk_stop_distance_unit
        else:
            raw = self.min_normal_stop_or_limit_distance
            unit = self.min_normal_stop_or_limit_distance_unit
        if unit is DistanceUnit.PERCENTAGE:
            return quantize_price(reference_price * raw / Decimal("100"))
        return raw

    def max_stop_distance_in_points(self, reference_price: Decimal) -> Decimal:
        """Convert maximum stop/limit rule into quote points."""
        if self.max_stop_or_limit_distance_unit is DistanceUnit.PERCENTAGE:
            return quantize_price(
                reference_price * self.max_stop_or_limit_distance / Decimal("100")
            )
        return self.max_stop_or_limit_distance


@dataclass(frozen=True)
class MarketSnapshot:
    bid: Decimal
    offer: Decimal
    update_time_utc: datetime
    high: Optional[Decimal] = None
    low: Optional[Decimal] = None
    net_change: Optional[Decimal] = None
    delay_time: int = 0

    @property
    def mid(self) -> Decimal:
        return quantize_price((self.bid + self.offer) / Decimal("2"))

    @property
    def spread(self) -> Decimal:
        return quantize_price(self.offer - self.bid)


@dataclass(frozen=True)
class Instrument:
    epic: str
    instrument_name: str
    instrument_type: str
    product_type: ProductType
    expiry: str
    market_status: MarketStatus
    currency_code: str
    scaling_factor: Decimal
    value_of_one_pip: Decimal
    one_pip_means: str
    contract_size: Decimal
    margin_factor: Decimal
    margin_factor_unit: MarginFactorUnit
    dealing_rules: DealingRules
    snapshot: MarketSnapshot

    def entry_price(self, direction: Direction, quote: Optional[MarketSnapshot] = None) -> Decimal:
        snap = quote or self.snapshot
        return snap.offer if direction is Direction.BUY else snap.bid

    def exit_price(self, position_direction: Direction, quote: Optional[MarketSnapshot] = None) -> Decimal:
        snap = quote or self.snapshot
        return snap.bid if position_direction is Direction.BUY else snap.offer


@dataclass(frozen=True)
class PriceTick:
    epic: str
    bid: Decimal
    offer: Decimal
    market_status: MarketStatus
    timestamp_utc: datetime
    seq: int = 0

    def to_snapshot(self) -> MarketSnapshot:
        return MarketSnapshot(
            bid=self.bid,
            offer=self.offer,
            update_time_utc=self.timestamp_utc,
        )


@dataclass(frozen=True)
class AccountState:
    account_id: str
    account_name: str
    account_type: str
    currency: str
    balance: Decimal
    deposit: Decimal
    profit_loss: Decimal
    available: Decimal
    equity: Decimal
    updated_at_utc: datetime


@dataclass(frozen=True)
class OrderIntent:
    intent_id: str
    correlation_id: str
    action: OrderAction
    epic: str
    direction: Direction
    size: Decimal
    order_type: OrderType = OrderType.MARKET
    stop_level: Optional[Decimal] = None
    stop_distance: Optional[Decimal] = None
    limit_level: Optional[Decimal] = None
    limit_distance: Optional[Decimal] = None
    guaranteed_stop: bool = False
    target_deal_id: Optional[str] = None
    created_at_utc: datetime = field(default_factory=utc_now)


@dataclass(frozen=True)
class AffectedDeal:
    deal_id: str
    status: str  # OPENED, AMENDED, PARTIALLY_CLOSED, FULLY_CLOSED, DELETED


@dataclass(frozen=True)
class DealConfirmation:
    deal_reference: str
    deal_id: Optional[str]
    epic: str
    direction: Direction
    deal_status: DealStatus
    status: str  # OPEN, AMENDED, CLOSED, DELETED, REJECTED
    reason: str  # SUCCESS, INSUFFICIENT_FUNDS, ATTACHED_ORDER_LEVEL_ERROR, etc.
    size: Decimal
    level: Optional[Decimal]
    stop_level: Optional[Decimal]
    limit_level: Optional[Decimal]
    profit: Optional[Decimal]
    profit_currency: Optional[str]
    affected_deals: List[AffectedDeal]
    confirmed_at_utc: datetime


@dataclass(frozen=True)
class ExposureBreakdown:
    epic: str
    product_type: ProductType
    direction: Direction
    size: Decimal
    reference_price: Decimal
    quote_currency: str
    account_currency: str
    fx_rate_to_account: Decimal
    notional_quote_ccy: Decimal
    notional_account_ccy: Decimal
    required_margin_account_ccy: Decimal
    stop_distance_points: Optional[Decimal]
    stop_risk_account_ccy: Optional[Decimal]


@dataclass(frozen=True)
class RiskDecision:
    approved: bool
    reasons: List[str]
    exposure: Optional[ExposureBreakdown] = None
    resolved_stop_level: Optional[Decimal] = None
    resolved_limit_level: Optional[Decimal] = None


@dataclass
class Position:
    deal_id: str
    deal_reference: str
    epic: str
    product_type: ProductType
    direction: Direction
    size: Decimal
    open_level: Decimal
    stop_level: Optional[Decimal]
    limit_level: Optional[Decimal]
    currency: str
    notional_gbp: Decimal
    margin_gbp: Decimal
    stop_risk_gbp: Optional[Decimal]
    status: PositionStatus
    opened_at_utc: datetime
    closed_at_utc: Optional[datetime] = None
    realized_pnl_gbp: Optional[Decimal] = None


@dataclass(frozen=True)
class ExecutionResult:
    intent: OrderIntent
    risk_decision: RiskDecision
    deal_reference: Optional[str]
    confirmation: Optional[DealConfirmation]
    position: Optional[Position]
    reconciled: bool = False
    error: Optional[str] = None

    @property
    def accepted(self) -> bool:
        return (
            self.risk_decision.approved
            and self.confirmation is not None
            and self.confirmation.deal_status is DealStatus.ACCEPTED
        )


@dataclass(frozen=True)
class AuditEvent:
    event_id: str
    correlation_id: str
    config_version: str
    event_type: str
    timestamp_utc: datetime
    payload: Dict[str, Any]
