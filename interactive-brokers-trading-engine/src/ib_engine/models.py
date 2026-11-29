"""Core domain models with exact Decimal arithmetic and explicit currency/time semantics."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

from ib_engine.clock import format_utc


MONEY_QUANT = Decimal("0.01")
PRICE_QUANT = Decimal("0.000001")


def quantize_money(value: Decimal) -> Decimal:
    """Round monetary cash amounts to 2 decimal places using ROUND_HALF_UP."""
    return value.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


class SessionState(str, Enum):
    DISCONNECTED = "DISCONNECTED"
    CONNECTING = "CONNECTING"
    HANDSHAKING = "HANDSHAKING"
    RECONCILING = "RECONCILING"
    READY = "READY"
    RECONNECTING = "RECONNECTING"
    DEGRADED = "DEGRADED"
    SHUTDOWN = "SHUTDOWN"


class OrderSide(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(str, Enum):
    LMT = "LMT"
    MKT = "MKT"


class TimeInForce(str, Enum):
    DAY = "DAY"
    GTC = "GTC"
    IOC = "IOC"


class OrderStatus(str, Enum):
    CREATED = "CREATED"
    RISK_REJECTED = "RISK_REJECTED"
    PENDING_SUBMIT = "PENDING_SUBMIT"
    SUBMIT_UNCERTAIN = "SUBMIT_UNCERTAIN"
    SUBMITTED = "SUBMITTED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    PENDING_CANCEL = "PENDING_CANCEL"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"
    FAILED_SUBMISSION = "FAILED_SUBMISSION"


TERMINAL_ORDER_STATUSES = frozenset(
    {
        OrderStatus.RISK_REJECTED,
        OrderStatus.FILLED,
        OrderStatus.CANCELLED,
        OrderStatus.REJECTED,
        OrderStatus.FAILED_SUBMISSION,
    }
)

ACTIVE_ORDER_STATUSES = frozenset(
    {
        OrderStatus.PENDING_SUBMIT,
        OrderStatus.SUBMIT_UNCERTAIN,
        OrderStatus.SUBMITTED,
        OrderStatus.PARTIALLY_FILLED,
        OrderStatus.PENDING_CANCEL,
    }
)


@dataclass(frozen=True)
class ContractSpec:
    """Resolved IBKR instrument metadata including currency sub-unit conversion."""

    con_id: int
    symbol: str
    local_symbol: str
    sec_type: str  # STK, CASH, FUT
    exchange: str
    primary_exchange: str
    currency: str  # Quote currency (e.g., GBX for LSE pence, USD, EUR)
    settlement_currency: str  # Cash settlement currency (e.g., GBP)
    price_multiplier: Decimal  # e.g., Decimal("0.01") for GBX -> GBP
    min_tick: Decimal
    min_size: Decimal = Decimal("1")
    lot_size: Decimal = Decimal("1")
    trading_permissions: Tuple[str, ...] = ()
    market_data_entitled: bool = True
    stamp_duty_applicable: bool = False
    status: str = "ACTIVE"
    description: str = ""

    def quote_to_settlement_price(self, quote_price: Decimal) -> Decimal:
        """Convert a quote-currency price (e.g., GBX pence) to settlement currency (e.g., GBP)."""
        return (quote_price * self.price_multiplier).quantize(PRICE_QUANT, rounding=ROUND_HALF_UP)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "con_id": self.con_id,
            "symbol": self.symbol,
            "local_symbol": self.local_symbol,
            "sec_type": self.sec_type,
            "exchange": self.exchange,
            "primary_exchange": self.primary_exchange,
            "currency": self.currency,
            "settlement_currency": self.settlement_currency,
            "price_multiplier": str(self.price_multiplier),
            "min_tick": str(self.min_tick),
            "min_size": str(self.min_size),
            "lot_size": str(self.lot_size),
            "trading_permissions": list(self.trading_permissions),
            "market_data_entitled": self.market_data_entitled,
            "stamp_duty_applicable": self.stamp_duty_applicable,
            "status": self.status,
            "description": self.description,
        }


@dataclass(frozen=True)
class ContractQuery:
    """Query criteria for resolving an instrument."""

    con_id: Optional[int] = None
    symbol: Optional[str] = None
    sec_type: Optional[str] = None
    exchange: Optional[str] = None
    primary_exchange: Optional[str] = None
    currency: Optional[str] = None

    def cache_key(self) -> Tuple[Any, ...]:
        return (
            self.con_id,
            self.symbol.upper() if self.symbol else None,
            self.sec_type.upper() if self.sec_type else None,
            self.exchange.upper() if self.exchange else None,
            self.primary_exchange.upper() if self.primary_exchange else None,
            self.currency.upper() if self.currency else None,
        )


@dataclass(frozen=True)
class RawQuote:
    """Unnormalized broker/fixture quote tick."""

    con_id: int
    bid: Optional[Decimal]
    ask: Optional[Decimal]
    last: Optional[Decimal]
    bid_size: Decimal
    ask_size: Decimal
    timestamp: datetime
    currency: str
    source: str = "SIM"


@dataclass(frozen=True)
class NormalizedQuote:
    """Validated, normalized quote in both quote currency and settlement currency."""

    con_id: int
    symbol: str
    quote_currency: str
    settlement_currency: str
    bid_quote: Decimal
    ask_quote: Decimal
    last_quote: Decimal
    mid_quote: Decimal
    bid_settlement: Decimal
    ask_settlement: Decimal
    mid_settlement: Decimal
    bid_size: Decimal
    ask_size: Decimal
    spread_bps: Decimal
    timestamp: datetime
    source: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "con_id": self.con_id,
            "symbol": self.symbol,
            "quote_currency": self.quote_currency,
            "settlement_currency": self.settlement_currency,
            "bid_quote": str(self.bid_quote),
            "ask_quote": str(self.ask_quote),
            "mid_quote": str(self.mid_quote),
            "bid_settlement": str(self.bid_settlement),
            "ask_settlement": str(self.ask_settlement),
            "mid_settlement": str(self.mid_settlement),
            "spread_bps": str(self.spread_bps),
            "timestamp": format_utc(self.timestamp),
            "source": self.source,
        }


@dataclass(frozen=True)
class OrderIntent:
    """Immutable user/strategy intent with idempotency and correlation tracking."""

    intent_id: str
    correlation_id: str
    contract_query: ContractQuery
    side: OrderSide
    order_type: OrderType
    quantity: Decimal
    limit_price: Optional[Decimal] = None  # In quote currency (e.g., GBX for LSE stocks)
    tif: TimeInForce = TimeInForce.DAY
    created_at: Optional[datetime] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "intent_id": self.intent_id,
            "correlation_id": self.correlation_id,
            "contract_query": {
                "con_id": self.contract_query.con_id,
                "symbol": self.contract_query.symbol,
                "sec_type": self.contract_query.sec_type,
                "exchange": self.contract_query.exchange,
                "primary_exchange": self.contract_query.primary_exchange,
                "currency": self.contract_query.currency,
            },
            "side": self.side.value,
            "order_type": self.order_type.value,
            "quantity": str(self.quantity),
            "limit_price": str(self.limit_price) if self.limit_price is not None else None,
            "tif": self.tif.value,
            "created_at": format_utc(self.created_at) if self.created_at else None,
        }


@dataclass(frozen=True)
class RiskDecision:
    """Outcome of pre-trade risk checks."""

    approved: bool
    correlation_id: str
    intent_id: str
    reasons: Tuple[str, ...] = ()
    checks: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "approved": self.approved,
            "correlation_id": self.correlation_id,
            "intent_id": self.intent_id,
            "reasons": list(self.reasons),
            "checks": dict(self.checks),
        }


@dataclass
class OrderRecord:
    """Mutable OMS state for a tracked order."""

    intent_id: str
    correlation_id: str
    config_version: str
    order_id: Optional[int]
    client_id: int
    contract: Optional[ContractSpec]
    side: OrderSide
    order_type: OrderType
    quantity: Decimal
    limit_price: Optional[Decimal]
    tif: TimeInForce
    status: OrderStatus
    filled_qty: Decimal = Decimal("0")
    remaining_qty: Decimal = Decimal("0")
    cancelled_qty: Decimal = Decimal("0")
    avg_fill_price_quote: Decimal = Decimal("0")
    avg_fill_price_settlement: Decimal = Decimal("0")
    total_commission: Decimal = Decimal("0")
    total_tax: Decimal = Decimal("0")
    perm_id: Optional[int] = None
    last_reason: str = ""
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    submission_attempts: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "intent_id": self.intent_id,
            "correlation_id": self.correlation_id,
            "config_version": self.config_version,
            "order_id": self.order_id,
            "perm_id": self.perm_id,
            "client_id": self.client_id,
            "symbol": self.contract.symbol if self.contract else None,
            "con_id": self.contract.con_id if self.contract else None,
            "currency": self.contract.currency if self.contract else None,
            "settlement_currency": self.contract.settlement_currency if self.contract else None,
            "side": self.side.value,
            "order_type": self.order_type.value,
            "quantity": str(self.quantity),
            "limit_price": str(self.limit_price) if self.limit_price is not None else None,
            "tif": self.tif.value,
            "status": self.status.value,
            "filled_qty": str(self.filled_qty),
            "remaining_qty": str(self.remaining_qty),
            "cancelled_qty": str(self.cancelled_qty),
            "avg_fill_price_quote": str(self.avg_fill_price_quote),
            "avg_fill_price_settlement": str(self.avg_fill_price_settlement),
            "total_commission": str(self.total_commission),
            "total_tax": str(self.total_tax),
            "last_reason": self.last_reason,
            "submission_attempts": self.submission_attempts,
            "created_at": format_utc(self.created_at) if self.created_at else None,
            "updated_at": format_utc(self.updated_at) if self.updated_at else None,
        }


@dataclass(frozen=True)
class ExecutionReport:
    """Single broker execution fill report keyed by unique exec_id."""

    exec_id: str
    order_id: int
    perm_id: int
    client_id: int
    con_id: int
    symbol: str
    side: OrderSide
    shares: Decimal
    price_quote: Decimal
    price_settlement: Decimal
    quote_currency: str
    settlement_currency: str
    exchange: str
    timestamp: datetime
    order_ref: str = ""
    commission: Decimal = Decimal("0")
    tax: Decimal = Decimal("0")
    commission_currency: str = "GBP"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "exec_id": self.exec_id,
            "order_id": self.order_id,
            "perm_id": self.perm_id,
            "client_id": self.client_id,
            "con_id": self.con_id,
            "symbol": self.symbol,
            "side": self.side.value,
            "shares": str(self.shares),
            "price_quote": str(self.price_quote),
            "price_settlement": str(self.price_settlement),
            "quote_currency": self.quote_currency,
            "settlement_currency": self.settlement_currency,
            "exchange": self.exchange,
            "order_ref": self.order_ref,
            "commission": str(self.commission),
            "tax": str(self.tax),
            "commission_currency": self.commission_currency,
            "timestamp": format_utc(self.timestamp),
        }


@dataclass(frozen=True)
class CommissionRecord:
    """Broker commission report matching an exec_id."""

    exec_id: str
    commission: Decimal
    tax: Decimal
    currency: str
    realized_pnl: Optional[Decimal] = None


@dataclass(frozen=True)
class BrokerOpenOrder:
    """Snapshot of an open order reported by TWS openOrder callback."""

    order_id: int
    perm_id: int
    client_id: int
    con_id: int
    symbol: str
    side: OrderSide
    order_type: OrderType
    total_qty: Decimal
    filled_qty: Decimal
    remaining_qty: Decimal
    limit_price: Optional[Decimal]
    status: OrderStatus
    order_ref: str


@dataclass(frozen=True)
class BrokerPosition:
    """Position snapshot reported by TWS position callback."""

    account_id: str
    con_id: int
    symbol: str
    settlement_currency: str
    quantity: Decimal
    avg_cost_settlement: Decimal


@dataclass(frozen=True)
class ReconciliationDiscrepancy:
    """Single mismatch discovered during local-vs-broker reconciliation."""

    category: str  # "POSITION_QTY", "POSITION_AVG_COST", "CASH_BALANCE", "MISSING_LOCAL", "MISSING_BROKER"
    key: str
    local_value: str
    broker_value: str
    detail: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "category": self.category,
            "key": self.key,
            "local_value": self.local_value,
            "broker_value": self.broker_value,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class ReconciliationReport:
    """Result of comparing local paper portfolio against broker snapshots."""

    correlation_id: str
    timestamp: datetime
    matched: bool
    positions_checked: int
    currencies_checked: int
    discrepancies: Tuple[ReconciliationDiscrepancy, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "correlation_id": self.correlation_id,
            "timestamp": format_utc(self.timestamp),
            "matched": self.matched,
            "positions_checked": self.positions_checked,
            "currencies_checked": self.currencies_checked,
            "discrepancy_count": len(self.discrepancies),
            "discrepancies": [d.to_dict() for d in self.discrepancies],
        }
