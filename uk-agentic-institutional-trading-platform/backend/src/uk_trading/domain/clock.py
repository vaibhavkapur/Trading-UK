"""Deterministic scenario clock and ID factory.

One clock and one ID factory are shared by every module in a scenario so a
replay with the same seed produces identical identifiers and timestamps.
"""

from __future__ import annotations

import hashlib
import threading
from datetime import datetime, timedelta, timezone
from typing import Dict


class ReplayClock:
    """Monotonic scenario clock. ``tick`` advances it deterministically."""

    def __init__(self, start: datetime, step_ms: int = 250) -> None:
        if start.tzinfo is None:
            raise ValueError("scenario clock must be timezone-aware (UTC)")
        self._now = start.astimezone(timezone.utc)
        self._step = timedelta(milliseconds=step_ms)
        self._lock = threading.Lock()

    def now(self) -> datetime:
        with self._lock:
            return self._now

    def tick(self) -> datetime:
        with self._lock:
            self._now = self._now + self._step
            return self._now

    def advance(self, seconds: float) -> datetime:
        if seconds < 0:
            raise ValueError("the scenario clock cannot move backwards")
        with self._lock:
            self._now = self._now + timedelta(seconds=seconds)
            return self._now


class IdFactory:
    """Seeded, collision-resistant, replay-stable identifiers per kind."""

    def __init__(self, seed: int, namespace: str = "ukt") -> None:
        self._seed = seed
        self._namespace = namespace
        self._counters: Dict[str, int] = {}
        self._lock = threading.Lock()

    def new(self, kind: str) -> str:
        with self._lock:
            count = self._counters.get(kind, 0) + 1
            self._counters[kind] = count
        digest = hashlib.sha256(f"{self._namespace}|{self._seed}|{kind}|{count}".encode()).hexdigest()
        return f"{kind}-{digest[:16]}"

    def restore(self, counters: Dict[str, int]) -> None:
        with self._lock:
            for kind, count in counters.items():
                self._counters[kind] = max(self._counters.get(kind, 0), int(count))

    def snapshot(self) -> Dict[str, int]:
        with self._lock:
            return dict(self._counters)
