"""Immutable domain models: accounts, postings, journal entries, instruments, and ledger events."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Dict, Mapping, Optional, Tuple, Union

from portfolio_engine.errors import UnbalancedEntryError, ValidationError
from portfolio_engine.money import (
    ZERO,
    canonical_sha256,
    format_utc,
    normalize_currency,
    parse_utc_timestamp,
    to_decimal,
)


class CostBasisMethod(str, Enum):
    FIFO = "FIFO"
    AVERAGE_COST = "AVERAGE_COST"


class TradeSide(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class AccountCategory(str, Enum):
    ASSET = "ASSET"
    LIABILITY = "LIABILITY"
    EQUITY = "EQUITY"
    INCOME = "INCOME"
    EXPENSE = "EXPENSE"
    CLEARING = "CLEARING"


def make_account_code(category: AccountCategory, subtype: str, *parts: str) -> str:
    """Build a canonical colon-delimited chart-of-accounts code."""
    tokens = [category.value, subtype.upper()] + [p.upper() for p in parts if p]
    return ":".join(tokens)


def cash_account(currency: str) -> str:
    return make_account_code(AccountCategory.ASSET, "CASH", normalize_currency(currency))


def trade_receivable_account(currency: str) -> str:
    return make_account_code(
        AccountCategory.ASSET, "TRADE_RECEIVABLE", normalize_currency(currency)
    )


def trade_payable_account(currency: str) -> str:
    return make_account_code(
        AccountCategory.LIABILITY, "TRADE_PAYABLE", normalize_currency(currency)
    )


def dividend_receivable_account(currency: str) -> str:
    return make_account_code(
        AccountCategory.ASSET, "DIVIDEND_RECEIVABLE", normalize_currency(currency)
    )


def position_cost_account(instrument_id: str, currency: str) -> str:
    return make_account_code(
        AccountCategory.ASSET,
        "POSITION_COST",
        instrument_id.strip().upper(),
        normalize_currency(currency),
    )


def capital_account(currency: str) -> str:
    return make_account_code(AccountCategory.EQUITY, "CAPITAL", normalize_currency(currency))


def realised_pnl_account(currency: str) -> str:
    return make_account_code(
        AccountCategory.INCOME, "REALISED_PNL", normalize_currency(currency)
    )


def dividend_income_account(currency: str) -> str:
    return make_account_code(AccountCategory.INCOME, "DIVIDEND", normalize_currency(currency))


def fee_expense_account(currency: str) -> str:
    return make_account_code(AccountCategory.EXPENSE, "FEE", normalize_currency(currency))


def withholding_tax_account(currency: str) -> str:
    return make_account_code(
        AccountCategory.EXPENSE, "WITHHOLDING_TAX", normalize_currency(currency)
    )


def fx_bridge_account(currency: str) -> str:
    return make_account_code(
        AccountCategory.CLEARING, "FX_BRIDGE", normalize_currency(currency)
    )


def account_category(account_code: str) -> AccountCategory:
    """Extract the top-level accounting category from an account code."""
    prefix = account_code.split(":", 1)[0]
    try:
        return AccountCategory(prefix)
    except ValueError as exc:
        raise ValidationError(f"Unknown account category in {account_code!r}") from exc


@dataclass(frozen=True)
class Instrument:
    """Security master definition."""

    instrument_id: str
    name: str
    asset_class: str
    exchange: str
    quote_currency: str
    settlement_days: int = 2
    isin: str = ""

    def __post_init__(self) -> None:
        sym = self.instrument_id.strip().upper()
        if not sym:
            raise ValidationError("instrument_id must be non-empty")
        object.__setattr__(self, "instrument_id", sym)
        object.__setattr__(self, "quote_currency", normalize_currency(self.quote_currency))
        if self.settlement_days < 0:
            raise ValidationError("settlement_days must be non-negative")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Instrument":
        return cls(
            instrument_id=str(data["instrument_id"]),
            name=str(data.get("name", data["instrument_id"])),
            asset_class=str(data.get("asset_class", "EQUITY")),
            exchange=str(data.get("exchange", "UNKNOWN")),
            quote_currency=str(data["quote_currency"]),
            settlement_days=int(data.get("settlement_days", 2)),
            isin=str(data.get("isin", "")),
        )


@dataclass(frozen=True)
class Posting:
    """A single debit or credit line inside a double-entry journal entry."""

    account: str
    currency: str
    debit: Decimal = ZERO
    credit: Decimal = ZERO
    memo: str = ""

    def __post_init__(self) -> None:
        if not self.account or ":" not in self.account:
            raise ValidationError(f"Invalid account code: {self.account!r}")
        # Validate category prefix
        account_category(self.account)
        object.__setattr__(self, "currency", normalize_currency(self.currency))
        dr = to_decimal(self.debit, "debit")
        cr = to_decimal(self.credit, "credit")
        if dr < ZERO or cr < ZERO:
            raise ValidationError("Posting debit and credit must be non-negative")
        if dr > ZERO and cr > ZERO:
            raise ValidationError("A single posting cannot have both debit and credit > 0")
        if dr == ZERO and cr == ZERO:
            raise ValidationError("A posting must have either debit > 0 or credit > 0")
        object.__setattr__(self, "debit", dr)
        object.__setattr__(self, "credit", cr)

    def to_dict(self) -> Dict[str, str]:
        return {
            "account": self.account,
            "currency": self.currency,
            "debit": str(self.debit),
            "credit": str(self.credit),
            "memo": self.memo,
        }


@dataclass(frozen=True)
class JournalEntry:
    """An immutable, per-currency balanced double-entry journal entry."""

    entry_id: str
    event_id: str
    correlation_id: str
    timestamp: datetime
    description: str
    postings: Tuple[Posting, ...]
    config_version: str = "1.0.0"
    is_settlement_entry: bool = False

    def __post_init__(self) -> None:
        if not self.entry_id.strip():
            raise ValidationError("entry_id must be non-empty")
        if not self.event_id.strip():
            raise ValidationError("event_id must be non-empty")
        object.__setattr__(self, "timestamp", parse_utc_timestamp(self.timestamp))
        postings_tuple = tuple(self.postings)
        object.__setattr__(self, "postings", postings_tuple)

        # Verify strict per-currency double-entry balance: sum(DR) == sum(CR)
        by_ccy_dr: Dict[str, Decimal] = defaultdict(lambda: ZERO)
        by_ccy_cr: Dict[str, Decimal] = defaultdict(lambda: ZERO)
        for p in postings_tuple:
            by_ccy_dr[p.currency] += p.debit
            by_ccy_cr[p.currency] += p.credit

        for ccy in sorted(set(by_ccy_dr.keys()) | set(by_ccy_cr.keys())):
            dr = by_ccy_dr[ccy]
            cr = by_ccy_cr[ccy]
            if dr != cr:
                raise UnbalancedEntryError(
                    f"JournalEntry {self.entry_id} unbalanced in {ccy}: "
                    f"debits={dr} != credits={cr} (diff={dr - cr})"
                )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "entry_id": self.entry_id,
            "event_id": self.event_id,
            "correlation_id": self.correlation_id,
            "timestamp": format_utc(self.timestamp),
            "description": self.description,
            "config_version": self.config_version,
            "is_settlement_entry": self.is_settlement_entry,
            "postings": [p.to_dict() for p in self.postings],
        }


@dataclass(frozen=True)
class BaseEvent:
    """Common immutable metadata carried by every ledger event."""

    event_id: str
    timestamp: datetime
    correlation_id: str = ""
    source: str = "LOCAL_FIXTURE"
    revision: int = 1
    description: str = ""

    def _validate_base(self) -> None:
        if not self.event_id or not self.event_id.strip():
            raise ValidationError("event_id must be non-empty")
        object.__setattr__(self, "event_id", self.event_id.strip())
        object.__setattr__(self, "timestamp", parse_utc_timestamp(self.timestamp))
        if not self.correlation_id.strip():
            object.__setattr__(self, "correlation_id", f"CORR-{self.event_id}")
        if self.revision < 1:
            raise ValidationError("revision must be >= 1")

    def to_dict(self) -> Dict[str, Any]:
        raise NotImplementedError

    def fingerprint(self) -> str:
        """Return deterministic SHA-256 fingerprint for idempotent replay checks."""
        return canonical_sha256(self.to_dict())


@dataclass(frozen=True)
class DepositEvent(BaseEvent):
    currency: str = "GBP"
    amount: Decimal = ZERO

    def __post_init__(self) -> None:
        self._validate_base()
        object.__setattr__(self, "currency", normalize_currency(self.currency))
        amt = to_decimal(self.amount, "amount")
        if amt <= ZERO:
            raise ValidationError("Deposit amount must be strictly positive")
        object.__setattr__(self, "amount", amt)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_type": "DEPOSIT",
            "event_id": self.event_id,
            "timestamp": format_utc(self.timestamp),
            "correlation_id": self.correlation_id,
            "source": self.source,
            "revision": self.revision,
            "description": self.description,
            "currency": self.currency,
            "amount": str(self.amount),
        }


@dataclass(frozen=True)
class WithdrawalEvent(BaseEvent):
    currency: str = "GBP"
    amount: Decimal = ZERO

    def __post_init__(self) -> None:
        self._validate_base()
        object.__setattr__(self, "currency", normalize_currency(self.currency))
        amt = to_decimal(self.amount, "amount")
        if amt <= ZERO:
            raise ValidationError("Withdrawal amount must be strictly positive")
        object.__setattr__(self, "amount", amt)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_type": "WITHDRAWAL",
            "event_id": self.event_id,
            "timestamp": format_utc(self.timestamp),
            "correlation_id": self.correlation_id,
            "source": self.source,
            "revision": self.revision,
            "description": self.description,
            "currency": self.currency,
            "amount": str(self.amount),
        }


@dataclass(frozen=True)
class FeeEvent(BaseEvent):
    currency: str = "GBP"
    amount: Decimal = ZERO

    def __post_init__(self) -> None:
        self._validate_base()
        object.__setattr__(self, "currency", normalize_currency(self.currency))
        amt = to_decimal(self.amount, "amount")
        if amt <= ZERO:
            raise ValidationError("Fee amount must be strictly positive")
        object.__setattr__(self, "amount", amt)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_type": "FEE",
            "event_id": self.event_id,
            "timestamp": format_utc(self.timestamp),
            "correlation_id": self.correlation_id,
            "source": self.source,
            "revision": self.revision,
            "description": self.description,
            "currency": self.currency,
            "amount": str(self.amount),
        }


@dataclass(frozen=True)
class TradeEvent(BaseEvent):
    instrument_id: str = ""
    side: TradeSide = TradeSide.BUY
    quantity: Decimal = ZERO
    price: Decimal = ZERO
    currency: str = "GBP"
    fee_amount: Decimal = ZERO
    settlement_date: Optional[datetime] = None

    def __post_init__(self) -> None:
        self._validate_base()
        sym = self.instrument_id.strip().upper()
        if not sym:
            raise ValidationError("Trade instrument_id must be non-empty")
        object.__setattr__(self, "instrument_id", sym)

        side_val = self.side if isinstance(self.side, TradeSide) else TradeSide(str(self.side).upper())
        object.__setattr__(self, "side", side_val)

        qty = to_decimal(self.quantity, "quantity")
        px = to_decimal(self.price, "price")
        fee = to_decimal(self.fee_amount, "fee_amount")
        if qty <= ZERO:
            raise ValidationError("Trade quantity must be strictly positive")
        if px <= ZERO:
            raise ValidationError("Trade price must be strictly positive")
        if fee < ZERO:
            raise ValidationError("Trade fee_amount must be non-negative")
        object.__setattr__(self, "quantity", qty)
        object.__setattr__(self, "price", px)
        object.__setattr__(self, "fee_amount", fee)
        object.__setattr__(self, "currency", normalize_currency(self.currency))

        settle_dt = (
            self.timestamp
            if self.settlement_date is None
            else parse_utc_timestamp(self.settlement_date, "settlement_date")
        )
        if settle_dt < self.timestamp:
            raise ValidationError("settlement_date cannot precede trade timestamp")
        object.__setattr__(self, "settlement_date", settle_dt)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_type": "TRADE",
            "event_id": self.event_id,
            "timestamp": format_utc(self.timestamp),
            "settlement_date": format_utc(self.settlement_date or self.timestamp),
            "correlation_id": self.correlation_id,
            "source": self.source,
            "revision": self.revision,
            "description": self.description,
            "instrument_id": self.instrument_id,
            "side": self.side.value,
            "quantity": str(self.quantity),
            "price": str(self.price),
            "currency": self.currency,
            "fee_amount": str(self.fee_amount),
        }


@dataclass(frozen=True)
class FxConversionEvent(BaseEvent):
    sell_currency: str = "GBP"
    sell_amount: Decimal = ZERO
    buy_currency: str = "USD"
    buy_amount: Decimal = ZERO
    fee_currency: Optional[str] = None
    fee_amount: Decimal = ZERO

    def __post_init__(self) -> None:
        self._validate_base()
        sell_ccy = normalize_currency(self.sell_currency)
        buy_ccy = normalize_currency(self.buy_currency)
        if sell_ccy == buy_ccy:
            raise ValidationError("FX conversion sell_currency and buy_currency must differ")
        object.__setattr__(self, "sell_currency", sell_ccy)
        object.__setattr__(self, "buy_currency", buy_ccy)

        s_amt = to_decimal(self.sell_amount, "sell_amount")
        b_amt = to_decimal(self.buy_amount, "buy_amount")
        f_amt = to_decimal(self.fee_amount, "fee_amount")
        if s_amt <= ZERO or b_amt <= ZERO:
            raise ValidationError("FX sell_amount and buy_amount must be strictly positive")
        if f_amt < ZERO:
            raise ValidationError("FX fee_amount must be non-negative")
        object.__setattr__(self, "sell_amount", s_amt)
        object.__setattr__(self, "buy_amount", b_amt)
        object.__setattr__(self, "fee_amount", f_amt)

        f_ccy = normalize_currency(self.fee_currency) if self.fee_currency else sell_ccy
        object.__setattr__(self, "fee_currency", f_ccy)

    @property
    def execution_rate(self) -> Decimal:
        """Units of buy_currency received per 1 unit of sell_currency."""
        return self.buy_amount / self.sell_amount

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_type": "FX_CONVERSION",
            "event_id": self.event_id,
            "timestamp": format_utc(self.timestamp),
            "correlation_id": self.correlation_id,
            "source": self.source,
            "revision": self.revision,
            "description": self.description,
            "sell_currency": self.sell_currency,
            "sell_amount": str(self.sell_amount),
            "buy_currency": self.buy_currency,
            "buy_amount": str(self.buy_amount),
            "fee_currency": self.fee_currency,
            "fee_amount": str(self.fee_amount),
        }


@dataclass(frozen=True)
class DividendEvent(BaseEvent):
    instrument_id: str = ""
    currency: str = "GBP"
    gross_amount: Decimal = ZERO
    withholding_tax: Decimal = ZERO
    pay_date: Optional[datetime] = None

    def __post_init__(self) -> None:
        self._validate_base()
        sym = self.instrument_id.strip().upper()
        if not sym:
            raise ValidationError("Dividend instrument_id must be non-empty")
        object.__setattr__(self, "instrument_id", sym)
        object.__setattr__(self, "currency", normalize_currency(self.currency))

        gross = to_decimal(self.gross_amount, "gross_amount")
        wht = to_decimal(self.withholding_tax, "withholding_tax")
        if gross <= ZERO:
            raise ValidationError("Dividend gross_amount must be strictly positive")
        if wht < ZERO or wht > gross:
            raise ValidationError("Dividend withholding_tax must be in [0, gross_amount]")
        object.__setattr__(self, "gross_amount", gross)
        object.__setattr__(self, "withholding_tax", wht)

        pay_dt = (
            self.timestamp
            if self.pay_date is None
            else parse_utc_timestamp(self.pay_date, "pay_date")
        )
        if pay_dt < self.timestamp:
            raise ValidationError("Dividend pay_date cannot precede ex-date/event timestamp")
        object.__setattr__(self, "pay_date", pay_dt)

    @property
    def net_amount(self) -> Decimal:
        return self.gross_amount - self.withholding_tax

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_type": "DIVIDEND",
            "event_id": self.event_id,
            "timestamp": format_utc(self.timestamp),
            "pay_date": format_utc(self.pay_date or self.timestamp),
            "correlation_id": self.correlation_id,
            "source": self.source,
            "revision": self.revision,
            "description": self.description,
            "instrument_id": self.instrument_id,
            "currency": self.currency,
            "gross_amount": str(self.gross_amount),
            "withholding_tax": str(self.withholding_tax),
        }


@dataclass(frozen=True)
class StockSplitEvent(BaseEvent):
    instrument_id: str = ""
    numerator: Decimal = Decimal("1")
    denominator: Decimal = Decimal("1")
    cash_in_lieu: Decimal = ZERO
    currency: Optional[str] = None

    def __post_init__(self) -> None:
        self._validate_base()
        sym = self.instrument_id.strip().upper()
        if not sym:
            raise ValidationError("StockSplit instrument_id must be non-empty")
        object.__setattr__(self, "instrument_id", sym)

        num = to_decimal(self.numerator, "numerator")
        den = to_decimal(self.denominator, "denominator")
        cil = to_decimal(self.cash_in_lieu, "cash_in_lieu")
        if num <= ZERO or den <= ZERO:
            raise ValidationError("StockSplit numerator and denominator must be > 0")
        if cil < ZERO:
            raise ValidationError("StockSplit cash_in_lieu must be non-negative")
        object.__setattr__(self, "numerator", num)
        object.__setattr__(self, "denominator", den)
        object.__setattr__(self, "cash_in_lieu", cil)
        if self.currency is not None:
            object.__setattr__(self, "currency", normalize_currency(self.currency))

    @property
    def ratio(self) -> Decimal:
        return self.numerator / self.denominator

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_type": "STOCK_SPLIT",
            "event_id": self.event_id,
            "timestamp": format_utc(self.timestamp),
            "correlation_id": self.correlation_id,
            "source": self.source,
            "revision": self.revision,
            "description": self.description,
            "instrument_id": self.instrument_id,
            "numerator": str(self.numerator),
            "denominator": str(self.denominator),
            "cash_in_lieu": str(self.cash_in_lieu),
            "currency": self.currency,
        }


LedgerEvent = Union[
    DepositEvent,
    WithdrawalEvent,
    FeeEvent,
    TradeEvent,
    FxConversionEvent,
    DividendEvent,
    StockSplitEvent,
]


def event_from_dict(data: Mapping[str, Any]) -> LedgerEvent:
    """Deserialize a raw dictionary into a validated immutable LedgerEvent."""
    if "event_type" not in data:
        raise ValidationError("Missing required field 'event_type'")
    etype = str(data["event_type"]).strip().upper()
    common = {
        "event_id": str(data["event_id"]),
        "timestamp": parse_utc_timestamp(data["timestamp"]),
        "correlation_id": str(data.get("correlation_id", "")),
        "source": str(data.get("source", "LOCAL_FIXTURE")),
        "revision": int(data.get("revision", 1)),
        "description": str(data.get("description", "")),
    }

    if etype == "DEPOSIT":
        return DepositEvent(
            currency=str(data["currency"]),
            amount=to_decimal(data["amount"], "amount"),
            **common,
        )
    if etype == "WITHDRAWAL":
        return WithdrawalEvent(
            currency=str(data["currency"]),
            amount=to_decimal(data["amount"], "amount"),
            **common,
        )
    if etype == "FEE":
        return FeeEvent(
            currency=str(data["currency"]),
            amount=to_decimal(data["amount"], "amount"),
            **common,
        )
    if etype == "TRADE":
        settle = data.get("settlement_date")
        return TradeEvent(
            instrument_id=str(data["instrument_id"]),
            side=TradeSide(str(data["side"]).upper()),
            quantity=to_decimal(data["quantity"], "quantity"),
            price=to_decimal(data["price"], "price"),
            currency=str(data["currency"]),
            fee_amount=to_decimal(data.get("fee_amount", "0"), "fee_amount"),
            settlement_date=parse_utc_timestamp(settle, "settlement_date") if settle else None,
            **common,
        )
    if etype == "FX_CONVERSION":
        return FxConversionEvent(
            sell_currency=str(data["sell_currency"]),
            sell_amount=to_decimal(data["sell_amount"], "sell_amount"),
            buy_currency=str(data["buy_currency"]),
            buy_amount=to_decimal(data["buy_amount"], "buy_amount"),
            fee_currency=data.get("fee_currency"),
            fee_amount=to_decimal(data.get("fee_amount", "0"), "fee_amount"),
            **common,
        )
    if etype == "DIVIDEND":
        pay = data.get("pay_date")
        return DividendEvent(
            instrument_id=str(data["instrument_id"]),
            currency=str(data["currency"]),
            gross_amount=to_decimal(data["gross_amount"], "gross_amount"),
            withholding_tax=to_decimal(data.get("withholding_tax", "0"), "withholding_tax"),
            pay_date=parse_utc_timestamp(pay, "pay_date") if pay else None,
            **common,
        )
    if etype == "STOCK_SPLIT":
        return StockSplitEvent(
            instrument_id=str(data["instrument_id"]),
            numerator=to_decimal(data["numerator"], "numerator"),
            denominator=to_decimal(data["denominator"], "denominator"),
            cash_in_lieu=to_decimal(data.get("cash_in_lieu", "0"), "cash_in_lieu"),
            currency=data.get("currency"),
            **common,
        )

    raise ValidationError(f"Unsupported event_type: {etype!r}")


@dataclass(frozen=True)
class TrialBalanceLine:
    """Single row in a per-currency trial balance."""

    account: str
    currency: str
    total_debits: Decimal
    total_credits: Decimal
    normal_balance: Decimal  # DR - CR for ASSET/EXPENSE/CLEARING; CR - DR for LIABILITY/EQUITY/INCOME
