"""Typed domain models using exact Decimal arithmetic and UTC ISO-8601 timestamps."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple


def to_decimal(value: Any, *, field_name: str = "value") -> Decimal:
    """Convert numeric or string inputs into exact Decimal without float precision drift."""
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, bool) or value is None:
        raise ValueError(f"{field_name} must be numeric, got {value!r}")
    elif isinstance(value, (int, float)):
        result = Decimal(str(value))
    elif isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            raise ValueError(f"{field_name} cannot be blank")
        result = Decimal(stripped)
    else:
        raise ValueError(f"Cannot convert {field_name}={value!r} to Decimal")

    if not result.is_finite():
        raise ValueError(f"{field_name} must be finite, got {value!r}")
    return result


def parse_utc_timestamp(value: str) -> datetime:
    """Parse an ISO-8601 UTC timestamp string into a timezone-aware UTC datetime."""
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_utc_timestamp(dt: datetime) -> str:
    """Format a datetime as canonical UTC ISO-8601 with trailing Z."""
    utc_dt = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


class OrderSide(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(str, Enum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"
    STOP = "STOP"
    STOP_LIMIT = "STOP_LIMIT"


class TimeValidity(str, Enum):
    DAY = "DAY"
    GOOD_TILL_CANCEL = "GOOD_TILL_CANCEL"


class OrderJournalState(str, Enum):
    PENDING_SUBMIT = "PENDING_SUBMIT"
    SUBMITTED = "SUBMITTED"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"
    AMBIGUOUS_OUTCOME = "AMBIGUOUS_OUTCOME"
    RECONCILED_FOUND = "RECONCILED_FOUND"
    RECONCILED_NOT_FOUND = "RECONCILED_NOT_FOUND"


@dataclass(frozen=True)
class AccountInfo:
    account_id: int
    currency_code: str

    @classmethod
    def from_api(cls, data: Dict[str, Any]) -> "AccountInfo":
        return cls(
            account_id=int(data["id"]),
            currency_code=str(data["currencyCode"]).upper(),
        )


@dataclass(frozen=True)
class AccountCash:
    free: Decimal
    total: Decimal
    ppl: Decimal
    result: Decimal
    invested: Decimal
    pie_cash: Decimal
    blocked: Decimal

    @classmethod
    def from_api(cls, data: Dict[str, Any]) -> "AccountCash":
        return cls(
            free=to_decimal(data["free"], field_name="free"),
            total=to_decimal(data["total"], field_name="total"),
            ppl=to_decimal(data["ppl"], field_name="ppl"),
            result=to_decimal(data["result"], field_name="result"),
            invested=to_decimal(data["invested"], field_name="invested"),
            pie_cash=to_decimal(data.get("pieCash", 0), field_name="pieCash"),
            blocked=to_decimal(data.get("blocked", 0), field_name="blocked"),
        )

    def to_dict(self) -> Dict[str, str]:
        return {
            "free": str(self.free),
            "total": str(self.total),
            "ppl": str(self.ppl),
            "result": str(self.result),
            "invested": str(self.invested),
            "pie_cash": str(self.pie_cash),
            "blocked": str(self.blocked),
        }


@dataclass(frozen=True)
class TimeEvent:
    date: datetime
    event_type: str

    @classmethod
    def from_api(cls, data: Dict[str, Any]) -> "TimeEvent":
        return cls(
            date=parse_utc_timestamp(str(data["date"])),
            event_type=str(data["type"]),
        )


@dataclass(frozen=True)
class WorkingSchedule:
    schedule_id: int
    time_events: Tuple[TimeEvent, ...]

    @classmethod
    def from_api(cls, data: Dict[str, Any]) -> "WorkingSchedule":
        return cls(
            schedule_id=int(data["id"]),
            time_events=tuple(TimeEvent.from_api(ev) for ev in data.get("timeEvents", [])),
        )


@dataclass(frozen=True)
class Exchange:
    exchange_id: int
    name: str
    working_schedules: Tuple[WorkingSchedule, ...]

    @classmethod
    def from_api(cls, data: Dict[str, Any]) -> "Exchange":
        return cls(
            exchange_id=int(data["id"]),
            name=str(data["name"]),
            working_schedules=tuple(
                WorkingSchedule.from_api(ws) for ws in data.get("workingSchedules", [])
            ),
        )


@dataclass(frozen=True)
class Instrument:
    ticker: str
    instrument_type: str
    working_schedule_id: int
    isin: str
    currency_code: str
    name: str
    short_name: str
    min_trade_quantity: Decimal
    max_open_quantity: Decimal
    added_on: datetime
    extended_hours: bool = False
    allow_fractional: bool = True

    @property
    def quantity_decimals(self) -> int:
        if not self.allow_fractional:
            return 0
        exponent = self.min_trade_quantity.normalize().as_tuple().exponent
        if isinstance(exponent, int) and exponent < 0:
            return max(-exponent, 6)
        return 0

    @classmethod
    def from_api(cls, data: Dict[str, Any]) -> "Instrument":
        min_qty = to_decimal(data["minTradeQuantity"], field_name="minTradeQuantity")
        explicit_fractional = data.get("allowFractional")
        if explicit_fractional is None:
            allow_fractional = min_qty < Decimal("1")
        else:
            allow_fractional = bool(explicit_fractional)
        return cls(
            ticker=str(data["ticker"]),
            instrument_type=str(data["type"]).upper(),
            working_schedule_id=int(data["workingScheduleId"]),
            isin=str(data["isin"]),
            currency_code=str(data["currencyCode"]).upper(),
            name=str(data["name"]),
            short_name=str(data["shortName"]),
            min_trade_quantity=min_qty,
            max_open_quantity=to_decimal(data["maxOpenQuantity"], field_name="maxOpenQuantity"),
            added_on=parse_utc_timestamp(str(data["addedOn"])),
            extended_hours=bool(data.get("extendedHours", False)),
            allow_fractional=allow_fractional,
        )


@dataclass(frozen=True)
class Position:
    ticker: str
    quantity: Decimal
    average_price: Decimal
    current_price: Decimal
    ppl: Decimal
    fx_ppl: Decimal
    initial_fill_date: datetime
    frontend: str
    max_buy: Decimal
    max_sell: Decimal
    pie_quantity: Decimal

    @classmethod
    def from_api(cls, data: Dict[str, Any]) -> "Position":
        return cls(
            ticker=str(data["ticker"]),
            quantity=to_decimal(data["quantity"], field_name="quantity"),
            average_price=to_decimal(data["averagePrice"], field_name="averagePrice"),
            current_price=to_decimal(data["currentPrice"], field_name="currentPrice"),
            ppl=to_decimal(data["ppl"], field_name="ppl"),
            fx_ppl=to_decimal(data.get("fxPpl", 0), field_name="fxPpl"),
            initial_fill_date=parse_utc_timestamp(str(data["initialFillDate"])),
            frontend=str(data.get("frontend", "API")),
            max_buy=to_decimal(data.get("maxBuy", 0), field_name="maxBuy"),
            max_sell=to_decimal(data.get("maxSell", data["quantity"]), field_name="maxSell"),
            pie_quantity=to_decimal(data.get("pieQuantity", 0), field_name="pieQuantity"),
        )


@dataclass(frozen=True)
class BrokerOrder:
    order_id: int
    ticker: str
    order_type: str
    status: str
    quantity: Decimal
    filled_quantity: Decimal
    limit_price: Optional[Decimal]
    stop_price: Optional[Decimal]
    time_validity: Optional[str]
    creation_time: datetime
    strategy: str = "QUANTITY"

    @classmethod
    def from_api(cls, data: Dict[str, Any]) -> "BrokerOrder":
        limit_raw = data.get("limitPrice")
        stop_raw = data.get("stopPrice")
        return cls(
            order_id=int(data["id"]),
            ticker=str(data["ticker"]),
            order_type=str(data["type"]).upper(),
            status=str(data["status"]).upper(),
            quantity=to_decimal(data["quantity"], field_name="quantity"),
            filled_quantity=to_decimal(data.get("filledQuantity", 0), field_name="filledQuantity"),
            limit_price=to_decimal(limit_raw, field_name="limitPrice") if limit_raw is not None else None,
            stop_price=to_decimal(stop_raw, field_name="stopPrice") if stop_raw is not None else None,
            time_validity=str(data["timeValidity"]) if data.get("timeValidity") is not None else None,
            creation_time=parse_utc_timestamp(str(data["creationTime"])),
            strategy=str(data.get("strategy", "QUANTITY")),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "order_id": self.order_id,
            "ticker": self.ticker,
            "order_type": self.order_type,
            "status": self.status,
            "quantity": str(self.quantity),
            "filled_quantity": str(self.filled_quantity),
            "limit_price": str(self.limit_price) if self.limit_price is not None else None,
            "stop_price": str(self.stop_price) if self.stop_price is not None else None,
            "time_validity": self.time_validity,
            "creation_time": format_utc_timestamp(self.creation_time),
            "strategy": self.strategy,
        }


@dataclass(frozen=True)
class OrderTax:
    fill_id: str
    name: str
    quantity: Decimal
    time_charged: datetime

    @classmethod
    def from_api(cls, data: Dict[str, Any]) -> "OrderTax":
        return cls(
            fill_id=str(data["fillId"]),
            name=str(data["name"]),
            quantity=to_decimal(data["quantity"], field_name="quantity"),
            time_charged=parse_utc_timestamp(str(data["timeCharged"])),
        )


@dataclass(frozen=True)
class HistoricalOrder:
    order_id: int
    order_type: str
    ticker: str
    ordered_quantity: Decimal
    filled_quantity: Decimal
    fill_price: Optional[Decimal]
    fill_cost: Optional[Decimal]
    fill_currency: str
    status: str
    date_created: datetime
    date_executed: Optional[datetime]
    date_modified: datetime
    taxes: Tuple[OrderTax, ...] = field(default_factory=tuple)

    @classmethod
    def from_api(cls, data: Dict[str, Any]) -> "HistoricalOrder":
        return cls(
            order_id=int(data["id"]),
            order_type=str(data["type"]).upper(),
            ticker=str(data["ticker"]),
            ordered_quantity=to_decimal(data["orderedQuantity"], field_name="orderedQuantity"),
            filled_quantity=to_decimal(data.get("filledQuantity", 0), field_name="filledQuantity"),
            fill_price=(
                to_decimal(data["fillPrice"], field_name="fillPrice")
                if data.get("fillPrice") is not None
                else None
            ),
            fill_cost=(
                to_decimal(data["fillCost"], field_name="fillCost")
                if data.get("fillCost") is not None
                else None
            ),
            fill_currency=str(data.get("fillCurrency", "GBP")).upper(),
            status=str(data["status"]).upper(),
            date_created=parse_utc_timestamp(str(data["dateCreated"])),
            date_executed=(
                parse_utc_timestamp(str(data["dateExecuted"]))
                if data.get("dateExecuted") is not None
                else None
            ),
            date_modified=parse_utc_timestamp(str(data["dateModified"])),
            taxes=tuple(OrderTax.from_api(t) for t in data.get("taxes", [])),
        )


@dataclass(frozen=True)
class DividendRecord:
    ticker: str
    reference: str
    quantity: Decimal
    amount: Decimal
    gross_amount_per_share: Decimal
    paid_on: datetime
    dividend_type: str

    @classmethod
    def from_api(cls, data: Dict[str, Any]) -> "DividendRecord":
        return cls(
            ticker=str(data["ticker"]),
            reference=str(data["reference"]),
            quantity=to_decimal(data["quantity"], field_name="quantity"),
            amount=to_decimal(data["amount"], field_name="amount"),
            gross_amount_per_share=to_decimal(
                data.get("grossAmountPerShare", 0), field_name="grossAmountPerShare"
            ),
            paid_on=parse_utc_timestamp(str(data["paidOn"])),
            dividend_type=str(data.get("type", "ORDINARY")),
        )


@dataclass(frozen=True)
class CashTransaction:
    transaction_type: str
    amount: Decimal
    reference: str
    date_time: datetime

    @classmethod
    def from_api(cls, data: Dict[str, Any]) -> "CashTransaction":
        return cls(
            transaction_type=str(data["type"]).upper(),
            amount=to_decimal(data["amount"], field_name="amount"),
            reference=str(data["reference"]),
            date_time=parse_utc_timestamp(str(data["dateTime"])),
        )


@dataclass(frozen=True)
class Quote:
    ticker: str
    currency: str
    bid: Decimal
    ask: Decimal
    last: Decimal
    timestamp: datetime

    @property
    def mid(self) -> Decimal:
        return (self.bid + self.ask) / Decimal("2")

    def to_dict(self) -> Dict[str, str]:
        return {
            "ticker": self.ticker,
            "currency": self.currency,
            "bid": str(self.bid),
            "ask": str(self.ask),
            "last": str(self.last),
            "timestamp": format_utc_timestamp(self.timestamp),
        }


@dataclass(frozen=True)
class OrderRequest:
    """User-facing equity/ETF order intent before broker serialization."""

    ticker: str
    side: OrderSide
    order_type: OrderType
    quantity: Decimal
    limit_price: Optional[Decimal] = None
    stop_price: Optional[Decimal] = None
    time_validity: TimeValidity = TimeValidity.DAY
    extended_hours: bool = False
    account_type: str = "INVEST_DEMO"
    correlation_id: Optional[str] = None

    @property
    def signed_quantity(self) -> Decimal:
        return self.quantity if self.side == OrderSide.BUY else -self.quantity

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ticker": self.ticker,
            "side": self.side.value,
            "order_type": self.order_type.value,
            "quantity": str(self.quantity),
            "signed_quantity": str(self.signed_quantity),
            "limit_price": str(self.limit_price) if self.limit_price is not None else None,
            "stop_price": str(self.stop_price) if self.stop_price is not None else None,
            "time_validity": self.time_validity.value,
            "extended_hours": self.extended_hours,
            "account_type": self.account_type,
            "correlation_id": self.correlation_id,
        }


@dataclass(frozen=True)
class JournalRecord:
    client_order_key: str
    correlation_id: str
    config_version: str
    ticker: str
    side: str
    order_type: str
    signed_quantity: Decimal
    limit_price: Optional[Decimal]
    stop_price: Optional[Decimal]
    state: OrderJournalState
    broker_order_id: Optional[int]
    attempt_count: int
    created_at: datetime
    updated_at: datetime
    last_error: Optional[str] = None
    reconciliation_note: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "client_order_key": self.client_order_key,
            "correlation_id": self.correlation_id,
            "config_version": self.config_version,
            "ticker": self.ticker,
            "side": self.side,
            "order_type": self.order_type,
            "signed_quantity": str(self.signed_quantity),
            "limit_price": str(self.limit_price) if self.limit_price is not None else None,
            "stop_price": str(self.stop_price) if self.stop_price is not None else None,
            "state": self.state.value,
            "broker_order_id": self.broker_order_id,
            "attempt_count": self.attempt_count,
            "created_at": format_utc_timestamp(self.created_at),
            "updated_at": format_utc_timestamp(self.updated_at),
            "last_error": self.last_error,
            "reconciliation_note": self.reconciliation_note,
        }


@dataclass(frozen=True)
class AuditEvent:
    event_id: int
    timestamp: datetime
    correlation_id: str
    config_version: str
    event_type: str
    inputs: Dict[str, Any]
    outcome: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "timestamp": format_utc_timestamp(self.timestamp),
            "correlation_id": self.correlation_id,
            "config_version": self.config_version,
            "event_type": self.event_type,
            "inputs": self.inputs,
            "outcome": self.outcome,
        }
