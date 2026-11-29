"""Domain models for OANDA v20 instruments, quotes, transactions, positions, and reports."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Mapping, Optional

from oanda_engine.types import (
    AccountMode,
    OrderSide,
    OrderStatus,
    OrderType,
    TimeInForce,
    format_rfc3339,
    parse_rfc3339,
    to_decimal,
)


@dataclass(frozen=True)
class FinancingSchedule:
    long_rate: Decimal
    short_rate: Decimal
    days_by_weekday: Mapping[str, int] = field(default_factory=dict)

    def days_charged(self, utc_time: datetime) -> int:
        weekday = utc_time.strftime("%A").upper()
        return int(self.days_by_weekday.get(weekday, 1))


@dataclass(frozen=True)
class Instrument:
    name: str
    display_name: str
    instrument_type: str
    base_currency: str
    quote_currency: str
    pip_location: int
    display_precision: int
    trade_units_precision: int
    minimum_trade_size: Decimal
    maximum_order_units: Decimal
    margin_rate: Decimal
    financing: FinancingSchedule

    @property
    def pip_size(self) -> Decimal:
        return Decimal("1").scaleb(self.pip_location)

    @property
    def tick_size(self) -> Decimal:
        return Decimal("1").scaleb(-self.display_precision)

    @classmethod
    def from_v20(cls, payload: Mapping[str, Any]) -> Instrument:
        name = str(payload["name"]).upper()
        parts = name.split("_")
        if len(parts) != 2:
            raise ValueError(f"Expected FX instrument in BASE_QUOTE form; got {name!r}")
        fin_raw = payload.get("financing", {}) or {}
        days_map: dict[str, int] = {}
        for item in fin_raw.get("financingDaysOfWeek", []):
            days_map[str(item["dayOfWeek"]).upper()] = int(item["daysCharged"])
        financing = FinancingSchedule(
            long_rate=to_decimal(fin_raw.get("longRate", "0")),
            short_rate=to_decimal(fin_raw.get("shortRate", "0")),
            days_by_weekday=days_map,
        )
        return cls(
            name=name,
            display_name=str(payload.get("displayName", name.replace("_", "/"))),
            instrument_type=str(payload.get("type", "CURRENCY")),
            base_currency=parts[0],
            quote_currency=parts[1],
            pip_location=int(payload["pipLocation"]),
            display_precision=int(payload["displayPrecision"]),
            trade_units_precision=int(payload.get("tradeUnitsPrecision", 0)),
            minimum_trade_size=to_decimal(payload.get("minimumTradeSize", "1")),
            maximum_order_units=to_decimal(payload.get("maximumOrderUnits", "100000000")),
            margin_rate=to_decimal(payload.get("marginRate", "0.0333")),
            financing=financing,
        )


@dataclass(frozen=True)
class PriceQuote:
    instrument: str
    time: datetime
    bid: Decimal
    ask: Decimal
    closeout_bid: Decimal
    closeout_ask: Decimal
    tradeable: bool
    status: str = "tradeable"

    @property
    def mid(self) -> Decimal:
        return (self.bid + self.ask) / Decimal("2")

    @property
    def spread(self) -> Decimal:
        return self.ask - self.bid

    @classmethod
    def from_v20(cls, payload: Mapping[str, Any]) -> PriceQuote:
        bids = payload.get("bids") or []
        asks = payload.get("asks") or []
        if not bids or not asks:
            raise ValueError(f"Price payload missing bids/asks: {payload!r}")
        bid = to_decimal(bids[0]["price"])
        ask = to_decimal(asks[0]["price"])
        closeout_bid = to_decimal(payload.get("closeoutBid", str(bid)))
        closeout_ask = to_decimal(payload.get("closeoutAsk", str(ask)))
        return cls(
            instrument=str(payload["instrument"]).upper(),
            time=parse_rfc3339(payload["time"]),
            bid=bid,
            ask=ask,
            closeout_bid=closeout_bid,
            closeout_ask=closeout_ask,
            tradeable=bool(payload.get("tradeable", False)),
            status=str(payload.get("status", "tradeable")),
        )


@dataclass(frozen=True)
class HeartbeatEvent:
    stream_name: str
    time: datetime
    last_transaction_id: Optional[str] = None


@dataclass(frozen=True)
class TransactionEvent:
    transaction_id: str
    time: datetime
    account_id: str
    tx_type: str
    instrument: Optional[str] = None
    units: Decimal = Decimal("0")
    price: Optional[Decimal] = None
    pl: Decimal = Decimal("0")
    financing: Decimal = Decimal("0")
    commission: Decimal = Decimal("0")
    account_balance: Optional[Decimal] = None
    order_id: Optional[str] = None
    client_order_id: Optional[str] = None
    reason: str = ""
    raw: Mapping[str, Any] = field(default_factory=dict)

    @property
    def numeric_id(self) -> int:
        return int(self.transaction_id)

    @classmethod
    def from_v20(cls, payload: Mapping[str, Any]) -> TransactionEvent:
        client_ext = payload.get("clientExtensions") or {}
        client_id = client_ext.get("id")
        return cls(
            transaction_id=str(payload["id"]),
            time=parse_rfc3339(payload["time"]),
            account_id=str(payload.get("accountID", "")),
            tx_type=str(payload["type"]).upper(),
            instrument=str(payload["instrument"]).upper() if payload.get("instrument") else None,
            units=to_decimal(payload["units"]) if payload.get("units") is not None else Decimal("0"),
            price=to_decimal(payload["price"]) if payload.get("price") is not None else None,
            pl=to_decimal(payload["pl"]) if payload.get("pl") is not None else Decimal("0"),
            financing=to_decimal(payload["financing"])
            if payload.get("financing") is not None
            else Decimal("0"),
            commission=to_decimal(payload["commission"])
            if payload.get("commission") is not None
            else Decimal("0"),
            account_balance=to_decimal(payload["accountBalance"])
            if payload.get("accountBalance") is not None
            else None,
            order_id=str(payload["orderID"]) if payload.get("orderID") is not None else None,
            client_order_id=str(client_id) if client_id is not None else None,
            reason=str(payload.get("reason", "")),
            raw=dict(payload),
        )


@dataclass
class Trade:
    trade_id: str
    instrument: str
    units: Decimal  # signed: >0 long, <0 short
    open_price: Decimal
    open_time: datetime
    financing: Decimal = Decimal("0")
    realised_pl: Decimal = Decimal("0")
    client_order_id: Optional[str] = None

    @property
    def side(self) -> OrderSide:
        return OrderSide.BUY if self.units > 0 else OrderSide.SELL


@dataclass(frozen=True)
class PositionSummary:
    instrument: str
    long_units: Decimal
    long_avg_price: Optional[Decimal]
    short_units: Decimal  # negative or zero
    short_avg_price: Optional[Decimal]
    net_units: Decimal
    unrealised_pl_home: Decimal
    realised_pl_home: Decimal
    financing_home: Decimal
    margin_used_home: Decimal
    gross_notional_home: Decimal
    net_notional_home: Decimal


@dataclass(frozen=True)
class AccountSnapshot:
    account_id: str
    currency: str
    balance: Decimal
    last_transaction_id: str
    hedging_enabled: bool
    realised_pl: Decimal = Decimal("0")
    financing: Decimal = Decimal("0")
    commission: Decimal = Decimal("0")
    unrealised_pl: Decimal = Decimal("0")
    nav: Decimal = Decimal("0")
    margin_used: Decimal = Decimal("0")
    margin_available: Decimal = Decimal("0")
    open_trades: tuple[dict[str, Any], ...] = ()
    raw: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def from_v20(cls, payload: Mapping[str, Any]) -> AccountSnapshot:
        acct = payload.get("account", payload)
        balance = to_decimal(acct["balance"])
        unrealised = to_decimal(acct.get("unrealizedPL", "0"))
        nav = to_decimal(acct.get("NAV", str(balance + unrealised)))
        margin_used = to_decimal(acct.get("marginUsed", "0"))
        margin_avail = to_decimal(acct.get("marginAvailable", str(nav - margin_used)))
        last_tx = str(payload.get("lastTransactionID", acct.get("lastTransactionID", "0")))
        return cls(
            account_id=str(acct["id"]),
            currency=str(acct["currency"]).upper(),
            balance=balance,
            last_transaction_id=last_tx,
            hedging_enabled=bool(acct.get("hedgingEnabled", False)),
            realised_pl=to_decimal(acct.get("pl", "0")),
            financing=to_decimal(acct.get("financing", "0")),
            commission=to_decimal(acct.get("commission", "0")),
            unrealised_pl=unrealised,
            nav=nav,
            margin_used=margin_used,
            margin_available=margin_avail,
            open_trades=tuple(acct.get("trades", [])),
            raw=dict(acct),
        )


@dataclass(frozen=True)
class OrderIntent:
    instrument: str
    units: Decimal  # signed: >0 BUY, <0 SELL
    order_type: OrderType = OrderType.MARKET
    time_in_force: TimeInForce = TimeInForce.FOK
    correlation_id: str = ""
    client_order_id: Optional[str] = None
    price: Optional[Decimal] = None
    price_bound: Optional[Decimal] = None
    close_trade_id: Optional[str] = None  # optional explicit trade close in hedging mode
    comment: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "instrument", self.instrument.upper())
        object.__setattr__(self, "units", to_decimal(self.units))
        if self.price is not None:
            object.__setattr__(self, "price", to_decimal(self.price))
        if self.price_bound is not None:
            object.__setattr__(self, "price_bound", to_decimal(self.price_bound))

    @property
    def side(self) -> OrderSide:
        if self.units == 0:
            raise ValueError("Order units cannot be zero.")
        return OrderSide.BUY if self.units > 0 else OrderSide.SELL


@dataclass(frozen=True)
class OrderResult:
    status: OrderStatus
    correlation_id: str
    client_order_id: Optional[str]
    instrument: str
    requested_units: Decimal
    filled_units: Decimal = Decimal("0")
    fill_price: Optional[Decimal] = None
    transaction_id: Optional[str] = None
    realised_pl_home: Decimal = Decimal("0")
    rejection_code: Optional[str] = None
    rejection_reason: Optional[str] = None
    reconciled_existing: bool = False


@dataclass(frozen=True)
class ConversionFactor:
    from_currency: str
    to_currency: str
    rate: Decimal
    path: tuple[str, ...]
    convention: str  # "identity" | "direct" | "inverse" | "triangulated"


@dataclass(frozen=True)
class ReconciliationReport:
    correlation_id: str
    reconciled_at: datetime
    previous_transaction_id: str
    new_transaction_id: str
    fetched_count: int
    applied_count: int
    duplicate_count: int
    snapshot_balance: Decimal
    ledger_balance: Decimal
    balance_diff: Decimal
    in_sync: bool
    discrepancies: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExposureReport:
    as_of: datetime
    home_currency: str
    account_mode: AccountMode
    balance: Decimal
    nav: Decimal
    margin_used: Decimal
    margin_available: Decimal
    margin_utilization_pct: Decimal
    margin_closeout_pct: Decimal
    margin_warning_triggered: bool
    total_gross_exposure_home: Decimal
    total_net_exposure_home: Decimal
    by_instrument: Mapping[str, PositionSummary]
    currency_exposures: Mapping[str, Decimal]  # signed exposure in currency units
    currency_exposures_home: Mapping[str, Decimal]  # signed exposure converted to home currency


@dataclass(frozen=True)
class PnLAttribution:
    as_of: datetime
    home_currency: str
    realised_trade_pnl: Decimal
    unrealised_pnl: Decimal
    financing_pnl: Decimal
    commission: Decimal
    net_total_pnl: Decimal
    by_instrument: Mapping[str, Mapping[str, Decimal]]


@dataclass(frozen=True)
class AuditRecord:
    timestamp: datetime
    event_type: str
    correlation_id: str
    config_version: str
    account_id: str
    outcome: str
    details: Mapping[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": format_rfc3339(self.timestamp),
            "event_type": self.event_type,
            "correlation_id": self.correlation_id,
            "config_version": self.config_version,
            "account_id": self.account_id,
            "outcome": self.outcome,
            "details": _stringify_decimals(self.details),
        }


def _stringify_decimals(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, datetime):
        return format_rfc3339(obj)
    if isinstance(obj, Mapping):
        return {str(k): _stringify_decimals(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_stringify_decimals(v) for v in obj]
    return obj
