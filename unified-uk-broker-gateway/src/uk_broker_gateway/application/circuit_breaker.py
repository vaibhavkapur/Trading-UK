"""Per-broker circuit breaker (CLOSED -> OPEN -> HALF_OPEN -> CLOSED).

Each broker has an independent circuit breaker. Opening one broker's breaker strictly blocks new
submissions to THAT broker and NEVER triggers automatic cross-broker failover.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Dict, Optional

from ..clock import Clock, format_utc
from ..config import CircuitBreakerConfig
from ..domain.exceptions import CircuitBreakerOpenError
from ..domain.models import BrokerId


class BreakerState(str, Enum):
    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


@dataclass
class _BrokerBreaker:
    broker: BrokerId
    state: BreakerState = BreakerState.CLOSED
    consecutive_failures: int = 0
    opened_at_utc: Optional[datetime] = None
    last_failure_reason: Optional[str] = None
    half_open_probes_in_flight: int = 0


class CircuitBreakerRegistry:
    """Manages independent circuit breakers per broker."""

    def __init__(self, config: CircuitBreakerConfig, clock: Clock) -> None:
        self._config = config
        self._clock = clock
        self._breakers: Dict[BrokerId, _BrokerBreaker] = {
            broker: _BrokerBreaker(broker=broker) for broker in BrokerId
        }

    def _refresh_state(self, brk: _BrokerBreaker) -> None:
        if brk.state is BreakerState.OPEN and brk.opened_at_utc is not None:
            elapsed = self._clock.now_utc() - brk.opened_at_utc
            if elapsed >= timedelta(seconds=self._config.recovery_timeout_seconds):
                brk.state = BreakerState.HALF_OPEN
                brk.half_open_probes_in_flight = 0

    def allow_request(self, broker: BrokerId) -> None:
        """Gate an outbound broker call; raises CircuitBreakerOpenError when open."""
        brk = self._breakers[broker]
        self._refresh_state(brk)
        if brk.state is BreakerState.OPEN:
            raise CircuitBreakerOpenError(
                f"Circuit breaker OPEN for broker {broker.value}; refusing submission "
                f"(no automatic cross-broker failover). Last error: {brk.last_failure_reason}",
                details=self.snapshot(broker),
            )
        if brk.state is BreakerState.HALF_OPEN:
            if brk.half_open_probes_in_flight >= self._config.half_open_max_probes:
                raise CircuitBreakerOpenError(
                    f"Circuit breaker HALF_OPEN probe limit reached for {broker.value}.",
                    details=self.snapshot(broker),
                )
            brk.half_open_probes_in_flight += 1

    def record_success(self, broker: BrokerId) -> None:
        brk = self._breakers[broker]
        brk.state = BreakerState.CLOSED
        brk.consecutive_failures = 0
        brk.opened_at_utc = None
        brk.last_failure_reason = None
        brk.half_open_probes_in_flight = 0

    def record_failure(self, broker: BrokerId, reason: str) -> BreakerState:
        brk = self._breakers[broker]
        brk.consecutive_failures += 1
        brk.last_failure_reason = reason
        brk.half_open_probes_in_flight = 0
        if (
            brk.state is BreakerState.HALF_OPEN
            or brk.consecutive_failures >= self._config.failure_threshold
        ):
            brk.state = BreakerState.OPEN
            brk.opened_at_utc = self._clock.now_utc()
        return brk.state

    def reset(self, broker: BrokerId) -> Dict[str, Any]:
        self.record_success(broker)
        return self.snapshot(broker)

    def snapshot(self, broker: BrokerId) -> Dict[str, Any]:
        brk = self._breakers[broker]
        self._refresh_state(brk)
        return {
            "broker": broker.value,
            "state": brk.state.value,
            "consecutive_failures": brk.consecutive_failures,
            "failure_threshold": self._config.failure_threshold,
            "recovery_timeout_seconds": self._config.recovery_timeout_seconds,
            "opened_at_utc": format_utc(brk.opened_at_utc) if brk.opened_at_utc else None,
            "last_failure_reason": brk.last_failure_reason,
        }

    def snapshot_all(self) -> Dict[str, Dict[str, Any]]:
        return {b.value: self.snapshot(b) for b in sorted(BrokerId, key=lambda x: x.value)}
