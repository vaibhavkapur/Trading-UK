"""As-of FX rate graph with direct, inverse, and multi-hop triangulation and fail-closed checks."""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from portfolio_engine.errors import MissingFxRateError, StaleFxRateError, ValidationError
from portfolio_engine.money import (
    ONE,
    ZERO,
    format_utc,
    normalize_currency,
    parse_utc_timestamp,
    quantize_internal,
    to_decimal,
)


@dataclass(frozen=True)
class FxRateQuote:
    """Immutable FX quote: 1 unit of base_ccy = rate units of quote_ccy."""

    base_ccy: str
    quote_ccy: str
    rate: Decimal
    as_of: datetime
    source: str = "SYNTHETIC_FX"
    revision: str = "1"
    licence: str = "CC0-1.0"

    def __post_init__(self) -> None:
        base = normalize_currency(self.base_ccy)
        quote = normalize_currency(self.quote_ccy)
        if base == quote:
            raise ValidationError("FX quote base_ccy and quote_ccy must differ")
        r = to_decimal(self.rate, "rate")
        if r <= ZERO:
            raise ValidationError(f"FX rate must be strictly positive, got {r}")
        object.__setattr__(self, "base_ccy", base)
        object.__setattr__(self, "quote_ccy", quote)
        object.__setattr__(self, "rate", r)
        object.__setattr__(self, "as_of", parse_utc_timestamp(self.as_of, "as_of"))

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], default_licence: str = "CC0-1.0") -> "FxRateQuote":
        return cls(
            base_ccy=str(data["base_ccy"]),
            quote_ccy=str(data["quote_ccy"]),
            rate=to_decimal(data["rate"], "rate"),
            as_of=parse_utc_timestamp(data["as_of"], "as_of"),
            source=str(data.get("source", "SYNTHETIC_FX")),
            revision=str(data.get("revision", "1")),
            licence=str(data.get("licence", default_licence)),
        )


@dataclass(frozen=True)
class ResolvedFxRate:
    """Audit-ready resolved FX rate from source currency to target currency."""

    from_ccy: str
    to_ccy: str
    rate: Decimal
    as_of: datetime
    path: Tuple[str, ...]
    quote_timestamps: Tuple[datetime, ...]
    sources: Tuple[str, ...]
    revisions: Tuple[str, ...]
    oldest_quote_age_seconds: float

    def to_dict(self) -> Dict[str, Any]:
        return {
            "from_ccy": self.from_ccy,
            "to_ccy": self.to_ccy,
            "rate": str(self.rate),
            "as_of": format_utc(self.as_of),
            "path": list(self.path),
            "quote_timestamps": [format_utc(ts) for ts in self.quote_timestamps],
            "sources": list(self.sources),
            "revisions": list(self.revisions),
            "oldest_quote_age_seconds": round(self.oldest_quote_age_seconds, 3),
        }


