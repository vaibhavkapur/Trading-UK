from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import threading
from typing import Dict, Optional

from fca_control_engine.domain.models import MarketQuote, parse_utc, to_decimal
from fca_control_engine.ports.interfaces import MarketDataUnavailableError


class FixtureMarketDataProvider:
    """Offline fixture-backed reference market data provider with fault-injection controls."""

    def __init__(self, quotes: Dict[str, MarketQuote], reference_clock_utc: Optional[datetime] = None) -> None:
        self._lock = threading.RLock()
        self._quotes: Dict[str, MarketQuote] = dict(quotes)
        self.reference_clock_utc = reference_clock_utc
        self._outage_fault = False

    @classmethod
    def from_file(cls, path: Path) -> "FixtureMarketDataProvider":
        raw = json.loads(path.read_text(encoding="utf-8"))
        ref_clock = parse_utc(raw["reference_clock_utc"]) if raw.get("reference_clock_utc") else None
        quotes: Dict[str, MarketQuote] = {}
        for item in raw.get("quotes", []):
            instrument = str(item["instrument"])
            quotes[instrument] = MarketQuote(
                instrument=instrument,
                currency=str(item.get("currency", "GBP")).upper(),
                bid=to_decimal(item["bid"], f"{instrument}.bid"),
                ask=to_decimal(item["ask"], f"{instrument}.ask"),
                mid=to_decimal(item["mid"], f"{instrument}.mid"),
                timestamp_utc=parse_utc(item["timestamp_utc"], f"{instrument}.timestamp_utc"),
                source=str(item.get("source", "SYNTHETIC_FIXTURE")),
            )
        return cls(quotes=quotes, reference_clock_utc=ref_clock)

    def set_outage(self, active: bool) -> None:
        with self._lock:
            self._outage_fault = active

    def update_quote(self, quote: MarketQuote) -> None:
        with self._lock:
            self._quotes[quote.instrument] = quote

    def refresh_all_timestamps(self, timestamp_utc: datetime, preserve_instruments: Optional[set] = None) -> None:
        """Advance fresh fixture quotes to match a simulation clock (e.g., during incident drills)."""
        preserve = preserve_instruments or set()
        with self._lock:
            for inst, q in list(self._quotes.items()):
                if inst in preserve:
                    continue
                self._quotes[inst] = MarketQuote(
                    instrument=q.instrument,
                    currency=q.currency,
                    bid=q.bid,
                    ask=q.ask,
                    mid=q.mid,
                    timestamp_utc=timestamp_utc,
                    source=q.source,
                )

    def age_quote(self, instrument: str, now_utc: datetime, age_seconds: int) -> None:
        with self._lock:
            if instrument not in self._quotes:
                raise KeyError(f"Unknown instrument: {instrument!r}")
            q = self._quotes[instrument]
            self._quotes[instrument] = MarketQuote(
                instrument=q.instrument,
                currency=q.currency,
                bid=q.bid,
                ask=q.ask,
                mid=q.mid,
                timestamp_utc=now_utc - timedelta(seconds=age_seconds),
                source=q.source,
            )

    def get_quote(self, instrument: str) -> Optional[MarketQuote]:
        with self._lock:
            if self._outage_fault:
                raise MarketDataUnavailableError("Simulated market data feed outage (fault injection active).")
            return self._quotes.get(instrument)
