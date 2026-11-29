"""Trading 212 rate-limit header parser, per-endpoint tracker, and bounded 429 pacing."""

from __future__ import annotations

import time
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Callable, Dict, Mapping, Optional

from t212_engine.errors import RateLimitExceededError


@dataclass(frozen=True)
class RateLimitState:
    """Snapshot parsed from Trading 212 x-ratelimit-* response headers."""

    endpoint_bucket: str
    limit: Optional[int] = None
    period_seconds: Optional[int] = None
    remaining: Optional[int] = None
    reset_epoch: Optional[float] = None
    used: Optional[int] = None
    retry_after_seconds: Optional[float] = None


# Documented Trading 212 beta endpoint quotas (requests / window_seconds)
DEFAULT_ENDPOINT_QUOTAS: Dict[str, tuple] = {
    "metadata.instruments": (1, 50),
    "metadata.exchanges": (1, 30),
    "account.info": (1, 30),
    "account.cash": (1, 2),
    "portfolio.list": (1, 5),
    "portfolio.item": (1, 1),
    "orders.list": (1, 5),
    "orders.item": (1, 1),
    "orders.create": (50, 60),
    "orders.cancel": (50, 60),
    "history.orders": (6, 60),
    "history.dividends": (6, 60),
    "history.transactions": (6, 60),
}


def parse_retry_after(header_value: Optional[str], *, now_epoch: float) -> Optional[float]:
    """Parse HTTP Retry-After header (delta-seconds or HTTP-date) into wait seconds."""
    if not header_value:
        return None
    stripped = header_value.strip()
    try:
        return max(0.0, float(stripped))
    except ValueError:
        pass
    try:
        target_dt = parsedate_to_datetime(stripped)
        return max(0.0, target_dt.timestamp() - now_epoch)
    except Exception:
        return None


def parse_rate_limit_headers(
    endpoint_bucket: str,
    headers: Mapping[str, str],
    *,
    now_epoch: float,
) -> RateLimitState:
    """Parse Trading 212 x-ratelimit-* and Retry-After headers case-insensitively."""
    lowered = {k.lower(): v for k, v in headers.items()}

    def _int(name: str) -> Optional[int]:
        raw = lowered.get(name)
        if raw is None:
            return None
        try:
            return int(str(raw).strip())
        except ValueError:
            return None

    def _float(name: str) -> Optional[float]:
        raw = lowered.get(name)
        if raw is None:
            return None
        try:
            return float(str(raw).strip())
        except ValueError:
            return None

    return RateLimitState(
        endpoint_bucket=endpoint_bucket,
        limit=_int("x-ratelimit-limit"),
        period_seconds=_int("x-ratelimit-period"),
        remaining=_int("x-ratelimit-remaining"),
        reset_epoch=_float("x-ratelimit-reset"),
        used=_int("x-ratelimit-used"),
        retry_after_seconds=parse_retry_after(lowered.get("retry-after"), now_epoch=now_epoch),
    )


class RateLimitController:
    """Tracks Trading 212 per-endpoint rate-limit headers and enforces bounded waits."""

    def __init__(
        self,
        *,
        max_retries: int = 3,
        max_wait_seconds: float = 60.0,
        clock: Callable[[], float] = time.time,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.max_retries = max_retries
        self.max_wait_seconds = max_wait_seconds
        self._clock = clock
        self._sleeper = sleeper
        self._states: Dict[str, RateLimitState] = {}
        self.total_waits: int = 0
        self.total_sleep_seconds: float = 0.0

    def get_state(self, endpoint_bucket: str) -> Optional[RateLimitState]:
        return self._states.get(endpoint_bucket)

    def all_states(self) -> Dict[str, RateLimitState]:
        return dict(self._states)

    def record_response(self, endpoint_bucket: str, headers: Mapping[str, str]) -> RateLimitState:
        state = parse_rate_limit_headers(endpoint_bucket, headers, now_epoch=self._clock())
        self._states[endpoint_bucket] = state
        return state

    def before_request(self, endpoint_bucket: str) -> float:
        """Proactively wait if the previous response reported 0 remaining in current window."""
        state = self._states.get(endpoint_bucket)
        if state is None or state.remaining is None or state.remaining > 0:
            return 0.0
        if state.reset_epoch is None:
            return 0.0
        now = self._clock()
        wait = max(0.0, state.reset_epoch - now)
        if wait <= 0.0:
            return 0.0
        if wait > self.max_wait_seconds:
            raise RateLimitExceededError(
                f"Proactive rate-limit wait ({wait:.2f}s) exceeds max_wait_seconds ({self.max_wait_seconds:.2f}s).",
                endpoint=endpoint_bucket,
                retry_after_seconds=wait,
                attempts=0,
            )
        self._sleep(wait)
        return wait

    def compute_429_wait(
        self,
        endpoint_bucket: str,
        headers: Mapping[str, str],
        *,
        attempt: int,
    ) -> float:
        """Compute wait duration for an HTTP 429 response honoring reset/Retry-After headers."""
        now = self._clock()
        state = self.record_response(endpoint_bucket, headers)
        if attempt > self.max_retries:
            raise RateLimitExceededError(
                f"Exceeded max_rate_limit_retries ({self.max_retries}) on {endpoint_bucket}.",
                endpoint=endpoint_bucket,
                retry_after_seconds=state.retry_after_seconds,
                attempts=attempt,
            )

        candidates = []
        if state.retry_after_seconds is not None:
            candidates.append(state.retry_after_seconds)
        if state.reset_epoch is not None:
            candidates.append(max(0.0, state.reset_epoch - now))

        if candidates:
            wait = max(candidates)
        else:
            # Bounded exponential fallback when broker omits both headers
            wait = min(self.max_wait_seconds, float(2 ** (attempt - 1)))

        if wait > self.max_wait_seconds:
            raise RateLimitExceededError(
                f"Broker requested rate-limit wait of {wait:.2f}s on {endpoint_bucket}, "
                f"exceeding ceiling {self.max_wait_seconds:.2f}s.",
                endpoint=endpoint_bucket,
                retry_after_seconds=wait,
                attempts=attempt,
            )
        return wait

    def sleep_for_429(
        self,
        endpoint_bucket: str,
        headers: Mapping[str, str],
        *,
        attempt: int,
    ) -> float:
        wait = self.compute_429_wait(endpoint_bucket, headers, attempt=attempt)
        if wait > 0:
            self._sleep(wait)
        return wait

    def _sleep(self, seconds: float) -> None:
        self.total_waits += 1
        self.total_sleep_seconds += seconds
        self._sleeper(seconds)
