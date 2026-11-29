"""Exact Decimal GBX/GBP currency normalization and valuation helpers.

On the London Stock Exchange (XLON / AIMX), most ordinary shares quote in GBX
(pence sterling, 1/100 of GBP), whereas ETFs, investment trusts, and certain
securities quote directly in GBP (pounds sterling). Mixing these causes 100x
errors in market capitalization and traded value. All domain pricing is
normalized to exact GBP Decimal with documented rounding semantics.
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

from uk_equity_scanner.domain.models import ScannerConfig

GBX_DIVISOR = Decimal("100")


class CurrencyNormalizationError(ValueError):
    """Raised when an unsupported or invalid currency/price is supplied."""


def normalize_to_gbp(
    amount: Decimal,
    currency: str,
    *,
    quantize_to: Decimal = Decimal("0.0001"),
    rounding: str = ROUND_HALF_UP,
    allow_zero: bool = False,
) -> Decimal:
    """Convert an exact Decimal price from GBX or GBP into GBP.

    Args:
        amount: Native exchange price as Decimal.
        currency: Exchange currency code ("GBX" or "GBP").
        quantize_to: Decimal quantization grid (default 0.0001 GBP = 0.01p).
        rounding: Decimal rounding mode (default ROUND_HALF_UP).
        allow_zero: Whether zero values are accepted (False for equity prices).

    Returns:
        Exact Decimal normalized into GBP.
    """
    if not isinstance(amount, Decimal) or not amount.is_finite():
        raise CurrencyNormalizationError(f"Price must be a finite Decimal, got {amount!r}")
    if allow_zero:
        if amount < Decimal("0"):
            raise CurrencyNormalizationError(f"Negative amount rejected: {amount}")
    else:
        if amount <= Decimal("0"):
            raise CurrencyNormalizationError(f"Non-positive price rejected: {amount}")

    ccy = currency.strip().upper()
    if ccy == "GBX":
        gbp = amount / GBX_DIVISOR
    elif ccy == "GBP":
        gbp = amount
    else:
        raise CurrencyNormalizationError(
            f"Unsupported exchange currency {currency!r}; expected 'GBX' or 'GBP'"
        )
    return gbp.quantize(quantize_to, rounding=rounding)


def compute_market_cap_gbp(
    price_native: Decimal,
    currency: str,
    shares_outstanding: int,
    config: Optional[ScannerConfig] = None,
) -> Decimal:
    """Compute exact market capitalization in GBP from native price and shares."""
    if shares_outstanding <= 0:
        raise CurrencyNormalizationError(
            f"shares_outstanding must be positive, got {shares_outstanding}"
        )
    cfg = config or ScannerConfig()
    price_gbp = normalize_to_gbp(
        price_native,
        currency,
        quantize_to=cfg.price_gbp_places,
        rounding=cfg.rounding_mode,
    )
    market_cap = price_gbp * Decimal(shares_outstanding)
    return market_cap.quantize(cfg.money_gbp_places, rounding=cfg.rounding_mode)


def compute_notional_gbp(
    price_native: Decimal,
    currency: str,
    volume: int,
    config: Optional[ScannerConfig] = None,
) -> Decimal:
    """Compute exact traded value in GBP from native price and share volume."""
    if volume < 0:
        raise CurrencyNormalizationError(f"Volume cannot be negative, got {volume}")
    cfg = config or ScannerConfig()
    price_gbp = normalize_to_gbp(
        price_native,
        currency,
        quantize_to=cfg.price_gbp_places,
        rounding=cfg.rounding_mode,
    )
    notional = price_gbp * Decimal(volume)
    return notional.quantize(cfg.money_gbp_places, rounding=cfg.rounding_mode)