class FxRateGraph:
    """As-of FX graph supporting direct, inverse, and shortest-path triangulation."""

    def __init__(
        self,
        quotes: Iterable[FxRateQuote] = (),
        max_staleness_hours: int = 72,
        internal_scale: int = 10,
    ) -> None:
        self._quotes: List[FxRateQuote] = []
        self._max_staleness = timedelta(hours=max_staleness_hours)
        self._internal_scale = internal_scale
        for q in quotes:
            self.add_quote(q)

    def add_quote(self, quote: FxRateQuote) -> None:
        self._quotes.append(quote)

    def add_quotes(self, quotes: Iterable[FxRateQuote]) -> None:
        for q in quotes:
            self.add_quote(q)

    @property
    def quotes(self) -> Tuple[FxRateQuote, ...]:
        return tuple(self._quotes)

    def get_rate(
        self,
        from_ccy: str,
        to_ccy: str,
        as_of: datetime,
        max_staleness_hours: Optional[int] = None,
    ) -> ResolvedFxRate:
        """Resolve 1 unit of from_ccy in to_ccy as of timestamp. Fails closed if missing/stale."""
        src = normalize_currency(from_ccy)
        dst = normalize_currency(to_ccy)
        cutoff = parse_utc_timestamp(as_of, "as_of")

        if src == dst:
            return ResolvedFxRate(
                from_ccy=src,
                to_ccy=dst,
                rate=ONE,
                as_of=cutoff,
                path=(src,),
                quote_timestamps=(cutoff,),
                sources=("IDENTITY",),
                revisions=("0",),
                oldest_quote_age_seconds=0.0,
            )

        staleness_limit = (
            self._max_staleness
            if max_staleness_hours is None
            else timedelta(hours=max_staleness_hours)
        )

        # Keep latest quote <= cutoff per unordered pair (base, quote)
        latest_all: Dict[Tuple[str, str], FxRateQuote] = {}
        latest_fresh: Dict[Tuple[str, str], FxRateQuote] = {}

        for q in self._quotes:
            if q.as_of > cutoff:
                continue
            pair = (q.base_ccy, q.quote_ccy)
            prev = latest_all.get(pair)
            if prev is None or (q.as_of, q.revision) >= (prev.as_of, prev.revision):
                latest_all[pair] = q
            if (cutoff - q.as_of) <= staleness_limit:
                prev_f = latest_fresh.get(pair)
                if prev_f is None or (q.as_of, q.revision) >= (prev_f.as_of, prev_f.revision):
                    latest_fresh[pair] = q

        resolved = self._bfs_resolve(src, dst, cutoff, latest_fresh)
        if resolved is not None:
            return resolved

        # Distinguish stale quotes from completely missing FX paths for clear diagnostics
        stale_resolved = self._bfs_resolve(src, dst, cutoff, latest_all)
        if stale_resolved is not None:
            raise StaleFxRateError(
                f"Only stale FX path available for {src}->{dst} as of {format_utc(cutoff)}: "
                f"oldest quote age={stale_resolved.oldest_quote_age_seconds / 3600:.2f}h "
                f"exceeds limit={staleness_limit.total_seconds() / 3600:.2f}h"
            )

        raise MissingFxRateError(
            f"No as-of FX rate path from {src} to {dst} at {format_utc(cutoff)}; "
            f"NAV valuation blocked (silent zero conversion forbidden)"
        )

    def _bfs_resolve(
        self,
        src: str,
        dst: str,
        cutoff: datetime,
        pair_quotes: Mapping[Tuple[str, str], FxRateQuote],
    ) -> Optional[ResolvedFxRate]:
        # Build deterministic directed adjacency list: node -> [(neighbor, multiplier, quote)]
        adj: Dict[str, List[Tuple[str, Decimal, FxRateQuote]]] = defaultdict(list)
        for (base, quote_ccy), q in sorted(pair_quotes.items()):
            adj[base].append((quote_ccy, q.rate, q))
            adj[quote_ccy].append((base, ONE / q.rate, q))

        # Deterministic tie-breaking: sort neighbors by currency code
        for node in adj:
            adj[node].sort(key=lambda item: item[0])

        queue: deque = deque([(src, ONE, (src,), (), (), ())])
        visited = {src}

        while queue:
            curr, mult, path, timestamps, sources, revisions = queue.popleft()
            for nxt, edge_rate, q in adj.get(curr, ()):
                if nxt in visited:
                    continue
                new_mult = mult * edge_rate
                new_path = path + (nxt,)
                new_ts = timestamps + (q.as_of,)
                new_src = sources + (q.source,)
                new_rev = revisions + (q.revision,)
                if nxt == dst:
                    oldest_age = max((cutoff - ts).total_seconds() for ts in new_ts)
                    rate_q = quantize_internal(new_mult, scale=self._internal_scale)
                    return ResolvedFxRate(
                        from_ccy=src,
                        to_ccy=dst,
                        rate=rate_q,
                        as_of=cutoff,
                        path=new_path,
                        quote_timestamps=new_ts,
                        sources=new_src,
                        revisions=new_rev,
                        oldest_quote_age_seconds=oldest_age,
                    )
                visited.add(nxt)
                queue.append((nxt, new_mult, new_path, new_ts, new_src, new_rev))

        return None
