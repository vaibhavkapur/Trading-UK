"""Pricing and transaction HTTP stream ingestion, heartbeat health, and recovery gating."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Mapping, Optional

from oanda_engine.models import HeartbeatEvent, PriceQuote, TransactionEvent
from oanda_engine.types import StreamState, parse_rfc3339


@dataclass
class StreamHealthSnapshot:
    pricing_state: StreamState
    transaction_state: StreamState
    last_pricing_heartbeat: Optional[datetime]
    last_transaction_heartbeat: Optional[datetime]
    last_transaction_id: str
    needs_reconciliation: bool
    last_recovery_time: Optional[datetime]
    fresh_quotes_since_recovery: tuple[str, ...] = ()
    disconnect_reason: Optional[str] = None


class StreamCoordinator:
    """Tracks HTTP stream connectivity, heartbeats, quote freshness, and recovery gating.

    Safety invariant:
      Once a pricing or transaction stream disconnects (or times out on heartbeats),
      `needs_reconciliation` becomes True and `can_accept_orders(...)` returns False
      until:
        1. `mark_reconciled(reconciled_at, last_transaction_id)` is called after fetching
           missed transactions via `lastTransactionID` and reconciling a fresh account snapshot, AND
        2. A fresh tradeable `PriceQuote` for the target instrument arrives at or after
           `reconciled_at` (and within `max_quote_age_seconds`).
    """

    def __init__(
        self,
        *,
        heartbeat_timeout_seconds: int = 10,
        max_quote_age_seconds: int = 15,
        require_fresh_quote_after_recovery: bool = True,
        block_orders_on_disconnect: bool = True,
    ) -> None:
        self._heartbeat_timeout_seconds = heartbeat_timeout_seconds
        self._max_quote_age_seconds = max_quote_age_seconds
        self._require_fresh_quote_after_recovery = require_fresh_quote_after_recovery
        self._block_orders_on_disconnect = block_orders_on_disconnect

        self.pricing_state: StreamState = StreamState.DISCONNECTED
        self.transaction_state: StreamState = StreamState.DISCONNECTED
        self.last_pricing_heartbeat: Optional[datetime] = None
        self.last_transaction_heartbeat: Optional[datetime] = None
        self.last_transaction_id: str = "0"
        self.needs_reconciliation: bool = False
        self.last_recovery_time: Optional[datetime] = None
        self.disconnect_reason: Optional[str] = None

        self._quotes: dict[str, PriceQuote] = {}
        self._fresh_after_recovery: set[str] = set()
        self._heartbeats: list[HeartbeatEvent] = []

    @property
    def quotes(self) -> dict[str, PriceQuote]:
        return dict(self._quotes)

    def get_quote(self, instrument: str) -> Optional[PriceQuote]:
        return self._quotes.get(instrument.upper())

    def mark_connected(self, *, now: datetime, last_transaction_id: Optional[str] = None) -> None:
        utc_now = parse_rfc3339(now)
        self.pricing_state = StreamState.CONNECTED
        self.transaction_state = StreamState.CONNECTED
        self.last_pricing_heartbeat = utc_now
        self.last_transaction_heartbeat = utc_now
        if last_transaction_id is not None:
            self._advance_cursor(last_transaction_id)
        self.disconnect_reason = None

    def mark_disconnected(self, *, stream_name: str, reason: str) -> None:
        if stream_name in ("pricing", "all"):
            self.pricing_state = StreamState.DISCONNECTED
        if stream_name in ("transactions", "all"):
            self.transaction_state = StreamState.DISCONNECTED
        self.needs_reconciliation = True
        self.disconnect_reason = reason
        self._fresh_after_recovery.clear()

    def begin_recovery(self) -> None:
        self.pricing_state = StreamState.RECOVERING
        self.transaction_state = StreamState.RECOVERING

    def mark_reconciled(self, *, reconciled_at: datetime, last_transaction_id: str) -> None:
        utc_time = parse_rfc3339(reconciled_at)
        self._advance_cursor(last_transaction_id)
        self.pricing_state = StreamState.CONNECTED
        self.transaction_state = StreamState.CONNECTED
        self.last_pricing_heartbeat = utc_time
        self.last_transaction_heartbeat = utc_time
        self.needs_reconciliation = False
        self.last_recovery_time = utc_time
        self.disconnect_reason = None
        # Clear any pre-recovery quotes from the post-recovery freshness set
        self._fresh_after_recovery = {
            inst
            for inst, quote in self._quotes.items()
            if quote.time >= utc_time and quote.tradeable
        }

    def ingest_pricing_chunk(self, chunk: Mapping[str, Any]) -> tuple[str, Any]:
        chunk_type = str(chunk.get("type", "")).upper()
        if chunk_type == "HEARTBEAT":
            hb = HeartbeatEvent(stream_name="pricing", time=parse_rfc3339(chunk["time"]))
            if self.last_pricing_heartbeat is None or hb.time > self.last_pricing_heartbeat:
                self.last_pricing_heartbeat = hb.time
            if not self.needs_reconciliation:
                self.pricing_state = StreamState.CONNECTED
            self._heartbeats.append(hb)
            return "HEARTBEAT", hb
        if chunk_type == "PRICE":
            quote = PriceQuote.from_v20(chunk)
            self._quotes[quote.instrument] = quote
            if self.last_pricing_heartbeat is None or quote.time > self.last_pricing_heartbeat:
                self.last_pricing_heartbeat = quote.time
            if not self.needs_reconciliation:
                self.pricing_state = StreamState.CONNECTED
            if self.last_recovery_time is not None and quote.time >= self.last_recovery_time and quote.tradeable:
                self._fresh_after_recovery.add(quote.instrument)
            return "PRICE", quote
        raise ValueError(f"Unsupported pricing stream message type: {chunk_type!r}")

    def ingest_transaction_chunk(self, chunk: Mapping[str, Any]) -> tuple[str, Any]:
        chunk_type = str(chunk.get("type", "")).upper()
        if chunk_type == "HEARTBEAT":
            hb_tx_id = str(chunk["lastTransactionID"]) if chunk.get("lastTransactionID") else None
            hb = HeartbeatEvent(
                stream_name="transactions",
                time=parse_rfc3339(chunk["time"]),
                last_transaction_id=hb_tx_id,
            )
            if self.last_transaction_heartbeat is None or hb.time > self.last_transaction_heartbeat:
                self.last_transaction_heartbeat = hb.time
            if hb_tx_id is not None and int(hb_tx_id) > int(self.last_transaction_id):
                # Heartbeat reports a newer transaction ID than we processed -> gap detected
                self.needs_reconciliation = True
                self.disconnect_reason = (
                    f"Transaction gap detected in heartbeat: cursor={self.last_transaction_id}, "
                    f"heartbeat={hb_tx_id}"
                )
            elif not self.needs_reconciliation:
                self.transaction_state = StreamState.CONNECTED
            self._heartbeats.append(hb)
            return "HEARTBEAT", hb

        tx = TransactionEvent.from_v20(chunk)
        if self.last_transaction_heartbeat is None or tx.time > self.last_transaction_heartbeat:
            self.last_transaction_heartbeat = tx.time
        if not self.needs_reconciliation:
            self.transaction_state = StreamState.CONNECTED
        self._advance_cursor(tx.transaction_id)
        return "TRANSACTION", tx

    def check_heartbeat_health(self, *, now: datetime) -> bool:
        """Detect heartbeat timeouts and flip stream state to STALE_HEARTBEAT if expired."""
        utc_now = parse_rfc3339(now)
        healthy = True
        if self.last_pricing_heartbeat is not None:
            age = (utc_now - self.last_pricing_heartbeat).total_seconds()
            if age > self._heartbeat_timeout_seconds:
                self.pricing_state = StreamState.STALE_HEARTBEAT
                self.needs_reconciliation = True
                self.disconnect_reason = f"Pricing heartbeat stale ({age:.1f}s > {self._heartbeat_timeout_seconds}s)"
                self._fresh_after_recovery.clear()
                healthy = False
        if self.last_transaction_heartbeat is not None:
            age = (utc_now - self.last_transaction_heartbeat).total_seconds()
            if age > self._heartbeat_timeout_seconds:
                self.transaction_state = StreamState.STALE_HEARTBEAT
                self.needs_reconciliation = True
                self.disconnect_reason = (
                    f"Transaction heartbeat stale ({age:.1f}s > {self._heartbeat_timeout_seconds}s)"
                )
                self._fresh_after_recovery.clear()
                healthy = False
        return healthy

    def check_order_readiness(self, instrument: str, *, now: datetime) -> tuple[bool, Optional[str], Optional[str]]:
        """Validate stream health, post-recovery snapshot reconciliation, and quote freshness."""
        utc_now = parse_rfc3339(now)
        inst = instrument.upper()

        if self._block_orders_on_disconnect:
            if self.needs_reconciliation:
                return (
                    False,
                    "STREAM_RECONCILIATION_REQUIRED",
                    f"Orders blocked pending snapshot and transaction reconciliation ({self.disconnect_reason or 'stream disconnected'}).",
                )
            if self.pricing_state != StreamState.CONNECTED or self.transaction_state != StreamState.CONNECTED:
                return (
                    False,
                    "STREAM_NOT_CONNECTED",
                    f"Streams not healthy (pricing={self.pricing_state.value}, transactions={self.transaction_state.value}).",
                )
            if not self.check_heartbeat_health(now=utc_now):
                return (
                    False,
                    "STALE_HEARTBEAT",
                    self.disconnect_reason or "Stream heartbeat timeout detected.",
                )

        quote = self._quotes.get(inst)
        if quote is None:
            return False, "MISSING_QUOTE", f"No pricing quote available for {inst}."

        quote_age = (utc_now - quote.time).total_seconds()
        if quote_age > self._max_quote_age_seconds:
            return (
                False,
                "STALE_QUOTE",
                f"Latest {inst} quote is stale ({quote_age:.2f}s old > max {self._max_quote_age_seconds}s).",
            )
        if quote_age < -5:
            return (
                False,
                "FUTURE_QUOTE_TIMESTAMP",
                f"Quote timestamp for {inst} is ahead of engine clock by {-quote_age:.2f}s.",
            )

        if self._require_fresh_quote_after_recovery and self.last_recovery_time is not None:
            if inst not in self._fresh_after_recovery or quote.time < self.last_recovery_time:
                return (
                    False,
                    "POST_RECOVERY_FRESH_QUOTE_REQUIRED",
                    f"Fresh {inst} quote received at/after recovery ({self.last_recovery_time.isoformat()}) is required before resuming orders.",
                )

        return True, None, None

    def health_snapshot(self) -> StreamHealthSnapshot:
        return StreamHealthSnapshot(
            pricing_state=self.pricing_state,
            transaction_state=self.transaction_state,
            last_pricing_heartbeat=self.last_pricing_heartbeat,
            last_transaction_heartbeat=self.last_transaction_heartbeat,
            last_transaction_id=self.last_transaction_id,
            needs_reconciliation=self.needs_reconciliation,
            last_recovery_time=self.last_recovery_time,
            fresh_quotes_since_recovery=tuple(sorted(self._fresh_after_recovery)),
            disconnect_reason=self.disconnect_reason,
        )

    def _advance_cursor(self, tx_id: str) -> None:
        if int(tx_id) > int(self.last_transaction_id):
            self.last_transaction_id = str(tx_id)
