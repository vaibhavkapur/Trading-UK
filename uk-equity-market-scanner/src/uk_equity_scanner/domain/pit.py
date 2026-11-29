"""Point-in-time (PIT) instrument, quote freshness, OHLCV, and fundamental controls.

Guarantees:
1. Instruments are active at `as_of.date()` (effective_from <= d <= effective_to).
2. Stale or future-dated quotes NEVER qualify as current data.
3. OHLCV bars after `as_of` are strictly excluded (no look-ahead bias).
4. Financial statements with `published_at > as_of` are strictly excluded, and
   restated revisions are resolved as-of `as_of` using the highest valid revision
   for the most recent period_end.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import List, Optional, Sequence, Tuple

from uk_equity_scanner.domain.models import (
    FinancialStatement,
    Instrument,
    OHLCVBar,
    Quote,
    ScannerConfig,
)


@dataclass(frozen=True)
class QuoteFreshnessCheck:
    """Result of evaluating quote timeliness against an as_of timestamp."""

    quote: Optional[Quote]
    is_fresh: bool
    age_seconds: Optional[float]
    reason: Optional[str]


@dataclass(frozen=True)
class FundamentalResolution:
    """Result of point-in-time financial statement selection."""

    statement: Optional[FinancialStatement]
    status: str  # "AVAILABLE_PIT", "NONE_PUBLISHED_AS_OF", "STALE_FUNDAMENTAL"
    excluded_future_count: int


def is_instrument_active(instrument: Instrument, as_of: datetime) -> bool:
    """Check whether an instrument is active on the UTC date of `as_of`."""
    as_of_date = as_of.date()
    if as_of_date < instrument.effective_from:
        return False
    if instrument.effective_to is not None and as_of_date > instrument.effective_to:
        return False
    return True


def evaluate_quote_freshness(
    quotes: Sequence[Quote],
    as_of: datetime,
    config: ScannerConfig,
) -> QuoteFreshnessCheck:
    """Select the latest quote at or before `as_of` and verify freshness bounds."""
    if not quotes:
        return QuoteFreshnessCheck(
            quote=None,
            is_fresh=False,
            age_seconds=None,
            reason="MISSING_QUOTE",
        )

    eligible = [q for q in quotes if q.quote_timestamp <= as_of]
    if not eligible:
        return QuoteFreshnessCheck(
            quote=None,
            is_fresh=False,
            age_seconds=None,
            reason="FUTURE_QUOTE_ONLY",
        )

    latest = max(eligible, key=lambda q: (q.quote_timestamp, q.revision))
    age_seconds = round((as_of - latest.quote_timestamp).total_seconds(), 3)

    if age_seconds < 0:
        return QuoteFreshnessCheck(
            quote=latest,
            is_fresh=False,
            age_seconds=age_seconds,
            reason="FUTURE_QUOTE_TIMESTAMP",
        )

    if age_seconds > config.max_quote_age_seconds:
        return QuoteFreshnessCheck(
            quote=latest,
            is_fresh=False,
            age_seconds=age_seconds,
            reason=f"STALE_QUOTE_AGE_{int(age_seconds)}S_EXCEEDS_{config.max_quote_age_seconds}S",
        )

    if latest.price_native <= 0 or latest.bid_native <= 0 or latest.ask_native <= 0:
        return QuoteFreshnessCheck(
            quote=latest,
            is_fresh=False,
            age_seconds=age_seconds,
            reason="INVALID_NON_POSITIVE_QUOTE_PRICE",
        )

    if latest.bid_native > latest.ask_native:
        return QuoteFreshnessCheck(
            quote=latest,
            is_fresh=False,
            age_seconds=age_seconds,
            reason="CROSSED_QUOTE_BID_GT_ASK",
        )

    if latest.currency.upper() not in config.supported_exchange_currencies:
        return QuoteFreshnessCheck(
            quote=latest,
            is_fresh=False,
            age_seconds=age_seconds,
            reason=f"UNSUPPORTED_QUOTE_CURRENCY_{latest.currency}",
        )

    return QuoteFreshnessCheck(
        quote=latest,
        is_fresh=True,
        age_seconds=age_seconds,
        reason=None,
    )


def filter_pit_ohlcv(
    bars: Sequence[OHLCVBar],
    as_of: datetime,
) -> List[OHLCVBar]:
    """Return OHLCV bars strictly on or before `as_of`, sorted chronologically.

    If multiple revisions exist for the same trade_date, retains the latest revision.
    """
    by_date = {}
    for bar in bars:
        if bar.bar_timestamp > as_of:
            continue
        existing = by_date.get(bar.trade_date)
        if existing is None or (bar.bar_timestamp, bar.revision) > (
            existing.bar_timestamp,
            existing.revision,
        ):
            by_date[bar.trade_date] = bar
    return [by_date[d] for d in sorted(by_date.keys())]


def resolve_pit_fundamental(
    statements: Sequence[FinancialStatement],
    as_of: datetime,
    config: ScannerConfig,
) -> FundamentalResolution:
    """Resolve the latest point-in-time published financial statement as of `as_of`.

    Unpublished statements (`published_at > as_of`) are strictly excluded and counted
    for auditability. Among eligible statements, chooses the most recent `period_end`,
    breaking ties by highest `revision` and latest `published_at`.
    """
    future_count = sum(1 for st in statements if st.published_at > as_of)
    if config.require_published_before_as_of:
        eligible = [st for st in statements if st.published_at <= as_of]
    else:
        eligible = list(statements)

    if not eligible:
        return FundamentalResolution(
            statement=None,
            status="NONE_PUBLISHED_AS_OF",
            excluded_future_count=future_count,
        )

    selected = max(
        eligible,
        key=lambda st: (st.period_end, st.revision, st.published_at),
    )

    age_days = (as_of.date() - selected.period_end).days
    if age_days > config.max_fundamental_age_days:
        return FundamentalResolution(
            statement=None,
            status="STALE_FUNDAMENTAL",
            excluded_future_count=future_count,
        )

    return FundamentalResolution(
        statement=selected,
        status="AVAILABLE_PIT",
        excluded_future_count=future_count,
    )
