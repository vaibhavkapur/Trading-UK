"""IEEE-754 double-precision mathematical utilities for options pricing."""

from __future__ import annotations

import math
from decimal import Decimal, ROUND_HALF_EVEN, ROUND_HALF_UP

INV_SQRT_2PI = 1.0 / math.sqrt(2.0 * math.pi)
INV_SQRT_2 = 1.0 / math.sqrt(2.0)

ROUNDING_MODES = {
    "ROUND_HALF_EVEN": ROUND_HALF_EVEN,
    "ROUND_HALF_UP": ROUND_HALF_UP,
}


def norm_pdf(x: float) -> float:
    """Standard normal probability density function phi(x)."""
    return INV_SQRT_2PI * math.exp(-0.5 * x * x)


def norm_cdf(x: float) -> float:
    """Standard normal cumulative distribution function Phi(x) via math.erfc.

    Uses erfc(-x / sqrt(2)) / 2 to preserve full tail accuracy for large negative x.
    """
    return 0.5 * math.erfc(-x * INV_SQRT_2)


def quantize_money(value: float, decimals: int = 2, rounding_mode: str = "ROUND_HALF_EVEN") -> Decimal:
    """Convert a float price/value into a deterministically rounded Decimal."""
    quant = Decimal("1").scaleb(-decimals)
    mode = ROUNDING_MODES.get(rounding_mode, ROUND_HALF_EVEN)
    return Decimal(str(value)).quantize(quant, rounding=mode)


def quantize_decimal(value: Decimal, decimals: int = 2, rounding_mode: str = "ROUND_HALF_EVEN") -> Decimal:
    """Deterministically round an exact Decimal value."""
    quant = Decimal("1").scaleb(-decimals)
    mode = ROUNDING_MODES.get(rounding_mode, ROUND_HALF_EVEN)
    return value.quantize(quant, rounding=mode)
