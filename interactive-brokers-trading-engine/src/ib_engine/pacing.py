"""Token-bucket pacing controller enforcing IBKR API message rate limits."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Dict, Optional

from ib_engine.clock import Clock, SystemClock
from ib_engine.config import PacingConfig


class PacingLimitExceededError(RuntimeError):
    """Raised when non-blocking pacing acquisition cannot proceed immediately."""

    def __init__(self, wait_seconds: float, message: str = "") -> None:
        self.wait_seconds = wait_seconds
        super().__init__(message or f"IBKR pacing limit exceeded; retry after {wait_seconds:.3f}s")


class PacingController:
    """Deterministic token-bucket rate limiter for IBKR TWS/Gateway outbound messages."""

    def __init__(self, config: PacingConfig, *, clock: Optional[Clock] = None) -> None:
        self._rate = float(config.max_messages_per_second)
        self._capacity = float(config.burst_capacity)
        self._tokens = float(config.burst_capacity)
        self._clock = clock or SystemClock()
        self._last_refill: datetime = self._clock.now()
        self._cooldown_until: Optional[datetime] = None

        self.total_acquired = 0
        self.total_throttled = 0
        self.pacing_violations = 0

    def _refill(self) -> None:
        now = self._clock.now()
        elapsed = max(0.0, (now - self._last_refill).total_seconds())
        if elapsed > 0:
            self._tokens = min(self._capacity, self._tokens + elapsed * self._rate)
            self._last_refill = now

    def time_until_available(self, cost: float = 1.0) -> float:
        """Return seconds required before `cost` tokens can be acquired."""
        self._refill()
        now = self._clock.now()
        cooldown_wait = 0.0
        if self._cooldown_until is not None and now < self._cooldown_until:
            cooldown_wait = (self._cooldown_until - now).total_seconds()

        token_wait = 0.0
        if self._tokens < cost:
            token_wait = (cost - self._tokens) / self._rate
        return max(cooldown_wait, token_wait)

    def try_acquire(self, cost: float = 1.0) -> bool:
        """Attempt to consume `cost` tokens immediately without waiting."""
        wait = self.time_until_available(cost)
        if wait > 0:
            self.total_throttled += 1
            return False
        self._tokens -= cost
        self.total_acquired += 1
        return True

    def acquire_or_raise(self, cost: float = 1.0) -> None:
        """Consume `cost` tokens or raise PacingLimitExceededError."""
        wait = self.time_until_available(cost)
        if wait > 0:
            self.total_throttled += 1
            raise PacingLimitExceededError(wait)
        self._tokens -= cost
        self.total_acquired += 1

    async def acquire_async(self, cost: float = 1.0) -> None:
        """Asynchronously wait until `cost` tokens are available and acquire them."""
        while True:
            wait = self.time_until_available(cost)
            if wait <= 0:
                self._tokens -= cost
                self.total_acquired += 1
                return
            self.total_throttled += 1
            await asyncio.sleep(wait)

    def on_pacing_violation(self, backoff_seconds: float = 1.0) -> None:
        """Apply backoff cooldown after IBKR reports error code 100 / 162."""
        self.pacing_violations += 1
        self._tokens = 0.0
        self._last_refill = self._clock.now()
        self._cooldown_until = self._last_refill + timedelta(seconds=backoff_seconds)

    def metrics(self) -> Dict[str, object]:
        self._refill()
        return {
            "rate_per_sec": self._rate,
            "burst_capacity": self._capacity,
            "available_tokens": round(self._tokens, 3),
            "total_acquired": self.total_acquired,
            "total_throttled": self.total_throttled,
            "pacing_violations": self.pacing_violations,
        }
