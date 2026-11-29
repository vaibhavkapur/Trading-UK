"""Core Saxo multi-asset domain models."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

from saxo_engine.domain.exceptions import InvalidInstrumentKeyError
from saxo_engine.domain.money import (
    ZERO,
    ensure_utc,
    format_utc_timestamp,
    round_money,
    to_decimal,
)


class AssetType(str, Enum):
    """Saxo OpenAPI AssetType values modelled by this engine."""

    STOCK = "Stock"
    FX_SPOT = "FxSpot"
    ETF = "Etf"
    CFD_ON_STOCK = "CfdOnStock"
    STOCK_OPTION = "StockOption"
    BOND = "Bond"
    CONTRACT_FUTURES = "ContractFutures"

    @classmethod
    def parse(cls, value: str) -> "AssetType":
        if not isinstance(value, str) or not value.strip():
            raise InvalidInstrumentKeyError(f"AssetType must be a non-empty string, got {value!r}")
        for member in cls:
            if member.value == value:
                return member
        valid = ", ".join(m.value for m in cls)
        raise InvalidInstrumentKeyError(
            f"Unsupported or unknown Saxo AssetType {value!r}; known values: {valid}"
        )


class DataEntitlement(str, Enum):
    """Market data entitlement state in Saxo SIM."""

    REALTIME = "REALTIME"
    DELAYED = "DELAYED"
    FIXTURE_FALLBACK = "FIXTURE_FALLBACK"
    UNAVAILABLE = "UNAVAILABLE"


class OrderSide(str, Enum):
    BUY = "Buy"
    SELL = "Sell"


class OrderType(str, Enum):
    MARKET = "Market"
    LIMIT = "Limit"
    STOP = "Stop"
    STOP_LIMIT = "StopLimit"


class OrderDuration(str, Enum):
    DAY_ORDER = "DayOrder"
    GOOD_TILL_CANCEL = "GoodTillCancel"
    IMMEDIATE_OR_CANCEL = "ImmediateOrCancel"


class OrderStatus(str, Enum):
    PENDING_VALIDATION = "PENDING_VALIDATION"
    REJECTED = "REJECTED"
    PRECHECKED = "PRECHECKED"
    SUBMITTED = "SUBMITTED"
    WORKING = "WORKING"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"
    AMBIGUOUS_PENDING_RECON = "AMBIGUOUS_PENDING_RECON"


@dataclass(frozen=True)
class InstrumentKey:
    """Canonical Saxo composite instrument identifier: (UIC, AssetType).

    In Saxo OpenAPI, UIC alone is not unique across asset classes.
    """

    uic: int
    asset_type: AssetType

    def __post_init__(self) -> None:
        if isinstance(self.uic, bool) or not isinstance(self.uic, int) or self.uic <= 0:
            raise InvalidInstrumentKeyError(
                f"Saxo UIC must be a positive integer, got {self.uic!r}"
            )
        if not isinstance(self.asset_type, AssetType):
            parsed = AssetType.parse(str(self.asset_type))
            object.__setattr__(self, "asset_type", parsed)

    @property
    def canonical_id(self) -> str:
        return f"{self.uic}:{self.asset_type.value}"

    @classmethod
    def from_raw(cls, uic: Any, asset_type: Any) -> "InstrumentKey":
        if isinstance(uic, bool) or not isinstance(uic, int):
            raise InvalidInstrumentKeyError(f"Saxo UIC must be a positive integer, got {uic!r}")
        parsed_type = asset_type if isinstance(asset_type, AssetType) else AssetType.parse(str(asset_type))
        return cls(uic=uic, asset_type=parsed_type)


@dataclass(frozen=True)
class ClientInfo:
    client_key: str
    client_id: str
    name: str
    default_account_key: str
    default_currency: str
    jurisdiction: str
    legal_asset_types: Tuple[AssetType, ...]


@dataclass(frozen=True)
class AccountInfo:
    account_key: str
    account_id: str
    client_key: str
    display_name: str
    account_type: str
    currency: str
    active: bool
    allowed_asset_types: Tuple[AssetType, ...]
    cash_balances: Dict[str, Decimal] = field(default_factory=dict)
    margin_available_gbp: Decimal = ZERO


@dataclass(frozen=True)
class InstrumentDetails:
    key: InstrumentKey
    symbol: str
    description: str
    exchange_id: str
    currency: str
    tick_size: Decimal
    lot_size: Decimal
    min_trade_size: Decimal
    amount_decimals: int
    price_decimals: int
    tradable: bool
    sim_market_data_entitlement: DataEntitlement
    supported_order_types: Tuple[OrderType, ...]
    supported_durations: Tuple[OrderDuration, ...]
    base_currency: Optional[str] = None
    quote_currency: Optional[str] = None


@dataclass(frozen=True)
class PriceLevel:
    price: Decimal
    size: Decimal

    def to_dict(self) -> Dict[str, str]:
        return {"price": str(self.price), "size": str(self.size)}


@dataclass(frozen=True)
class QuoteSnapshot:
    key: InstrumentKey
    currency: str
    source: str
    entitlement: DataEntitlement
    is_synthetic: bool
    fixture_label: Optional[str]
    sequence: int
    timestamp_utc: datetime
    bids: Tuple[PriceLevel, ...]
    asks: Tuple[PriceLevel, ...]

    @property
    def best_bid(self) -> Optional[Decimal]:
        return self.bids[0].price if self.bids else None

    @property
    def best_ask(self) -> Optional[Decimal]:
        return self.asks[0].price if self.asks else None

    @property
    def mid_price(self) -> Optional[Decimal]:
        if self.best_bid is None or self.best_ask is None:
            return None
        return (self.best_bid + self.best_ask) / Decimal("2")


@dataclass(frozen=True)
class StreamDelta:
    reference_id: str
    key: InstrumentKey
    sequence: int
    timestamp_utc: datetime
    bid_updates: Tuple[PriceLevel, ...]
    ask_updates: Tuple[PriceLevel, ...]


@dataclass
class OrderBook:
    """Mutable reconstructed L2/top-of-book state for a single (UIC, AssetType)."""

    key: InstrumentKey
    currency: str
    source: str
    entitlement: DataEntitlement
    is_synthetic: bool
    fixture_label: Optional[str]
    last_sequence: int
    last_updated_utc: datetime
    bids: Dict[Decimal, Decimal] = field(default_factory=dict)
    asks: Dict[Decimal, Decimal] = field(default_factory=dict)
    reset_count: int = 0
    delta_count: int = 0

    @classmethod
    def from_snapshot(cls, snapshot: QuoteSnapshot, *, reset_count: int = 0) -> "OrderBook":
        return cls(
            key=snapshot.key,
            currency=snapshot.currency,
            source=snapshot.source,
            entitlement=snapshot.entitlement,
            is_synthetic=snapshot.is_synthetic,
            fixture_label=snapshot.fixture_label,
            last_sequence=snapshot.sequence,
            last_updated_utc=ensure_utc(snapshot.timestamp_utc),
            bids={lvl.price: lvl.size for lvl in snapshot.bids if lvl.size > ZERO},
            asks={lvl.price: lvl.size for lvl in snapshot.asks if lvl.size > ZERO},
            reset_count=reset_count,
            delta_count=0,
        )

    def apply_delta(self, delta: StreamDelta) -> bool:
        """Apply an ordered delta update.

        Returns False if sequence is stale (<= last_sequence).
        Raises ValueError if there is a sequence gap (> last_sequence + 1).
        """
        if delta.key != self.key:
            raise ValueError(f"Delta key {delta.key} does not match book key {self.key}")
        if delta.sequence <= self.last_sequence:
            return False
        if delta.sequence > self.last_sequence + 1:
            raise ValueError(
                f"Sequence gap for {self.key.canonical_id}: expected {self.last_sequence + 1}, "
                f"got {delta.sequence}"
            )
        for lvl in delta.bid_updates:
            if lvl.size <= ZERO:
                self.bids.pop(lvl.price, None)
            else:
                self.bids[lvl.price] = lvl.size
        for lvl in delta.ask_updates:
            if lvl.size <= ZERO:
                self.asks.pop(lvl.price, None)
            else:
                self.asks[lvl.price] = lvl.size
        self.last_sequence = delta.sequence
        self.last_updated_utc = ensure_utc(delta.timestamp_utc)
        self.delta_count += 1
        return True

    def sorted_bids(self) -> List[PriceLevel]:
        return [PriceLevel(p, self.bids[p]) for p in sorted(self.bids.keys(), reverse=True)]

    def sorted_asks(self) -> List[PriceLevel]:
        return [PriceLevel(p, self.asks[p]) for p in sorted(self.asks.keys())]

    @property
    def best_bid(self) -> Optional[Decimal]:
        return max(self.bids.keys()) if self.bids else None

    @property
    def best_ask(self) -> Optional[Decimal]:
        return min(self.asks.keys()) if self.asks else None

    @property
    def mid_price(self) -> Optional[Decimal]:
        if self.best_bid is None or self.best_ask is None:
            return None
        return (self.best_bid + self.best_ask) / Decimal("2")

    @property
    def spread(self) -> Optional[Decimal]:
        if self.best_bid is None or self.best_ask is None:
            return None
        return self.best_ask - self.best_bid

    def to_snapshot(self) -> QuoteSnapshot:
        return QuoteSnapshot(
            key=self.key,
            currency=self.currency,
            source=self.source,
            entitlement=self.entitlement,
            is_synthetic=self.is_synthetic,
            fixture_label=self.fixture_label,
            sequence=self.last_sequence,
            timestamp_utc=self.last_updated_utc,
            bids=tuple(self.sorted_bids()),
            asks=tuple(self.sorted_asks()),
        )

    def to_summary_dict(self) -> Dict[str, Any]:
        return {
            "instrument": self.key.canonical_id,
            "currency": self.currency,
            "source": self.source,
            "entitlement": self.entitlement.value,
            "is_synthetic": self.is_synthetic,
            "fixture_label": self.fixture_label,
            "last_sequence": self.last_sequence,
            "last_updated_utc": format_utc_timestamp(self.last_updated_utc),
            "best_bid": str(self.best_bid) if self.best_bid is not None else None,
            "best_ask": str(self.best_ask) if self.best_ask is not None else None,
            "spread": str(self.spread) if self.spread is not None else None,
            "bid_levels": [lvl.to_dict() for lvl in self.sorted_bids()],
            "ask_levels": [lvl.to_dict() for lvl in self.sorted_asks()],
            "reset_count": self.reset_count,
            "delta_count": self.delta_count,
        }


@dataclass(frozen=True)
class StreamTraceEvent:
    timestamp_utc: datetime
    correlation_id: str
    event_type: str
    reference_id: str
    instrument: Optional[str]
    sequence: Optional[int]
    detail: str
    context_id: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "timestamp_utc": format_utc_timestamp(self.timestamp_utc),
            "correlation_id": self.correlation_id,
            "event_type": self.event_type,
            "reference_id": self.reference_id,
            "instrument": self.instrument,
            "sequence": self.sequence,
            "context_id": self.context_id,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class OrderIntent:
    """User/strategy execution intent before broker-specific mapping."""

    account_key: str
    instrument_key: InstrumentKey
    side: OrderSide
    quantity: Decimal
    order_type: OrderType
    duration: OrderDuration = OrderDuration.DAY_ORDER
    limit_price: Optional[Decimal] = None
    stop_price: Optional[Decimal] = None
    external_reference: str = ""
    correlation_id: str = ""
    allow_synthetic_quote_execution: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "quantity", to_decimal(self.quantity, field_name="quantity"))
        if self.limit_price is not None:
            object.__setattr__(
                self, "limit_price", to_decimal(self.limit_price, field_name="limit_price")
            )
        if self.stop_price is not None:
            object.__setattr__(
                self, "stop_price", to_decimal(self.stop_price, field_name="stop_price")
            )


@dataclass(frozen=True)
class OrderPrecheckResult:
    passed: bool
    correlation_id: str
    estimated_notional_ccy: Decimal
    estimated_notional_gbp: Decimal
    estimated_cost_gbp: Decimal
    currency: str
    reasons: Tuple[str, ...] = ()
    mapped_payload: Optional[Dict[str, Any]] = None


@dataclass(frozen=True)
class FillRecord:
    fill_id: str
    broker_order_id: str
    external_reference: str
    account_key: str
    instrument_key: InstrumentKey
    side: OrderSide
    quantity: Decimal
    price: Decimal
    currency: str
    commission_gbp: Decimal
    executed_at_utc: datetime


@dataclass
class OrderRecord:
    external_reference: str
    correlation_id: str
    account_key: str
    instrument_key: InstrumentKey
    side: OrderSide
    quantity: Decimal
    order_type: OrderType
    duration: OrderDuration
    limit_price: Optional[Decimal]
    stop_price: Optional[Decimal]
    status: OrderStatus
    created_at_utc: datetime
    updated_at_utc: datetime
    broker_order_id: Optional[str] = None
    filled_quantity: Decimal = ZERO
    average_fill_price: Optional[Decimal] = None
    rejection_reason: Optional[str] = None
    requires_reconciliation: bool = False
    mapped_payload: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "external_reference": self.external_reference,
            "correlation_id": self.correlation_id,
            "broker_order_id": self.broker_order_id,
            "account_key": self.account_key,
            "instrument": self.instrument_key.canonical_id,
            "side": self.side.value,
            "quantity": str(self.quantity),
            "filled_quantity": str(self.filled_quantity),
            "order_type": self.order_type.value,
            "duration": self.duration.value,
            "limit_price": str(self.limit_price) if self.limit_price is not None else None,
            "stop_price": str(self.stop_price) if self.stop_price is not None else None,
            "average_fill_price": (
                str(self.average_fill_price) if self.average_fill_price is not None else None
            ),
            "status": self.status.value,
            "requires_reconciliation": self.requires_reconciliation,
            "rejection_reason": self.rejection_reason,
            "created_at_utc": format_utc_timestamp(self.created_at_utc),
            "updated_at_utc": format_utc_timestamp(self.updated_at_utc),
        }


@dataclass
class PositionRecord:
    account_key: str
    instrument_key: InstrumentKey
    symbol: str
    currency: str
    net_quantity: Decimal
    average_price: Decimal
    market_price: Decimal
    realized_pnl_ccy: Decimal = ZERO

    @property
    def market_value_ccy(self) -> Decimal:
        return round_money(self.net_quantity * self.market_price)

    @property
    def unrealized_pnl_ccy(self) -> Decimal:
        return round_money((self.market_price - self.average_price) * self.net_quantity)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "account_key": self.account_key,
            "instrument": self.instrument_key.canonical_id,
            "symbol": self.symbol,
            "currency": self.currency,
            "net_quantity": str(self.net_quantity),
            "average_price": str(self.average_price),
            "market_price": str(self.market_price),
            "market_value_ccy": str(self.market_value_ccy),
            "unrealized_pnl_ccy": str(self.unrealized_pnl_ccy),
            "realized_pnl_ccy": str(round_money(self.realized_pnl_ccy)),
        }


@dataclass(frozen=True)
class BalanceSnapshot:
    account_key: str
    currency: str
    cash_balances: Dict[str, Decimal]
    total_cash_base_ccy: Decimal
    positions_market_value_base_ccy: Decimal
    unrealized_pnl_base_ccy: Decimal
    total_equity_base_ccy: Decimal
    margin_available_base_ccy: Decimal
    as_of_utc: datetime
    fx_unrealized_pnl_base_ccy: Decimal = ZERO

    def to_dict(self) -> Dict[str, Any]:
        return {
            "account_key": self.account_key,
            "base_currency": self.currency,
            "cash_balances": {k: str(round_money(v)) for k, v in sorted(self.cash_balances.items())},
            "total_cash_base_ccy": str(round_money(self.total_cash_base_ccy)),
            "positions_market_value_base_ccy": str(round_money(self.positions_market_value_base_ccy)),
            "unrealized_pnl_base_ccy": str(round_money(self.unrealized_pnl_base_ccy)),
            "fx_unrealized_pnl_base_ccy": str(round_money(self.fx_unrealized_pnl_base_ccy)),
            "total_equity_base_ccy": str(round_money(self.total_equity_base_ccy)),
            "margin_available_base_ccy": str(round_money(self.margin_available_base_ccy)),
            "as_of_utc": format_utc_timestamp(self.as_of_utc),
        }


@dataclass(frozen=True)
class ReconciliationIssue:
    severity: str
    category: str
    account_key: str
    reference: str
    detail: str
    resolved: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "severity": self.severity,
            "category": self.category,
            "account_key": self.account_key,
            "reference": self.reference,
            "detail": self.detail,
            "resolved": self.resolved,
        }


@dataclass(frozen=True)
class ReconciliationReport:
    correlation_id: str
    account_key: str
    as_of_utc: datetime
    is_clean: bool
    orders_checked: int
    positions_checked: int
    ambiguous_orders_resolved: int
    issues: Tuple[ReconciliationIssue, ...]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "correlation_id": self.correlation_id,
            "account_key": self.account_key,
            "as_of_utc": format_utc_timestamp(self.as_of_utc),
            "is_clean": self.is_clean,
            "orders_checked": self.orders_checked,
            "positions_checked": self.positions_checked,
            "ambiguous_orders_resolved": self.ambiguous_orders_resolved,
            "issues": [issue.to_dict() for issue in self.issues],
        }


@dataclass(frozen=True)
class AuditEvent:
    timestamp_utc: datetime
    correlation_id: str
    config_version: str
    event_type: str
    outcome: str
    payload: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "timestamp_utc": format_utc_timestamp(self.timestamp_utc),
            "correlation_id": self.correlation_id,
            "config_version": self.config_version,
            "event_type": self.event_type,
            "outcome": self.outcome,
            "payload": self.payload,
        }
