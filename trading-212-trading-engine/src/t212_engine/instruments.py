"""TTL-aware instrument and exchange metadata cache."""

from __future__ import annotations

import time
from typing import Callable, Dict, List, Optional

from t212_engine.client import Trading212Client
from t212_engine.domain import Exchange, Instrument, WorkingSchedule
from t212_engine.errors import ValidationError


class InstrumentCache:
    """Caches Trading 212 instrument and exchange metadata to respect strict metadata quotas."""

    def __init__(
        self,
        client: Trading212Client,
        *,
        ttl_seconds: int = 3600,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._client = client
        self.ttl_seconds = ttl_seconds
        self._clock = clock
        self._instruments: Dict[str, Instrument] = {}
        self._exchanges: Dict[int, Exchange] = {}
        self._schedule_to_exchange: Dict[int, Exchange] = {}
        self._schedules: Dict[int, WorkingSchedule] = {}
        self._loaded_at: Optional[float] = None

    @property
    def is_stale(self) -> bool:
        if self._loaded_at is None:
            return True
        return (self._clock() - self._loaded_at) >= self.ttl_seconds

    def refresh(self, *, force: bool = False) -> None:
        if not force and not self.is_stale:
            return
        instruments = self._client.get_instruments()
        exchanges = self._client.get_exchanges()
        self._instruments = {inst.ticker: inst for inst in instruments}
        self._exchanges = {ex.exchange_id: ex for ex in exchanges}
        self._schedule_to_exchange = {}
        self._schedules = {}
        for ex in exchanges:
            for ws in ex.working_schedules:
                self._schedule_to_exchange[ws.schedule_id] = ex
                self._schedules[ws.schedule_id] = ws
        self._loaded_at = self._clock()

    def ensure_loaded(self) -> None:
        if self.is_stale:
            self.refresh(force=True)

    def get_instrument(self, ticker: str) -> Instrument:
        self.ensure_loaded()
        inst = self._instruments.get(ticker)
        if inst is None:
            raise ValidationError(f"Instrument {ticker!r} is not present in the Trading 212 catalogue.")
        return inst

    def list_instruments(self) -> List[Instrument]:
        self.ensure_loaded()
        return list(self._instruments.values())

    def get_exchange_for_instrument(self, ticker: str) -> Optional[Exchange]:
        inst = self.get_instrument(ticker)
        return self._schedule_to_exchange.get(inst.working_schedule_id)

    def get_working_schedule(self, schedule_id: int) -> Optional[WorkingSchedule]:
        self.ensure_loaded()
        return self._schedules.get(schedule_id)

    def list_exchanges(self) -> List[Exchange]:
        self.ensure_loaded()
        return list(self._exchanges.values())
