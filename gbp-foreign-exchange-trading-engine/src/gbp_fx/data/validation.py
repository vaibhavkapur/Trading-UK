from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import List, Sequence

from gbp_fx.calendar import is_fx_weekend_closed
from gbp_fx.models import FXCandle, QuoteType, ReferenceRate


@dataclass
class ValidationReport:
    """Structured validation results for FX quote datasets."""

    total_rows: int = 0
    missing_rows: int = 0
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    @property
    def is_valid(self) -> bool:
        return len(self.errors) == 0


def validate_candles(candles: Sequence[FXCandle]) -> ValidationReport:
    """Verify OHLC consistency, bid <= ask, strict UTC monotonicity, and session integrity."""
    report = ValidationReport(total_rows=len(candles))
    prev_ts: datetime | None = None

    for c in candles:
        if c.quote_type != QuoteType.EXECUTABLE:
            report.errors.append(
                f"{c.pair} @ {c.timestamp_utc.isoformat()}: non-executable quote_type={c.quote_type.value}"
            )
        if prev_ts is not None and c.timestamp_utc <= prev_ts:
            report.errors.append(
                f"{c.pair}: non-monotonic timestamp {c.timestamp_utc.isoformat()} <= {prev_ts.isoformat()}"
            )
        prev_ts = c.timestamp_utc

        if is_fx_weekend_closed(c.timestamp_utc):
            report.warnings.append(
                f"{c.pair} @ {c.timestamp_utc.isoformat()}: candle timestamp inside FX weekend closure"
            )

        if c.is_missing:
            report.missing_rows += 1
            report.warnings.append(f"{c.pair} @ {c.timestamp_utc.isoformat()}: missing price marker")
            continue

        # Positive prices
        prices = (
            c.bid_open,
            c.bid_high,
            c.bid_low,
            c.bid_close,
            c.ask_open,
            c.ask_high,
            c.ask_low,
            c.ask_close,
        )
        if any(p <= Decimal("0") for p in prices):
            report.errors.append(f"{c.pair} @ {c.timestamp_utc.isoformat()}: non-positive price")
            continue

        # Bid <= Ask at open/high/low/close
        if (
            c.bid_open > c.ask_open
            or c.bid_high > c.ask_high
            or c.bid_low > c.ask_low
            or c.bid_close > c.ask_close
        ):
            report.errors.append(f"{c.pair} @ {c.timestamp_utc.isoformat()}: crossed bid > ask")

        # OHLC bounds
        if not (c.bid_low <= c.bid_open <= c.bid_high and c.bid_low <= c.bid_close <= c.bid_high):
            report.errors.append(f"{c.pair} @ {c.timestamp_utc.isoformat()}: invalid bid OHLC bounds")
        if not (c.ask_low <= c.ask_open <= c.ask_high and c.ask_low <= c.ask_close <= c.ask_high):
            report.errors.append(f"{c.pair} @ {c.timestamp_utc.isoformat()}: invalid ask OHLC bounds")

    return report


def validate_reference_rates(rates: Sequence[ReferenceRate]) -> ValidationReport:
    """Verify indicative/reference rates are positive, UTC-ordered, and explicitly REFERENCE."""
    report = ValidationReport(total_rows=len(rates))
    prev_ts: datetime | None = None
    for r in rates:
        if r.quote_type != QuoteType.REFERENCE:
            report.errors.append(
                f"{r.pair} @ {r.timestamp_utc.isoformat()}: expected REFERENCE quote_type"
            )
        if r.rate <= Decimal("0"):
            report.errors.append(f"{r.pair} @ {r.timestamp_utc.isoformat()}: non-positive reference rate")
        if prev_ts is not None and r.timestamp_utc < prev_ts:
            report.errors.append(f"{r.pair}: non-monotonic reference timestamp")
        prev_ts = r.timestamp_utc
    return report
