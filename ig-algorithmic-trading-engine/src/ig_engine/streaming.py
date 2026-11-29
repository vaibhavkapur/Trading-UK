"""Lightstreamer-compatible streaming client, reconnection, and quote freshness checks."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Callable, Dict, List, Optional, Set, Tuple

from .auth import SessionTokenManager
from .catalogue import InstrumentCatalogue
from .config import DemoAllowlist, StreamingConfig
from .errors import StreamUnavailableError
from .types import (
    AccountState,
    ClockFn,
    DealConfirmation,
    MarketStatus,
    PriceTick,
    StreamState,
    parse_utc,
    utc_now,
)


PriceCallback = Callable[[PriceTick], None]
AccountCallback = Callable[[AccountState], None]
ConfirmCallback = Callable[[DealConfirmation], None]
SleepFn = Callable[[float], None]


@dataclass(frozen=True)
class TLCPFrame:
    """Parsed subset of a Lightstreamer TLCP (Text-mode Lightstreamer Client Protocol) update."""

    command: str
    table_id: str
    item_idx: str
    fields: Tuple[str, ...]


def parse_tlcp_update(line: str) -> Optional[TLCPFrame]:
    """Parse a Lightstreamer TLCP `U,<tableId>,<itemIdx>,<f1>|<f2>|...` update line."""
    stripped = line.strip()
    if not stripped or not stripped.startswith("U,"):
        return None
    parts = stripped.split(",", 3)
    if len(parts) < 4:
        return None
    return TLCPFrame(
        command=parts[0],
        table_id=parts[1],
        item_idx=parts[2],
        fields=tuple(parts[3].split("|")),
    )


@dataclass
class StreamHealthSnapshot:
    state: StreamState
    endpoint: str
    subscribed_markets: List[str]
    subscribed_accounts: List[str]
    subscribed_trades: List[str]
    reconnect_count: int
    disconnect_count: int
    last_event_utc: Optional[datetime]
    last_disconnect_reason: Optional[str] = None


class MockLightstreamerClient:
    """Lightstreamer-compatible streaming client for offline simulation and deterministic tests.

    Supports IG channel namespaces:
      - ``MARKET:{epic}``
      - ``ACCOUNT:{account_id}``
      - ``TRADE:{account_id}``
    """

    def __init__(
        self,
        stream_url: str,
        allowlist: DemoAllowlist,
        config: StreamingConfig,
        session_manager: SessionTokenManager,
        clock: ClockFn = utc_now,
        sleep_fn: Optional[SleepFn] = None,
    ) -> None:
        self.stream_url = allowlist.validate_url(stream_url)
        self.allowlist = allowlist
        self.config = config
        self.session_manager = session_manager
        self._clock = clock
        self._sleep_fn: SleepFn = sleep_fn or (lambda _seconds: None)

        self.state: StreamState = StreamState.DISCONNECTED
        self.market_subscriptions: Set[str] = set()
        self.account_subscriptions: Set[str] = set()
        self.trade_subscriptions: Set[str] = set()

        self._latest_ticks: Dict[str, PriceTick] = {}
        self._latest_account: Optional[AccountState] = None
        self._price_callbacks: List[PriceCallback] = []
        self._account_callbacks: List[AccountCallback] = []
        self._confirm_callbacks: List[ConfirmCallback] = []

        self.reconnect_count = 0
        self.disconnect_count = 0
        self.backoff_history: List[float] = []
        self.last_event_utc: Optional[datetime] = None
        self.last_disconnect_reason: Optional[str] = None
        self._fail_reconnect_attempts_remaining = 0

    def connect(self) -> None:
        """Connect to the validated demo Lightstreamer endpoint using an active demo token."""
        self.allowlist.validate_url(self.stream_url)
        self.state = StreamState.CONNECTING
        self.session_manager.ensure_valid_token()
        self.state = StreamState.CONNECTED
        self.last_event_utc = self._clock()

    def disconnect(self, reason: str = "client_disconnect") -> None:
        """Transition stream to DISCONNECTED (also used for fault injection)."""
        if self.state is not StreamState.DISCONNECTED:
            self.disconnect_count += 1
        self.state = StreamState.DISCONNECTED
        self.last_disconnect_reason = reason
        self.last_event_utc = self._clock()

    def inject_reconnect_failures(self, count: int) -> None:
        """Configure the next N reconnect attempts to fail before succeeding."""
        self._fail_reconnect_attempts_remaining = max(0, count)

    def reconnect(self) -> bool:
        """Attempt exponential-backoff reconnection and restore all active subscriptions."""
        self.state = StreamState.RECONNECTING
        for attempt in range(1, self.config.max_reconnect_attempts + 1):
            delay = min(
                self.config.reconnect_base_delay_seconds * (2 ** (attempt - 1)),
                self.config.reconnect_max_delay_seconds,
            )
            self.backoff_history.append(delay)
            self._sleep_fn(delay)

            if self._fail_reconnect_attempts_remaining > 0:
                self._fail_reconnect_attempts_remaining -= 1
                continue

            self.session_manager.ensure_valid_token()
            self.state = StreamState.CONNECTED
            self.reconnect_count += 1
            self.last_event_utc = self._clock()
            self.last_disconnect_reason = None
            return True

        self.state = StreamState.DISCONNECTED
        self.last_disconnect_reason = "max_reconnect_attempts_exhausted"
        return False

    def subscribe_market(self, epic: str) -> str:
        channel = f"MARKET:{epic}"
        self.market_subscriptions.add(epic)
        return channel

    def unsubscribe_market(self, epic: str) -> None:
        self.market_subscriptions.discard(epic)

    def subscribe_account(self, account_id: str) -> str:
        channel = f"ACCOUNT:{account_id}"
        self.account_subscriptions.add(account_id)
        return channel

    def subscribe_trade_confirms(self, account_id: str) -> str:
        channel = f"TRADE:{account_id}"
        self.trade_subscriptions.add(account_id)
        return channel

    def on_price(self, callback: PriceCallback) -> None:
        self._price_callbacks.append(callback)

    def on_account(self, callback: AccountCallback) -> None:
        self._account_callbacks.append(callback)

    def on_confirm(self, callback: ConfirmCallback) -> None:
        self._confirm_callbacks.append(callback)

    def publish_price_tick(self, tick: PriceTick) -> None:
        """Deliver a market tick if connected and subscribed."""
        if self.state is not StreamState.CONNECTED:
            raise StreamUnavailableError(
                f"Cannot deliver tick for {tick.epic}: stream state is {self.state.value}"
            )
        if tick.epic not in self.market_subscriptions:
            return
        self._latest_ticks[tick.epic] = tick
        self.last_event_utc = self._clock()
        for cb in self._price_callbacks:
            cb(tick)

    def publish_tlcp_market_line(self, epic: str, line: str) -> Optional[PriceTick]:
        """Parse a Lightstreamer TLCP market line (BID|OFFER|MARKET_STATE|UPDATE_TIME) and publish."""
        frame = parse_tlcp_update(line)
        if frame is None or len(frame.fields) < 4:
            return None
        tick = PriceTick(
            epic=epic,
            bid=Decimal(frame.fields[0]),
            offer=Decimal(frame.fields[1]),
            market_status=MarketStatus(frame.fields[2]),
            timestamp_utc=parse_utc(frame.fields[3]),
        )
        self.publish_price_tick(tick)
        return tick

    def publish_account_update(self, account: AccountState) -> None:
        if self.state is not StreamState.CONNECTED:
            raise StreamUnavailableError(
                f"Cannot deliver account update: stream state is {self.state.value}"
            )
        if account.account_id not in self.account_subscriptions:
            return
        self._latest_account = account
        self.last_event_utc = self._clock()
        for cb in self._account_callbacks:
            cb(account)

    def publish_confirmation(self, account_id: str, confirmation: DealConfirmation) -> None:
        if self.state is not StreamState.CONNECTED:
            return
        if account_id not in self.trade_subscriptions:
            return
        self.last_event_utc = self._clock()
        for cb in self._confirm_callbacks:
            cb(confirmation)

    def latest_tick(self, epic: str) -> Optional[PriceTick]:
        return self._latest_ticks.get(epic)

    def latest_account(self) -> Optional[AccountState]:
        return self._latest_account

    @property
    def is_connected(self) -> bool:
        return self.state is StreamState.CONNECTED

    def quote_age_seconds(self, epic: str, now: Optional[datetime] = None) -> Optional[float]:
        tick = self._latest_ticks.get(epic)
        if tick is None:
            return None
        current = now or self._clock()
        return (current - tick.timestamp_utc).total_seconds()

    def check_market_health(
        self,
        epic: str,
        catalogue: InstrumentCatalogue,
        now: Optional[datetime] = None,
        allow_edits_only: bool = False,
    ) -> List[str]:
        """Evaluate streaming connectivity, subscription, quote freshness, and market status."""
        reasons: List[str] = []
        current = now or self._clock()

        if not self.is_connected:
            reasons.append(f"STREAM_UNAVAILABLE:{self.state.value}")

        if epic not in self.market_subscriptions:
            reasons.append(f"MARKET_NOT_SUBSCRIBED:{epic}")

        tick = self._latest_ticks.get(epic)
        if tick is None:
            reasons.append(f"NO_STREAM_QUOTE:{epic}")
            inst = catalogue.get(epic)
            status = inst.market_status
        else:
            age = (current - tick.timestamp_utc).total_seconds()
            if age > self.config.max_quote_age_seconds:
                reasons.append(
                    f"STALE_QUOTE:age={age:.2f}s>max={self.config.max_quote_age_seconds}s"
                )
            elif age < -5.0:
                reasons.append(f"FUTURE_TIMESTAMP_QUOTE:skew={age:.2f}s")
            status = tick.market_status

        allowed_statuses = {MarketStatus.TRADEABLE}
        if allow_edits_only:
            allowed_statuses.add(MarketStatus.EDITS_ONLY)
        if status not in allowed_statuses:
            reasons.append(f"MARKET_NOT_TRADEABLE:{status.value}")

        return reasons

    def health_snapshot(self) -> StreamHealthSnapshot:
        return StreamHealthSnapshot(
            state=self.state,
            endpoint=self.stream_url,
            subscribed_markets=sorted(self.market_subscriptions),
            subscribed_accounts=sorted(self.account_subscriptions),
            subscribed_trades=sorted(self.trade_subscriptions),
            reconnect_count=self.reconnect_count,
            disconnect_count=self.disconnect_count,
            last_event_utc=self.last_event_utc,
            last_disconnect_reason=self.last_disconnect_reason,
        )
