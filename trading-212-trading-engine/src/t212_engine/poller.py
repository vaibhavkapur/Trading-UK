"""Rate-limit-aware account, position, and order polling scheduler with bounded backoff."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional

from t212_engine.client import Trading212Client
from t212_engine.config import PollingConfig
from t212_engine.domain import AccountCash, BrokerOrder, Position
from t212_engine.errors import RateLimitExceededError, T212EngineError


@dataclass(frozen=True)
class PollSnapshot:
    """Point-in-time account/portfolio/order state captured by the poller."""

    captured_at: datetime
    cash: Optional[AccountCash] = None
    positions: Optional[List[Position]] = None
    active_orders: Optional[List[BrokerOrder]] = None
    polled_resources: List[str] = field(default_factory=list)
    errors: Dict[str, str] = field(default_factory=dict)


class PollingScheduler:
    """Schedules Trading 212 REST polls respecting intervals, rate-limit resets, and backoff."""

    def __init__(
        self,
        client: Trading212Client,
        *,
        config: Optional[PollingConfig] = None,
        clock: Callable[[], float] = time.time,
        sleeper: Callable[[float], None] = time.sleep,
        now_utc: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self._client = client
        self.config = config or PollingConfig()
        self._clock = clock
        self._sleeper = sleeper
        self._now_utc = now_utc or (lambda: datetime.now(timezone.utc))

        self._next_due: Dict[str, float] = {
            "cash": 0.0,
            "portfolio": 0.0,
            "orders": 0.0,
        }
        self._consecutive_errors: Dict[str, int] = {
            "cash": 0,
            "portfolio": 0,
            "orders": 0,
        }
        self.latest_cash: Optional[AccountCash] = None
        self.latest_positions: Optional[List[Position]] = None
        self.latest_orders: Optional[List[BrokerOrder]] = None
        self.poll_count: int = 0

    def _interval_for(self, resource: str) -> float:
        if resource == "cash":
            return self.config.cash_interval_seconds
        if resource == "portfolio":
            return self.config.portfolio_interval_seconds
        return self.config.orders_interval_seconds

    def _bucket_for(self, resource: str) -> str:
        if resource == "cash":
            return "account.cash"
        if resource == "portfolio":
            return "portfolio.list"
        return "orders.list"

    def _schedule_next(self, resource: str, *, success: bool, now: float) -> float:
        if success:
            self._consecutive_errors[resource] = 0
            interval = self._interval_for(resource)
            # Also respect server-advertised reset window if remaining == 0
            rl_state = self._client.rate_limiter.get_state(self._bucket_for(resource))
            if rl_state and rl_state.remaining == 0 and rl_state.reset_epoch is not None:
                interval = max(interval, max(0.0, rl_state.reset_epoch - now))
            self._next_due[resource] = now + interval
            return interval

        err_count = self._consecutive_errors[resource] + 1
        self._consecutive_errors[resource] = err_count
        backoff = min(
            self.config.error_backoff_max_seconds,
            self.config.error_backoff_base_seconds * (2 ** (err_count - 1)),
        )
        self._next_due[resource] = now + backoff
        return backoff

    def poll_once(self, *, force: bool = False) -> PollSnapshot:
        """Poll all due resources once, applying exponential backoff on transient failures."""
        now = self._clock()
        polled: List[str] = []
        errors: Dict[str, str] = {}

        for resource in ("cash", "portfolio", "orders"):
            if not force and now < self._next_due[resource]:
                continue
            try:
                if resource == "cash":
                    self.latest_cash = self._client.get_account_cash()
                elif resource == "portfolio":
                    self.latest_positions = self._client.get_portfolio()
                elif resource == "orders":
                    self.latest_orders = self._client.get_orders()
                polled.append(resource)
                self._schedule_next(resource, success=True, now=self._clock())
            except (RateLimitExceededError, T212EngineError) as exc:
                errors[resource] = str(exc)
                self._schedule_next(resource, success=False, now=self._clock())
                if self._consecutive_errors[resource] > self.config.max_consecutive_errors:
                    raise

        self.poll_count += 1
        return PollSnapshot(
            captured_at=self._now_utc(),
            cash=self.latest_cash,
            positions=list(self.latest_positions) if self.latest_positions is not None else None,
            active_orders=list(self.latest_orders) if self.latest_orders is not None else None,
            polled_resources=polled,
            errors=errors,
        )

    def run_cycles(self, cycles: int, *, sleep_between_cycles: bool = False) -> List[PollSnapshot]:
        """Run a bounded number of polling cycles."""
        snapshots: List[PollSnapshot] = []
        for idx in range(cycles):
            snapshots.append(self.poll_once(force=(idx == 0)))
            if sleep_between_cycles and idx < cycles - 1:
                next_due = min(self._next_due.values())
                wait = max(0.0, next_due - self._clock())
                if wait > 0:
                    self._sleeper(wait)
        return snapshots
