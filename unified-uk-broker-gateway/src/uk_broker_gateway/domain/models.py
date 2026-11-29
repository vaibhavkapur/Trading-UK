"""Canonical instrument, order, fill, account, portfolio, outbox, and audit domain models.

Explicitly separates CASH_EQUITY vs CFD vs FX product semantics so product and execution
differences across IBKR, Trading 212, IG, Saxo, and OANDA are never hidden.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Dict, FrozenSet, List, Optional

from ..clock import format_utc
from .exceptions import InvalidStateTransitionError
from .money import CurrencyCode, Money, Price, Quantity, to_decimal


class BrokerId(str, Enum):
    IBKR = "ibkr"
    TRADING212 = "trading212"
    IG = "ig"
    SAXO = "saxo"
    OANDA = "oanda"


class ProductClass(str, Enum):
    """Top-level regulatory and economic product class — never conflated across brokers."""

    CASH_EQUITY = "CASH_EQUITY"  # Unlevered ownership (LSE shares/ETFs, UK SDRT applicable)
    CFD = "CFD"                  # Leveraged OTC derivative (margin, overnight funding, no SDRT)
    FX = "FX"                    # Margin spot FX (currency pairs, financing/rollover)


class AssetClass(str, Enum):
    EQUITY = "EQUITY"
    ETF = "ETF"
    CFD_EQUITY = "CFD_EQUITY"
    CFD_INDEX = "CFD_INDEX"
    FX_SPOT = "FX_SPOT"


class AccountType(str, Enum):
    CASH = "CASH"
    ISA = "ISA"
    MARGIN = "MARGIN"
    CFD = "CFD"
    FX_MARGIN = "FX_MARGIN"


class OrderSide(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(str, Enum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"
    STOP = "STOP"
    STOP_LIMIT = "STOP_LIMIT"
    TRAILING_STOP = "TRAILING_STOP"
    MARKET_IF_TOUCHED = "MARKET_IF_TOUCHED"


class TimeInForce(str, Enum):
    DAY = "DAY"
    GTC = "GTC"
    IOC = "IOC"
    FOK = "FOK"


class DataFreshness(str, Enum):
    REALTIME = "REALTIME"
    DELAYED_15M = "DELAYED_15M"
    END_OF_DAY = "END_OF_DAY"
    UNENTITLED = "UNENTITLED"


class OrderState(str, Enum):
    """Canonical order lifecycle state machine."""

    PENDING_VALIDATION = "PENDING_VALIDATION"
    REJECTED = "REJECTED"
    OUTBOX_PENDING = "OUTBOX_PENDING"
    SUBMITTED = "SUBMITTED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCEL_REQUESTED = "CANCEL_REQUESTED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"
    UNKNOWN = "UNKNOWN"  # Ambiguous broker submission; requires reconciliation before any action.


ALLOWED_ORDER_TRANSITIONS: Dict[OrderState, FrozenSet[OrderState]] = {
    OrderState.PENDING_VALIDATION: frozenset(
        {OrderState.REJECTED, OrderState.OUTBOX_PENDING}
    ),
    OrderState.OUTBOX_PENDING: frozenset(
        {
            OrderState.SUBMITTED,
            OrderState.PARTIALLY_FILLED,
            OrderState.FILLED,
            OrderState.REJECTED,
            OrderState.UNKNOWN,
        }
    ),
    OrderState.SUBMITTED: frozenset(
        {
            OrderState.PARTIALLY_FILLED,
            OrderState.FILLED,
            OrderState.CANCEL_REQUESTED,
            OrderState.CANCELLED,
            OrderState.EXPIRED,
            OrderState.REJECTED,
            OrderState.UNKNOWN,
        }
    ),
    OrderState.PARTIALLY_FILLED: frozenset(
        {
            OrderState.PARTIALLY_FILLED,
            OrderState.FILLED,
            OrderState.CANCEL_REQUESTED,
            OrderState.CANCELLED,
            OrderState.EXPIRED,
            OrderState.UNKNOWN,
        }
    ),
    OrderState.CANCEL_REQUESTED: frozenset(
        {
            OrderState.CANCELLED,
            OrderState.FILLED,
            OrderState.PARTIALLY_FILLED,
            OrderState.SUBMITTED,
            OrderState.UNKNOWN,
        }
    ),
    OrderState.UNKNOWN: frozenset(
        {
            OrderState.SUBMITTED,
            OrderState.PARTIALLY_FILLED,
            OrderState.FILLED,
            OrderState.CANCELLED,
            OrderState.REJECTED,
            OrderState.EXPIRED,
        }
    ),
    OrderState.FILLED: frozenset(),
    OrderState.CANCELLED: frozenset(),
    OrderState.REJECTED: frozenset(),
    OrderState.EXPIRED: frozenset(),
}

TERMINAL_ORDER_STATES: FrozenSet[OrderState] = frozenset(
    {OrderState.FILLED, OrderState.CANCELLED, OrderState.REJECTED, OrderState.EXPIRED}
)


def assert_valid_transition(current: OrderState, target: OrderState) -> None:
    if target not in ALLOWED_ORDER_TRANSITIONS[current]:
        raise InvalidStateTransitionError(
            f"Illegal order state transition: {current.value} -> {target.value}",
            details={"from_state": current.value, "to_state": target.value},
        )


@dataclass(frozen=True)
class BrokerInstrumentRef:
    """Broker-native identifier mapping for a canonical instrument."""

    broker: BrokerId
    native_id: str
    native_symbol: str
    exchange: str
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "broker": self.broker.value,
            "native_id": self.native_id,
            "native_symbol": self.native_symbol,
            "exchange": self.exchange,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class Instrument:
    """Canonical tradeable instrument with explicit product class and broker-native identifiers."""

    canonical_symbol: str
    name: str
    product_class: ProductClass
    asset_class: AssetClass
    quote_currency: CurrencyCode
    settlement_currency: CurrencyCode
    tick_size: Decimal
    lot_size: Decimal
    contract_multiplier: Decimal = Decimal("1")
    isin: Optional[str] = None
    mic: str = "XLON"
    margin_rate: Optional[Decimal] = None
    uk_stamp_duty_applicable: bool = False
    broker_refs: Dict[BrokerId, BrokerInstrumentRef] = field(default_factory=dict)

    @property
    def is_leveraged(self) -> bool:
        return self.product_class in (ProductClass.CFD, ProductClass.FX)

    def ref_for(self, broker: BrokerId) -> Optional[BrokerInstrumentRef]:
        return self.broker_refs.get(broker)

    def notional_in_settlement(self, quantity: Decimal, quote_price: Decimal) -> Money:
        """Compute exact notional in settlement currency (converting GBX -> GBP if quoted in pence)."""
        price = Price(value=quote_price, currency=self.quote_currency).to_settlement_price()
        raw = quantity * price.value * self.contract_multiplier
        return Money(amount=raw, currency=self.settlement_currency)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "canonical_symbol": self.canonical_symbol,
            "name": self.name,
            "product_class": self.product_class.value,
            "asset_class": self.asset_class.value,
            "is_leveraged": self.is_leveraged,
            "isin": self.isin,
            "mic": self.mic,
            "quote_currency": self.quote_currency.value,
            "settlement_currency": self.settlement_currency.value,
            "tick_size": format(self.tick_size, "f"),
            "lot_size": format(self.lot_size, "f"),
            "contract_multiplier": format(self.contract_multiplier, "f"),
            "margin_rate": format(self.margin_rate, "f") if self.margin_rate is not None else None,
            "uk_stamp_duty_applicable": self.uk_stamp_duty_applicable,
            "broker_refs": {b.value: ref.to_dict() for b, ref in self.broker_refs.items()},
        }


@dataclass(frozen=True)
class Quote:
    """Broker-sourced top-of-book quote with explicit freshness and entitlement metadata."""

    broker: BrokerId
    canonical_symbol: str
    bid: Decimal
    ask: Decimal
    currency: CurrencyCode
    timestamp_utc: datetime
    entitled: bool = True
    freshness: DataFreshness = DataFreshness.REALTIME

    @property
    def mid(self) -> Decimal:
        return (self.bid + self.ask) / Decimal("2")

    def age_seconds(self, now_utc: datetime) -> Decimal:
        delta = (now_utc - self.timestamp_utc).total_seconds()
        return Decimal(str(round(delta, 6)))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "broker": self.broker.value,
            "canonical_symbol": self.canonical_symbol,
            "bid": format(self.bid, "f"),
            "ask": format(self.ask, "f"),
            "mid": format(self.mid, "f"),
            "currency": self.currency.value,
            "timestamp_utc": format_utc(self.timestamp_utc),
            "entitled": self.entitled,
            "freshness": self.freshness.value,
        }


@dataclass(frozen=True)
class CredentialStatus:
    """Tracks credential validity without ever storing or exposing secret material."""

    broker: BrokerId
    account_id: str
    authenticated: bool
    expires_at_utc: datetime
    mode: str  # "fixture" or "demo"

    def is_valid(self, now_utc: datetime) -> bool:
        return self.authenticated and now_utc < self.expires_at_utc

    def to_dict(self, now_utc: Optional[datetime] = None) -> Dict[str, Any]:
        data: Dict[str, Any] = {
            "broker": self.broker.value,
            "account_id": self.account_id,
            "authenticated": self.authenticated,
            "expires_at_utc": format_utc(self.expires_at_utc),
            "mode": self.mode,
        }
        if now_utc is not None:
            data["valid"] = self.is_valid(now_utc)
        return data


@dataclass(frozen=True)
class OrderIntent:
    """Client order request. Target broker MUST be explicit — no implicit routing or failover."""

    client_id: str
    idempotency_key: str
    target_broker: Optional[BrokerId]
    canonical_symbol: str
    side: OrderSide
    quantity: Decimal
    order_type: OrderType
    time_in_force: TimeInForce = TimeInForce.DAY
    limit_price: Optional[Decimal] = None
    stop_price: Optional[Decimal] = None
    expected_product_class: Optional[ProductClass] = None
    account_type: Optional[AccountType] = None
    short_sale: bool = False
    guaranteed_stop: bool = False
    correlation_id: Optional[str] = None

    def __post_init__(self) -> None:
        qty = Quantity.positive(self.quantity, field_name="quantity").value
        object.__setattr__(self, "quantity", qty)
        if self.limit_price is not None:
            lp = to_decimal(self.limit_price, field_name="limit_price")
            if lp <= Decimal("0"):
                raise ValueError("limit_price must be positive")
            object.__setattr__(self, "limit_price", lp)
        if self.stop_price is not None:
            sp = to_decimal(self.stop_price, field_name="stop_price")
            if sp <= Decimal("0"):
                raise ValueError("stop_price must be positive")
            object.__setattr__(self, "stop_price", sp)

    def canonical_payload(self) -> Dict[str, Any]:
        """Deterministic representation used for idempotency payload fingerprinting."""
        return {
            "client_id": self.client_id,
            "idempotency_key": self.idempotency_key,
            "target_broker": self.target_broker.value if self.target_broker else None,
            "canonical_symbol": self.canonical_symbol,
            "side": self.side.value,
            "quantity": format(self.quantity, "f"),
            "order_type": self.order_type.value,
            "time_in_force": self.time_in_force.value,
            "limit_price": format(self.limit_price, "f") if self.limit_price is not None else None,
            "stop_price": format(self.stop_price, "f") if self.stop_price is not None else None,
            "expected_product_class": (
                self.expected_product_class.value if self.expected_product_class else None
            ),
            "account_type": self.account_type.value if self.account_type else None,
            "short_sale": self.short_sale,
            "guaranteed_stop": self.guaranteed_stop,
        }


@dataclass(frozen=True)
class Fill:
    """Deduplicated execution fill preserving broker-native execution identifier and fee breakdown."""

    fill_id: str
    order_id: str
    broker: BrokerId
    broker_exec_id: str
    canonical_symbol: str
    product_class: ProductClass
    side: OrderSide
    quantity: Decimal
    price: Decimal
    price_currency: CurrencyCode
    settlement_currency: CurrencyCode
    gross_notional_settlement: Decimal
    commission: Decimal
    stamp_duty: Decimal
    fx_fee: Decimal
    financing_fee: Decimal
    executed_at_utc: datetime

    @property
    def total_fees(self) -> Decimal:
        return self.commission + self.stamp_duty + self.fx_fee + self.financing_fee

    def to_dict(self) -> Dict[str, Any]:
        return {
            "fill_id": self.fill_id,
            "order_id": self.order_id,
            "broker": self.broker.value,
            "broker_exec_id": self.broker_exec_id,
            "canonical_symbol": self.canonical_symbol,
            "product_class": self.product_class.value,
            "side": self.side.value,
            "quantity": format(self.quantity, "f"),
            "price": format(self.price, "f"),
            "price_currency": self.price_currency.value,
            "settlement_currency": self.settlement_currency.value,
            "gross_notional_settlement": format(self.gross_notional_settlement, "f"),
            "commission": format(self.commission, "f"),
            "stamp_duty": format(self.stamp_duty, "f"),
            "fx_fee": format(self.fx_fee, "f"),
            "financing_fee": format(self.financing_fee, "f"),
            "total_fees": format(self.total_fees, "f"),
            "executed_at_utc": format_utc(self.executed_at_utc),
        }


@dataclass
class CanonicalOrder:
    """Canonical order record with broker-native IDs, full state transition history, and fills."""

    order_id: str
    client_id: str
    idempotency_key: str
    correlation_id: str
    config_version: str
    broker: BrokerId
    account_id: str
    account_type: AccountType
    canonical_symbol: str
    broker_native_instrument_id: str
    product_class: ProductClass
    asset_class: AssetClass
    side: OrderSide
    quantity: Decimal
    order_type: OrderType
    time_in_force: TimeInForce
    quote_currency: CurrencyCode
    settlement_currency: CurrencyCode
    state: OrderState
    created_at_utc: datetime
    updated_at_utc: datetime
    limit_price: Optional[Decimal] = None
    stop_price: Optional[Decimal] = None
    short_sale: bool = False
    guaranteed_stop: bool = False
    broker_order_id: Optional[str] = None
    filled_quantity: Decimal = Decimal("0")
    average_fill_price: Optional[Decimal] = None
    rejection_reason: Optional[str] = None
    state_history: List[Dict[str, str]] = field(default_factory=list)

    @property
    def remaining_quantity(self) -> Decimal:
        rem = self.quantity - self.filled_quantity
        return rem if rem > Decimal("0") else Decimal("0")

    def transition(self, new_state: OrderState, now_utc: datetime, reason: str = "") -> None:
        if new_state == self.state and new_state == OrderState.PARTIALLY_FILLED:
            # Additional partial fills keep PARTIALLY_FILLED
            pass
        else:
            assert_valid_transition(self.state, new_state)
        prev = self.state
        self.state = new_state
        self.updated_at_utc = now_utc
        self.state_history.append(
            {
                "from": prev.value,
                "to": new_state.value,
                "at_utc": format_utc(now_utc),
                "reason": reason,
            }
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "order_id": self.order_id,
            "client_id": self.client_id,
            "idempotency_key": self.idempotency_key,
            "correlation_id": self.correlation_id,
            "config_version": self.config_version,
            "broker": self.broker.value,
            "account_id": self.account_id,
            "account_type": self.account_type.value,
            "canonical_symbol": self.canonical_symbol,
            "broker_native_instrument_id": self.broker_native_instrument_id,
            "product_class": self.product_class.value,
            "asset_class": self.asset_class.value,
            "side": self.side.value,
            "quantity": format(self.quantity, "f"),
            "filled_quantity": format(self.filled_quantity, "f"),
            "remaining_quantity": format(self.remaining_quantity, "f"),
            "order_type": self.order_type.value,
            "time_in_force": self.time_in_force.value,
            "limit_price": format(self.limit_price, "f") if self.limit_price is not None else None,
            "stop_price": format(self.stop_price, "f") if self.stop_price is not None else None,
            "quote_currency": self.quote_currency.value,
            "settlement_currency": self.settlement_currency.value,
            "short_sale": self.short_sale,
            "guaranteed_stop": self.guaranteed_stop,
            "broker_order_id": self.broker_order_id,
            "average_fill_price": (
                format(self.average_fill_price, "f") if self.average_fill_price is not None else None
            ),
            "state": self.state.value,
            "rejection_reason": self.rejection_reason,
            "created_at_utc": format_utc(self.created_at_utc),
            "updated_at_utc": format_utc(self.updated_at_utc),
            "state_history": list(self.state_history),
        }


@dataclass(frozen=True)
class Position:
    """Broker position keeping product_class explicit (CASH_EQUITY vs CFD vs FX)."""

    broker: BrokerId
    account_id: str
    canonical_symbol: str
    broker_native_instrument_id: str
    product_class: ProductClass
    asset_class: AssetClass
    quantity: Decimal  # positive=long, negative=short
    average_entry_price: Decimal
    price_currency: CurrencyCode
    settlement_currency: CurrencyCode
    mark_price: Decimal
    market_value_settlement: Decimal
    unrealized_pnl_settlement: Decimal
    margin_required_settlement: Decimal = Decimal("0")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "broker": self.broker.value,
            "account_id": self.account_id,
            "canonical_symbol": self.canonical_symbol,
            "broker_native_instrument_id": self.broker_native_instrument_id,
            "product_class": self.product_class.value,
            "asset_class": self.asset_class.value,
            "quantity": format(self.quantity, "f"),
            "average_entry_price": format(self.average_entry_price, "f"),
            "price_currency": self.price_currency.value,
            "settlement_currency": self.settlement_currency.value,
            "mark_price": format(self.mark_price, "f"),
            "market_value_settlement": format(self.market_value_settlement, "f"),
            "unrealized_pnl_settlement": format(self.unrealized_pnl_settlement, "f"),
            "margin_required_settlement": format(self.margin_required_settlement, "f"),
        }


@dataclass(frozen=True)
class AccountSnapshot:
    """Point-in-time broker account snapshot."""

    broker: BrokerId
    account_id: str
    account_type: AccountType
    base_currency: CurrencyCode
    cash_balances: Dict[CurrencyCode, Decimal]
    margin_used_gbp: Decimal
    margin_available_gbp: Decimal
    as_of_utc: datetime

    def to_dict(self) -> Dict[str, Any]:
        return {
            "broker": self.broker.value,
            "account_id": self.account_id,
            "account_type": self.account_type.value,
            "base_currency": self.base_currency.value,
            "cash_balances": {c.value: format(v, "f") for c, v in sorted(self.cash_balances.items(), key=lambda kv: kv[0].value)},
            "margin_used_gbp": format(self.margin_used_gbp, "f"),
            "margin_available_gbp": format(self.margin_available_gbp, "f"),
            "as_of_utc": format_utc(self.as_of_utc),
        }


class OutboxStatus(str, Enum):
    PENDING = "PENDING"
    DISPATCHED = "DISPATCHED"
    CONFIRMED = "CONFIRMED"
    UNKNOWN = "UNKNOWN"
    REJECTED = "REJECTED"


@dataclass
class OutboxEntry:
    outbox_id: str
    order_id: str
    broker: BrokerId
    idempotency_key: str
    correlation_id: str
    status: OutboxStatus
    attempts: int
    created_at_utc: datetime
    updated_at_utc: datetime
    last_error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "outbox_id": self.outbox_id,
            "order_id": self.order_id,
            "broker": self.broker.value,
            "idempotency_key": self.idempotency_key,
            "correlation_id": self.correlation_id,
            "status": self.status.value,
            "attempts": self.attempts,
            "created_at_utc": format_utc(self.created_at_utc),
            "updated_at_utc": format_utc(self.updated_at_utc),
            "last_error": self.last_error,
        }


@dataclass(frozen=True)
class AuditRecord:
    audit_id: str
    timestamp_utc: datetime
    correlation_id: str
    config_version: str
    event_type: str
    broker: Optional[BrokerId]
    order_id: Optional[str]
    idempotency_key: Optional[str]
    outcome: str
    details: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "audit_id": self.audit_id,
            "timestamp_utc": format_utc(self.timestamp_utc),
            "correlation_id": self.correlation_id,
            "config_version": self.config_version,
            "event_type": self.event_type,
            "broker": self.broker.value if self.broker else None,
            "order_id": self.order_id,
            "idempotency_key": self.idempotency_key,
            "outcome": self.outcome,
            "details": self.details,
        }


@dataclass(frozen=True)
class ReconciliationDiscrepancy:
    broker: BrokerId
    category: str  # "ORDER_STATE", "POSITION_QTY", "CASH_BALANCE", "UNTRACKED_BROKER_ORDER"
    subject: str
    local_value: str
    broker_value: str
    resolved: bool
    resolution_note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "broker": self.broker.value,
            "category": self.category,
            "subject": self.subject,
            "local_value": self.local_value,
            "broker_value": self.broker_value,
            "resolved": self.resolved,
            "resolution_note": self.resolution_note,
        }


@dataclass(frozen=True)
class ReconciliationReport:
    run_id: str
    timestamp_utc: datetime
    brokers_checked: List[BrokerId]
    unknown_orders_resolved: int
    unknown_orders_remaining: int
    fills_ingested: int
    duplicate_fills_suppressed: int
    discrepancies: List[ReconciliationDiscrepancy]

    @property
    def status(self) -> str:
        unresolved = [d for d in self.discrepancies if not d.resolved]
        if self.unknown_orders_remaining > 0 or unresolved:
            return "DISCREPANCY"
        return "MATCHED"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "timestamp_utc": format_utc(self.timestamp_utc),
            "status": self.status,
            "brokers_checked": [b.value for b in self.brokers_checked],
            "unknown_orders_resolved": self.unknown_orders_resolved,
            "unknown_orders_remaining": self.unknown_orders_remaining,
            "fills_ingested": self.fills_ingested,
            "duplicate_fills_suppressed": self.duplicate_fills_suppressed,
            "discrepancies": [d.to_dict() for d in self.discrepancies],
        }
