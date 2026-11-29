"""Quote provider abstraction and deterministic local FixtureQuoteProvider.

Trading 212's beta API does not expose a streaming market-data quote feed, so this
engine separates market quotes behind a `QuoteProvider` protocol and supplies a
fixture-backed provider with strict staleness enforcement.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Callable, Dict, List, Optional, Protocol

from t212_engine.domain import Quote, parse_utc_timestamp, to_decimal
from t212_engine.errors import StaleDataError, ValidationError


class QuoteProvider(Protocol):
    """Protocol for obtaining latest quotes with freshness verification."""

    def get_quote(self, ticker: str, *, max_age_seconds: Optional[int] = None) -> Quote: ...

    def list_quotes(self) -> List[Quote]: ...


class FixtureQuoteProvider:
    """Deterministic quote provider loaded from local JSON fixtures."""

    def __init__(
        self,
        quotes_path: Path,
        *,
        default_max_age_seconds: int = 60,
        now_utc: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self.quotes_path = quotes_path
        self.default_max_age_seconds = default_max_age_seconds
        self._now_utc = now_utc or (lambda: datetime.now(timezone.utc))
        self._quotes: Dict[str, Quote] = {}
        self.as_of: Optional[datetime] = None
        self.reload()

    def reload(self) -> None:
        raw = json.loads(self.quotes_path.read_text(encoding="utf-8"))
        self.as_of = parse_utc_timestamp(raw["as_of"]) if raw.get("as_of") else None
        self._quotes = {}
        for item in raw.get("quotes", []):
            quote = Quote(
                ticker=str(item["ticker"]),
                currency=str(item["currency"]).upper(),
                bid=to_decimal(item["bid"], field_name="bid"),
                ask=to_decimal(item["ask"], field_name="ask"),
                last=to_decimal(item["last"], field_name="last"),
                timestamp=parse_utc_timestamp(str(item["timestamp"])),
            )
            self._quotes[quote.ticker] = quote

    def update_quote(
        self,
        ticker: str,
        *,
        bid: Decimal,
        ask: Decimal,
        last: Decimal,
        timestamp: Optional[datetime] = None,
    ) -> Quote:
        existing = self._quotes.get(ticker)
        currency = existing.currency if existing else "GBP"
        ts = timestamp or self._now_utc()
        updated = Quote(
            ticker=ticker,
            currency=currency,
            bid=bid,
            ask=ask,
            last=last,
            timestamp=ts,
        )
        self._quotes[ticker] = updated
        return updated

    def refresh_timestamps(self, now: Optional[datetime] = None) -> None:
        """Stamp all fixture quotes with `now` for clean local demo execution."""
        stamp = now or self._now_utc()
        self.as_of = stamp
        self._quotes = {
            ticker: Quote(
                ticker=q.ticker,
                currency=q.currency,
                bid=q.bid,
                ask=q.ask,
                last=q.last,
                timestamp=stamp,
            )
            for ticker, q in self._quotes.items()
        }

    def mark_stale(self, ticker: str, *, age_seconds: int) -> None:
        """Backdate a quote timestamp to test stale-data rejection paths."""
        q = self._quotes.get(ticker)
        if q is None:
            raise ValidationError(f"Unknown quote ticker: {ticker}")
        old_ts = self._now_utc() - timedelta(seconds=age_seconds)
        self._quotes[ticker] = Quote(
            ticker=q.ticker,
            currency=q.currency,
            bid=q.bid,
            ask=q.ask,
            last=q.last,
            timestamp=old_ts,
        )

    def get_quote(self, ticker: str, *, max_age_seconds: Optional[int] = None) -> Quote:
        quote = self._quotes.get(ticker)
        if quote is None:
            raise ValidationError(f"No fixture quote available for ticker {ticker!r}.")

        limit = self.default_max_age_seconds if max_age_seconds is None else max_age_seconds
        age = (self._now_utc() - quote.timestamp).total_seconds()
        if age > limit:
            raise StaleDataError(
                f"Quote for {ticker} is stale ({age:.1f}s old, max allowed {limit}s)."
            )
        return quote

    def list_quotes(self) -> List[Quote]:
        return list(self._quotes.values())
