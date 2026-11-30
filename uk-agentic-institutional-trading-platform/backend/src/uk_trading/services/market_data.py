"""Synthetic instrument master and versioned market snapshots.

One snapshot and one clock are shared by every module in a scenario. Missing
prices or FX rates raise explicit errors; nothing here ever returns zero for
"unknown".
"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from uk_trading.config import Settings
from uk_trading.domain.errors import MissingFX, MissingMarketData, NotFound, StaleData, ValidationFailure
from uk_trading.domain.hashing import canonical_hash
from uk_trading.domain.models import FXRate, Instrument, MarketSnapshot, Provenance, Quote


def load_instruments(path: Path) -> Dict[str, Instrument]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    provenance = raw.get("provenance", {"source_id": "synthetic-instrument-master", "synthetic": True})
    instruments: Dict[str, Instrument] = {}
    for item in raw["instruments"]:
        data = dict(item)
        data.setdefault("provenance", provenance)
        instrument = Instrument.model_validate(data)
        if instrument.instrument_id in instruments:
            raise ValidationFailure(f"duplicate instrument {instrument.instrument_id}")
        instruments[instrument.instrument_id] = instrument
    return instruments


def build_snapshot(raw: Dict[str, Any]) -> MarketSnapshot:
    quotes = [Quote.model_validate(q) for q in raw["quotes"]]
    fx_rates = [FXRate.model_validate(f) for f in raw["fx_rates"]]
    as_of = raw["as_of"]
    snapshot_hash = canonical_hash({"as_of": as_of, "quotes": quotes, "fx_rates": fx_rates})
    return MarketSnapshot(
        snapshot_id=raw["snapshot_id"],
        as_of=as_of,
        quotes=quotes,
        fx_rates=fx_rates,
        snapshot_hash=snapshot_hash,
        provenance=Provenance.model_validate(raw.get("provenance", {"source_id": "synthetic", "synthetic": True})),
    )


class MarketDataService:
    def __init__(
        self,
        settings: Settings,
        *,
        instruments: Optional[Dict[str, Instrument]] = None,
        snapshot: Optional[MarketSnapshot] = None,
    ) -> None:
        self.settings = settings
        self.instruments = instruments if instruments is not None else load_instruments(
            settings.fixtures / "instruments" / "instruments.json"
        )
        if snapshot is None:
            path = settings.fixtures / "market-data" / f"{settings.scenario_id}.json"
            snapshot = build_snapshot(json.loads(path.read_text(encoding="utf-8")))
        self._snapshot = snapshot
        self._quotes = {q.instrument_id: q for q in snapshot.quotes}
        unknown = sorted(set(self._quotes) - set(self.instruments))
        if unknown:
            raise ValidationFailure(f"snapshot quotes reference unknown instruments: {unknown}")

    # -- variants for scenarios/tests ---------------------------------------

    def derive(
        self,
        *,
        replace_quotes: Optional[Iterable[Quote]] = None,
        drop_quotes: Iterable[str] = (),
        drop_fx: Iterable[str] = (),
        snapshot_id: Optional[str] = None,
    ) -> "MarketDataService":
        """A new service over a modified snapshot (stale, missing or moved data)."""
        quotes = {q.instrument_id: q for q in self._snapshot.quotes}
        for quote in replace_quotes or ():
            quotes[quote.instrument_id] = quote
        for instrument_id in drop_quotes:
            quotes.pop(instrument_id, None)
        dropped = set(drop_fx)
        fx = [r for r in self._snapshot.fx_rates if f"{r.base}/{r.quote}" not in dropped]
        raw = {
            "snapshot_id": snapshot_id or f"{self._snapshot.snapshot_id}-derived",
            "as_of": self._snapshot.as_of,
            "quotes": [q.model_dump(mode="json") for q in quotes.values()],
            "fx_rates": [r.model_dump(mode="json") for r in fx],
            "provenance": self._snapshot.provenance.model_dump(mode="json"),
        }
        return MarketDataService(self.settings, instruments=self.instruments, snapshot=build_snapshot(raw))

    # -- lookups -------------------------------------------------------------

    @property
    def snapshot(self) -> MarketSnapshot:
        return self._snapshot

    def get_snapshot(self, snapshot_id: str) -> MarketSnapshot:
        if snapshot_id != self._snapshot.snapshot_id:
            raise NotFound(f"market snapshot {snapshot_id!r} not found")
        return self._snapshot

    def instrument(self, instrument_id: str) -> Instrument:
        try:
            return self.instruments[instrument_id]
        except KeyError as exc:
            raise ValidationFailure(
                f"unknown instrument {instrument_id!r}; it is not in the instrument master",
                details={"instrument_id": instrument_id},
            ) from exc

    def quote(self, instrument_id: str) -> Quote:
        self.instrument(instrument_id)
        try:
            return self._quotes[instrument_id]
        except KeyError as exc:
            raise MissingMarketData(
                f"no quote for {instrument_id} in snapshot {self._snapshot.snapshot_id}",
                details={"instrument_id": instrument_id, "snapshot_id": self._snapshot.snapshot_id},
            ) from exc

    def quotes(self) -> Dict[str, Quote]:
        return dict(self._quotes)

    def fx_rates(self) -> List[FXRate]:
        return list(self._snapshot.fx_rates)

    def fx_rate(self, base: str, quote: str) -> Decimal:
        """Mid units of ``quote`` per one ``base`` (direct or inverse; no triangulation)."""
        if base == quote:
            return Decimal("1")
        for rate in self._snapshot.fx_rates:
            if rate.base == base and rate.quote == quote:
                return rate.mid
            if rate.base == quote and rate.quote == base:
                return Decimal("1") / rate.mid
        raise MissingFX(
            f"no FX rate for {base}/{quote} in snapshot {self._snapshot.snapshot_id}",
            details={"base": base, "quote": quote, "snapshot_id": self._snapshot.snapshot_id},
        )

    def assert_fresh(self, quote: Quote, now: datetime, max_age_seconds: int) -> float:
        age = (now - quote.as_of).total_seconds()
        if age > max_age_seconds:
            raise StaleData(
                f"quote for {quote.instrument_id} is {age:.0f}s old (max {max_age_seconds}s)",
                details={"instrument_id": quote.instrument_id, "age_seconds": age, "max_age_seconds": max_age_seconds},
            )
        if age < 0:
            raise StaleData(
                f"quote for {quote.instrument_id} is dated after the scenario clock",
                details={"instrument_id": quote.instrument_id, "age_seconds": age},
            )
        return age

    def search(self, text: str) -> List[Instrument]:
        needle = text.strip().lower()
        return [
            i for i in self.instruments.values()
            if needle in i.instrument_id.lower() or needle in i.symbol.lower() or needle in i.name.lower()
        ]
