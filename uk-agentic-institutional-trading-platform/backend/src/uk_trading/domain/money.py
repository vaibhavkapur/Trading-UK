"""Exact decimal helpers: GBX/GBP units, rounding and decimal parsing.

Accounting arithmetic uses ``Decimal`` only. Floats are rejected at the
boundary so an analytics float can never silently enter the ledger.
"""

from __future__ import annotations

from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from uk_trading.domain.errors import ValidationFailure

PENCE_PER_POUND = Decimal("100")
CENT = Decimal("0.01")

# Minor-unit quote conventions. Units are declared on the instrument, never
# inferred from a symbol.
MINOR_UNITS = {"GBX": ("GBP", PENCE_PER_POUND)}


def to_decimal(value: Any, *, field: str = "value") -> Decimal:
    """Parse a decimal from ``str``/``int``/``Decimal``; floats are rejected."""
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, bool):
        raise ValidationFailure(f"{field}: boolean is not a decimal")
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, str):
        try:
            result = Decimal(value)
        except InvalidOperation as exc:
            raise ValidationFailure(f"{field}: {value!r} is not a decimal string") from exc
    else:
        raise ValidationFailure(
            f"{field}: {type(value).__name__} is not accepted; use a decimal string",
        )
    if not result.is_finite():
        raise ValidationFailure(f"{field}: non-finite decimal")
    return result


def dec_str(value: Decimal) -> str:
    """Canonical decimal string (no exponent, no trailing zeros, no ``-0``)."""
    if value == 0:
        return "0"
    text = format(value.normalize(), "f")
    return text


def major_currency(unit: str) -> str:
    """Settlement currency for a quote unit (``GBX`` -> ``GBP``)."""
    return MINOR_UNITS[unit][0] if unit in MINOR_UNITS else unit


def to_major(amount: Decimal, unit: str) -> Decimal:
    """Convert an amount quoted in ``unit`` into its major currency exactly."""
    if unit in MINOR_UNITS:
        return amount / MINOR_UNITS[unit][1]
    return amount


def to_quote_unit(amount_major: Decimal, unit: str) -> Decimal:
    if unit in MINOR_UNITS:
        return amount_major * MINOR_UNITS[unit][1]
    return amount_major


def round_money(amount: Decimal, places: Decimal = CENT) -> Decimal:
    """Round a cash amount to the settlement precision (half-up, as cash is paid)."""
    return amount.quantize(places, rounding=ROUND_HALF_UP)


def round_half_even(amount: Decimal, places: Decimal) -> Decimal:
    return amount.quantize(places, rounding=ROUND_HALF_EVEN)


def notional_in_settlement(quantity: Decimal, price: Decimal, quote_unit: str, multiplier: Decimal) -> Decimal:
    """Cash notional in the settlement currency for ``quantity`` at ``price``.

    ``price`` is expressed in ``quote_unit`` (for example pence for LSE
    equities); the result is in the major settlement currency, unrounded.
    """
    return to_major(quantity * price * multiplier, quote_unit)


def is_tick_aligned(price: Decimal, tick: Decimal) -> bool:
    if tick <= 0:
        raise ValidationFailure("tick size must be positive")
    return (price % tick) == 0


def is_lot_aligned(quantity: Decimal, lot: Decimal) -> bool:
    if lot <= 0:
        raise ValidationFailure("lot size must be positive")
    return (quantity % lot) == 0
