"""As-of market price store with strict staleness and currency checks."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from portfolio_engine.errors import MissingPriceError, StalePriceError, ValidationError
from portfolio_engine.money import (
    ZERO,
    format_utc,
    normalize_currency,
    parse_utc_timestamp,
    to_decimal,
)


@dataclass(frozen=True)
class PriceQuote:
    """Immutable market valuation price for an instrument at an as-of UTC timestamp."""

    instrument_id: str
    currency: str
    price: Decimal
    as_of: datetime
    source: str = "SYNTHETIC_PRICE"
    revision: str = "1"
    licence: str = "CC0-1.0"

    def __post_init__(self) -> None:
        sym = self.instrument_id.strip().upper()
        if not sym:
            raise ValidationError("PriceQuote instrument_id must be non-empty")
        px = to_decimal(self.price, "price")
        if px <= ZERO:
            raise ValidationError(f"Price must be strictly positive, got {px}")
        object.__setattr__(self, "instrument_id", sym)
        object.__setattr__(self, "currency", normalize_currency(self.currency))
        object.__setattr__(self, "price", px)
        object.__setattr__(self, "as_of", parse_utc_timestamp(self.as_of, "as_of"))

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], default_licence: str = "CC0-1.0") -> "PriceQuote":
        return cls(
            instrument_id=str(data["instrument_id"]),
            currency=str(data["currency"]),
            price=to_decimal(data["price"], "price"),
            as_of=parse_utc_timestamp(data["as_of"], "as_of"),
            source=str(data.get("source", "SYNTHETIC_PRICE")),
            revision=str(data.get("revision", "1")),
            licence=str(data.get("licence", default_licence)),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "instrument_id": self.instrument_id,
            "currency": self.currency,
            "price": str(self.price),
            "as_of": format_utc(self.as_of),
            "source": self.source,
            "revision": self.revision,
            "licence": self.licence,
        }


class MarketPriceStore:
    """In-memory as-of market price repository enforcing freshness and currency alignment."""

    def __init__(
        self,
        quotes: Iterable[PriceQuote] = (),
        max_staleness_hours: int = 72,
    ) -> None:
        self._quotes: List[PriceQuote] = []
        self._max_staleness = timedelta(hours=max_staleness_hours)
        for q in quotes:
            self.add_quote(q)

    def add_quote(self, quote: PriceQuote) -> None:
        self._quotes.append(quote)

    def add_quotes(self, quotes: Iterable[PriceQuote]) -> None:
        for q in quotes:
            self.add_quote(q)

    @property
    def quotes(self) -> Tuple[PriceQuote, ...]:
        return tuple(self._quotes)

    def get_price(
        self,
        instrument_id: str,
        expected_currency: str,
        as_of: datetime,
        max_staleness_hours: Optional[int] = None,
    ) -> PriceQuote:
        """Return latest valid price <= as_of for instrument_id; fails closed if missing or stale."""
        sym = instrument_id.strip().upper()
        ccy = normalize_currency(expected_currency)
        cutoff = parse_utc_timestamp(as_of, "as_of")
        staleness_limit = (
            self._max_staleness
            if max_staleness_hours is None
            else timedelta(hours=max_staleness_hours)
        )

        candidates = [
            q
            for q in self._quotes
            if q.instrument_id == sym and q.currency == ccy and q.as_of <= cutoff
        ]
        if not candidates:
            raise MissingPriceError(
                f"No as-of market price for {sym} ({ccy}) at {format_utc(cutoff)}"
            )

        candidates.sort(key=lambda q: (q.as_of, q.revision))
        latest = candidates[-1]
        age = cutoff - latest.as_of
        if age > staleness_limit:
            raise StalePriceError(
                f"Market price for {sym} ({ccy}) as of {format_utc(cutoff)} is stale: "
                f"age={age.total_seconds() / 3600:.2f}h > limit={staleness_limit.total_seconds() / 3600:.2f}h"
            )
        return latest
