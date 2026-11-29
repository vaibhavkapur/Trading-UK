"""Exact Decimal money, quantity, price, currency, and FX conversion contracts.

All monetary values forbid binary floating-point inputs (`float`) to prevent representation drift.
Rounding policy:
- Money amounts use banker's rounding (`ROUND_HALF_EVEN`) at currency minor-unit precision
  (2 decimal places for GBP/USD/EUR/CHF, 0 for JPY, 2 for GBX pence quotes).
- `GBX` (pence sterling) converts exactly to `GBP` by dividing by `Decimal("100")`.
- Prices and quantities are validated against instrument `tick_size` and `lot_size`.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
from enum import Enum
from typing import Dict, Union

from .exceptions import InvalidDecimalError

DecimalLike = Union[Decimal, int, str]


class CurrencyCode(str, Enum):
    GBP = "GBP"
    GBX = "GBX"  # Minor-unit pence sterling (100 GBX == 1.00 GBP)
    USD = "USD"
    EUR = "EUR"
    CHF = "CHF"
    JPY = "JPY"

    @property
    def decimal_places(self) -> int:
        if self is CurrencyCode.JPY:
            return 0
        return 2

    @property
    def is_minor_unit(self) -> bool:
        return self is CurrencyCode.GBX

    def settlement_currency(self) -> "CurrencyCode":
        if self is CurrencyCode.GBX:
            return CurrencyCode.GBP
        return self


def to_decimal(value: DecimalLike, *, field_name: str = "value") -> Decimal:
    """Strictly parse Decimal from Decimal, int, or str; explicitly reject float/bool."""
    if isinstance(value, bool):
        raise InvalidDecimalError(f"{field_name} cannot be a boolean: {value!r}")
    if isinstance(value, float):
        raise InvalidDecimalError(
            f"{field_name} must be Decimal, int, or numeric string — float is forbidden: {value!r}"
        )
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, (int, str)):
        try:
            result = Decimal(str(value).strip())
        except (InvalidOperation, ValueError) as exc:
            raise InvalidDecimalError(f"Invalid decimal for {field_name}: {value!r}") from exc
    else:
        raise InvalidDecimalError(
            f"Unsupported type {type(value).__name__} for {field_name}; expected Decimal/int/str."
        )
    if not result.is_finite():
        raise InvalidDecimalError(f"{field_name} must be finite, got {value!r}")
    return result


def quantize_currency(amount: Decimal, currency: CurrencyCode) -> Decimal:
    """Round an exact Decimal amount to the currency's canonical precision via ROUND_HALF_EVEN."""
    places = currency.decimal_places
    quantum = Decimal("1") if places == 0 else Decimal("1").scaleb(-places)
    return amount.quantize(quantum, rounding=ROUND_HALF_EVEN)


@dataclass(frozen=True)
class Money:
    """Immutable exact monetary amount bound to an explicit currency code."""

    amount: Decimal
    currency: CurrencyCode

    def __post_init__(self) -> None:
        dec = to_decimal(self.amount, field_name="money.amount")
        curr = self.currency if isinstance(self.currency, CurrencyCode) else CurrencyCode(str(self.currency))
        object.__setattr__(self, "amount", quantize_currency(dec, curr))
        object.__setattr__(self, "currency", curr)

    @classmethod
    def of(cls, amount: DecimalLike, currency: Union[CurrencyCode, str]) -> "Money":
        curr = currency if isinstance(currency, CurrencyCode) else CurrencyCode(str(currency).upper())
        return cls(amount=to_decimal(amount, field_name="amount"), currency=curr)

    def to_major_unit(self) -> "Money":
        """Convert GBX pence to GBP pounds; return unchanged for major-unit currencies."""
        if self.currency is CurrencyCode.GBX:
            return Money(amount=self.amount / Decimal("100"), currency=CurrencyCode.GBP)
        return self

    def __add__(self, other: "Money") -> "Money":
        if self.currency != other.currency:
            raise InvalidDecimalError(
                f"Cannot add money of different currencies: {self.currency.value} vs {other.currency.value}"
            )
        return Money(amount=self.amount + other.amount, currency=self.currency)

    def __sub__(self, other: "Money") -> "Money":
        if self.currency != other.currency:
            raise InvalidDecimalError(
                f"Cannot subtract money of different currencies: {self.currency.value} vs {other.currency.value}"
            )
        return Money(amount=self.amount - other.amount, currency=self.currency)

    def __neg__(self) -> "Money":
        return Money(amount=-self.amount, currency=self.currency)

    def to_dict(self) -> Dict[str, str]:
        return {"amount": format(self.amount, "f"), "currency": self.currency.value}


