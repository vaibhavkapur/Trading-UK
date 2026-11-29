"""Market data snapshot, WebSocket streaming subscription, reset, reconnect, and fixture fallback."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from saxo_engine.adapters.mock_sim import parse_snapshot_dict
from saxo_engine.audit import AuditRecorder, new_correlation_id
from saxo_engine.config import SimCapabilitiesConfig, StreamingConfig
from saxo_engine.domain.exceptions import MarketDataUnavailableError
from saxo_engine.domain.models import (
    DataEntitlement,
    InstrumentKey,
    OrderBook,
    PriceLevel,
    QuoteSnapshot,
    StreamDelta,
    StreamTraceEvent,
)
from saxo_engine.domain.money import Clock, parse_utc_timestamp, to_decimal, utc_now
from saxo_engine.ports.broker import SaxoRestPort, SaxoStreamPort


@dataclass
class SubscriptionRecord:
    reference_id: str
    key: InstrumentKey
    context_id: str
    using_fixture_fallback: bool = False


class StreamingSubscriptionManager:
    """Manages REST snapshots, WebSocket delta streaming, resets, reconnects, and fixture fallback."""

    def __init__(
        self,
        *,
        rest_port: SaxoRestPort,
        stream_port: SaxoStreamPort,
        streaming_config: StreamingConfig,
        sim_capabilities: SimCapabilitiesConfig,
        fallback_snapshots: Optional[Dict[InstrumentKey, QuoteSnapshot]] = None,
        clock: Clock = utc_now,
        audit: Optional[AuditRecorder] = None,
        on_book_updated: Optional[Callable[[OrderBook], None]] = None,
    ) -> None:
        self._rest = rest_port
        self._stream = stream_port
        self._config = streaming_config
        self._capabilities = sim_capabilities
        self._fallback_snapshots = dict(fallback_snapshots or {})
        self._clock = clock
        self._audit = audit
        self._on_book_updated = on_book_updated

        self._context_counter = 0
        self._context_id: Optional[str] = None
        self._subscriptions: Dict[str, SubscriptionRecord] = {}
        self._books: Dict[InstrumentKey, OrderBook] = {}
        self._trace: List[StreamTraceEvent] = []
        self._reconnect_count = 0
        self._reset_count = 0
        self._backoff_schedule: List[float] = []

    @property
    def context_id(self) -> Optional[str]:
        return self._context_id

    @property
    def reconnect_count(self) -> int:
        return self._reconnect_count

    @property
    def reset_count(self) -> int:
        return self._reset_count

    @property
    def backoff_schedule(self) -> Tuple[float, ...]:
        return tuple(self._backoff_schedule)

    @property
    def trace(self) -> Tuple[StreamTraceEvent, ...]:
        return tuple(self._trace)

    def get_book(self, key: InstrumentKey) -> Optional[OrderBook]:
        return self._books.get(key)

    def all_books(self) -> Dict[InstrumentKey, OrderBook]:
        return dict(self._books)

    def connect(self, *, correlation_id: Optional[str] = None) -> str:
        corr_id = correlation_id or new_correlation_id("ws")
        self._context_counter += 1
        self._context_id = f"sim-ctx-{self._context_counter:03d}"
        self._stream.connect(self._context_id, correlation_id=corr_id)
        self._record_trace(
            corr_id,
            "WS_CONNECTED",
            "_session",
            None,
            None,
            f"Connected WebSocket streaming session with ContextId={self._context_id}",
        )
        return self._context_id

    def fetch_snapshot_with_fallback(
        self,
        key: InstrumentKey,
        *,
        correlation_id: Optional[str] = None,
        preserve_reset_count: int = 0,
    ) -> OrderBook:
        """Fetch REST snapshot; fall back to explicitly labelled synthetic fixture when SIM lacks data."""
        corr_id = correlation_id or new_correlation_id("snap")
        try:
            snap = self._rest.get_infoprice_snapshot(key, correlation_id=corr_id)
            book = OrderBook.from_snapshot(snap, reset_count=preserve_reset_count)
            self._books[key] = book
            self._notify_book(book)
            self._record_trace(
                corr_id,
                "SNAPSHOT_LOADED",
                "_rest",
                key.canonical_id,
                book.last_sequence,
                f"Loaded {book.source} snapshot (bid={book.best_bid}, ask={book.best_ask})",
            )
            return book
        except MarketDataUnavailableError as exc:
            if (
                self._config.allow_fixture_fallback
                and key.asset_type in self._capabilities.fixture_fallback_asset_types
                and key in self._fallback_snapshots
            ):
                fixture_snap = self._fallback_snapshots[key]
                labelled_snap = QuoteSnapshot(
                    key=fixture_snap.key,
                    currency=fixture_snap.currency,
                    source="FIXTURE_FALLBACK",
                    entitlement=DataEntitlement.FIXTURE_FALLBACK,
                    is_synthetic=True,
                    fixture_label=fixture_snap.fixture_label or "synthetic-fallback",
                    sequence=fixture_snap.sequence,
                    timestamp_utc=self._clock(),
                    bids=fixture_snap.bids,
                    asks=fixture_snap.asks,
                )
                book = OrderBook.from_snapshot(labelled_snap, reset_count=preserve_reset_count)
                self._books[key] = book
                self._notify_book(book)
                self._record_trace(
                    corr_id,
                    "FIXTURE_FALLBACK_ACTIVATED",
                    "_fixture",
                    key.canonical_id,
                    book.last_sequence,
                    (
                        f"SIM market data unavailable ({exc}); activated labelled fixture "
                        f"'{labelled_snap.fixture_label}' (bid={book.best_bid}, ask={book.best_ask})"
                    ),
                )
                return book
            raise

    def subscribe(
        self,
        reference_id: str,
        key: InstrumentKey,
        *,
        correlation_id: Optional[str] = None,
    ) -> OrderBook:
        """Subscribe to an instrument's streaming price updates with automatic snapshot bootstrap."""
        corr_id = correlation_id or new_correlation_id("sub")
        if self._context_id is None:
            self.connect(correlation_id=corr_id)
        assert self._context_id is not None

        existing_resets = self._books[key].reset_count if key in self._books else 0
        try:
            snap = self._stream.subscribe_infoprices(
                self._context_id, reference_id, key, correlation_id=corr_id
            )
            book = OrderBook.from_snapshot(snap, reset_count=existing_resets)
            self._books[key] = book
            self._notify_book(book)
            self._subscriptions[reference_id] = SubscriptionRecord(
                reference_id=reference_id,
                key=key,
                context_id=self._context_id,
                using_fixture_fallback=False,
            )
            self._record_trace(
                corr_id,
                "SUBSCRIPTION_ACTIVE",
                reference_id,
                key.canonical_id,
                book.last_sequence,
                f"Subscribed {key.canonical_id} via {book.source} (bid={book.best_bid}, ask={book.best_ask})",
            )
            return book
        except MarketDataUnavailableError:
            book = self.fetch_snapshot_with_fallback(
                key, correlation_id=corr_id, preserve_reset_count=existing_resets
            )
            self._subscriptions[reference_id] = SubscriptionRecord(
                reference_id=reference_id,
                key=key,
                context_id=self._context_id,
                using_fixture_fallback=True,
            )
            return book

    def process_frames(
        self,
        frames: Optional[Iterable[Dict[str, Any]]] = None,
        *,
        correlation_id: Optional[str] = None,
    ) -> List[StreamTraceEvent]:
        """Consume streaming frames, applying deltas and recovering from resets and disconnects."""
        corr_id = correlation_id or new_correlation_id("stream")
        source_frames = frames if frames is not None else self._stream.iter_frames()
        start_idx = len(self._trace)

        for frame in source_frames:
            ftype = frame.get("frame_type")
            if ftype == "heartbeat":
                self._record_trace(
                    corr_id,
                    "WS_HEARTBEAT",
                    str(frame.get("reference_id", "_heartbeat")),
                    None,
                    None,
                    f"Heartbeat received at {frame.get('timestamp_utc')}",
                )
            elif ftype == "delta":
                self._handle_delta_frame(frame, correlation_id=corr_id)
            elif ftype == "control_reset":
                self._handle_reset_frame(frame, correlation_id=corr_id)
            elif ftype == "control_disconnect":
                self._handle_disconnect_frame(frame, correlation_id=corr_id)
            else:
                self._record_trace(
                    corr_id,
                    "WS_UNKNOWN_FRAME",
                    str(frame.get("reference_id", "unknown")),
                    None,
                    None,
                    f"Ignored unknown frame type {ftype!r}",
                )

        return self._trace[start_idx:]

    def _handle_delta_frame(self, frame: Dict[str, Any], *, correlation_id: str) -> None:
        ref_id = str(frame["reference_id"])
        key = InstrumentKey.from_raw(int(frame["uic"]), str(frame["asset_type"]))
        seq = int(frame["sequence"])
        ts = parse_utc_timestamp(frame["timestamp_utc"])
        bid_updates = tuple(
            PriceLevel(
                price=to_decimal(u["price"], field_name="bid_update.price"),
                size=to_decimal(u["size"], field_name="bid_update.size"),
            )
            for u in frame.get("bid_updates", [])
        )
        ask_updates = tuple(
            PriceLevel(
                price=to_decimal(u["price"], field_name="ask_update.price"),
                size=to_decimal(u["size"], field_name="ask_update.size"),
            )
            for u in frame.get("ask_updates", [])
        )
        delta = StreamDelta(
            reference_id=ref_id,
            key=key,
            sequence=seq,
            timestamp_utc=ts,
            bid_updates=bid_updates,
            ask_updates=ask_updates,
        )
        book = self._books.get(key)
        if book is None:
            book = self.fetch_snapshot_with_fallback(key, correlation_id=correlation_id)

        try:
            applied = book.apply_delta(delta)
            if applied:
                self._notify_book(book)
                self._record_trace(
                    correlation_id,
                    "DELTA_APPLIED",
                    ref_id,
                    key.canonical_id,
                    book.last_sequence,
                    f"Applied delta seq={seq} (bid={book.best_bid}, ask={book.best_ask})",
                )
            else:
                self._record_trace(
                    correlation_id,
                    "DELTA_IGNORED_STALE",
                    ref_id,
                    key.canonical_id,
                    seq,
                    f"Ignored stale/duplicate delta seq={seq} <= book seq={book.last_sequence}",
                )
        except ValueError as exc:
            # Sequence gap detected -> perform deterministic subscription reset & snapshot resync
            self._record_trace(
                correlation_id,
                "SEQUENCE_GAP_DETECTED",
                ref_id,
                key.canonical_id,
                seq,
                f"{exc}; triggering deterministic snapshot resync",
            )
            self._reset_subscription_refs([ref_id], reason="sequence_gap", correlation_id=correlation_id)

    def _handle_reset_frame(self, frame: Dict[str, Any], *, correlation_id: str) -> None:
        targets = list(frame.get("target_reference_ids") or self._subscriptions.keys())
        reason = str(frame.get("reason", "Saxo _resetsubscriptions control event"))

        # In replay mode, the frame may carry the fresh post-reset broker snapshot
        post_snap_raw = frame.get("post_reset_snapshot")
        if post_snap_raw and hasattr(self._rest, "set_snapshot"):
            self._rest.set_snapshot(parse_snapshot_dict(post_snap_raw))  # type: ignore[attr-defined]

        self._reset_subscription_refs(targets, reason=reason, correlation_id=correlation_id)

    def _reset_subscription_refs(
        self, reference_ids: List[str], *, reason: str, correlation_id: str
    ) -> None:
        self._reset_count += 1
        self._record_trace(
            correlation_id,
            "CONTROL_RESET_SUBSCRIPTIONS",
            "_resetsubscriptions",
            None,
            None,
            f"Resetting subscriptions {reference_ids} (reason={reason})",
        )
        for ref_id in reference_ids:
            sub = self._subscriptions.get(ref_id)
            if sub is None:
                continue
            prev_resets = self._books[sub.key].reset_count if sub.key in self._books else 0
            # Drop stale local book before re-syncing from fresh snapshot
            self._books.pop(sub.key, None)
            book = self.subscribe(ref_id, sub.key, correlation_id=correlation_id)
            book.reset_count = prev_resets + 1
            self._notify_book(book)
            self._record_trace(
                correlation_id,
                "SUBSCRIPTION_RESYNCED",
                ref_id,
                sub.key.canonical_id,
                book.last_sequence,
                f"Re-synced book after reset (seq={book.last_sequence}, bid={book.best_bid}, ask={book.best_ask})",
            )

    def _handle_disconnect_frame(self, frame: Dict[str, Any], *, correlation_id: str) -> None:
        reason = str(frame.get("reason", "WebSocket transport disconnected"))
        self._reconnect_count += 1
        backoff = min(
            self._config.initial_backoff_seconds * (2 ** (self._reconnect_count - 1)),
            self._config.max_backoff_seconds,
        )
        self._backoff_schedule.append(backoff)

        self._record_trace(
            correlation_id,
            "WS_DISCONNECTED",
            "_disconnect",
            None,
            None,
            f"Disconnected ({reason}); scheduling reconnect #{self._reconnect_count} (backoff={backoff:.2f}s)",
        )
        if self._reconnect_count > self._config.max_reconnect_attempts:
            raise RuntimeError(
                f"Exceeded max_reconnect_attempts ({self._config.max_reconnect_attempts})"
            )

        self._stream.disconnect()

        # In replay mode, the frame may carry the post-reconnect broker snapshot
        post_snap_raw = frame.get("post_reconnect_snapshot")
        if post_snap_raw and hasattr(self._rest, "set_snapshot"):
            self._rest.set_snapshot(parse_snapshot_dict(post_snap_raw))  # type: ignore[attr-defined]

        # Reconnect with fresh ContextId and re-establish all active subscriptions
        prior_subs = list(self._subscriptions.values())
        self.connect(correlation_id=correlation_id)
        for sub in prior_subs:
            prev_resets = self._books[sub.key].reset_count if sub.key in self._books else 0
            self._books.pop(sub.key, None)
            book = self.subscribe(sub.reference_id, sub.key, correlation_id=correlation_id)
            book.reset_count = prev_resets + 1
            self._notify_book(book)
            self._record_trace(
                correlation_id,
                "RECONNECT_RESUBSCRIBED",
                sub.reference_id,
                sub.key.canonical_id,
                book.last_sequence,
                (
                    f"Re-subscribed after reconnect on ContextId={self._context_id} "
                    f"(seq={book.last_sequence}, bid={book.best_bid}, ask={book.best_ask})"
                ),
            )

    def _notify_book(self, book: OrderBook) -> None:
        if self._on_book_updated is not None:
            self._on_book_updated(book)

    def _record_trace(
        self,
        correlation_id: str,
        event_type: str,
        reference_id: str,
        instrument: Optional[str],
        sequence: Optional[int],
        detail: str,
    ) -> None:
        evt = StreamTraceEvent(
            timestamp_utc=self._clock(),
            correlation_id=correlation_id,
            event_type=event_type,
            reference_id=reference_id,
            instrument=instrument,
            sequence=sequence,
            detail=detail,
            context_id=self._context_id,
        )
        self._trace.append(evt)
        if self._audit is not None:
            self._audit.record(
                correlation_id=correlation_id,
                event_type=event_type,
                outcome="INFO",
                payload=evt.to_dict(),
            )