@dataclass(frozen=True)
class Quantity:
    """Positive or signed exact Decimal quantity with optional lot-increment validation."""

    value: Decimal

    def __post_init__(self) -> None:
        dec = to_decimal(self.value, field_name="quantity")
        object.__setattr__(self, "value", dec)

    @classmethod
    def positive(cls, value: DecimalLike, *, field_name: str = "quantity") -> "Quantity":
        dec = to_decimal(value, field_name=field_name)
        if dec <= Decimal("0"):
            raise InvalidDecimalError(f"{field_name} must be strictly positive, got {dec}")
        return cls(value=dec)

    @property
    def is_fractional(self) -> bool:
        return self.value != self.value.to_integral_value()

    def is_multiple_of(self, step: Decimal) -> bool:
        if step <= Decimal("0"):
            raise InvalidDecimalError(f"Step must be positive, got {step}")
        remainder = self.value % step
        return remainder == Decimal("0")


@dataclass(frozen=True)
class Price:
    """Exact execution or quote price with currency (including GBX pence)."""

    value: Decimal
    currency: CurrencyCode

    def __post_init__(self) -> None:
        dec = to_decimal(self.value, field_name="price")
        if dec <= Decimal("0"):
            raise InvalidDecimalError(f"Price must be strictly positive, got {dec}")
        curr = self.currency if isinstance(self.currency, CurrencyCode) else CurrencyCode(str(self.currency))
        object.__setattr__(self, "value", dec)
        object.__setattr__(self, "currency", curr)

    def to_settlement_price(self) -> "Price":
        """Convert GBX pence price to GBP major-unit price without premature 2dp truncation."""
        if self.currency is CurrencyCode.GBX:
            return Price(value=self.value / Decimal("100"), currency=CurrencyCode.GBP)
        return self

    def is_on_tick(self, tick_size: Decimal) -> bool:
        if tick_size <= Decimal("0"):
            raise InvalidDecimalError(f"tick_size must be positive, got {tick_size}")
        return (self.value % tick_size) == Decimal("0")

    def to_dict(self) -> Dict[str, str]:
        return {"value": format(self.value, "f"), "currency": self.currency.value}


class FxRateTable:
    """Deterministic FX conversion table converting balances and exposures into base currency (GBP)."""

    def __init__(
        self,
        rates_to_gbp: Dict[CurrencyCode, Decimal],
        *,
        as_of_utc: str,
        base_currency: CurrencyCode = CurrencyCode.GBP,
    ) -> None:
        self.base_currency = base_currency
        self.as_of_utc = as_of_utc
        self._rates: Dict[CurrencyCode, Decimal] = {}
        for k, v in rates_to_gbp.items():
            curr = k if isinstance(k, CurrencyCode) else CurrencyCode(str(k).upper())
            self._rates[curr] = to_decimal(v, field_name=f"fx_rate[{curr.value}]")
        if CurrencyCode.GBP not in self._rates:
            self._rates[CurrencyCode.GBP] = Decimal("1.000000")
        if CurrencyCode.GBX not in self._rates:
            self._rates[CurrencyCode.GBX] = Decimal("0.010000")

    def rate_to_gbp(self, currency: CurrencyCode) -> Decimal:
        if currency not in self._rates:
            raise InvalidDecimalError(f"No FX rate available for currency {currency.value} -> GBP")
        return self._rates[currency]

    def convert_to_gbp(self, amount: Decimal, currency: CurrencyCode) -> Money:
        rate = self.rate_to_gbp(currency)
        return Money(amount=amount * rate, currency=CurrencyCode.GBP)

    def convert_money_to_gbp(self, money: Money) -> Money:
        return self.convert_to_gbp(money.amount, money.currency)

    def to_dict(self) -> Dict[str, object]:
        return {
            "base_currency": self.base_currency.value,
            "as_of_utc": self.as_of_utc,
            "rates_to_gbp": {c.value: format(r, "f") for c, r in self._rates.items()},
        }
