"""Normalized order lifecycle state machine and immutable event timeline.

Guarantees:
- Deterministic ordering by (event_ts_utc, venue_seq, event_id) regardless of arrival order
- Idempotent deduplication by event_id and semantic protocol key
- Strict UTC timestamp and exact Decimal validation
- PII field guard rejecting unmasked personal identifiers
- Explicit tracking of missing account/trader/beneficial-owner identifiers
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from surveillance_engine.domain.models import (
    EventType,
    IngestionStats,
    MarketContextLookup,
    MarketSnapshot,
    OrderEvent,
    OrderLifecycleRecord,
    OrderStatus,
    PRICE_QUANTUM,
    QTY_QUANTUM,
    Side,
    parse_utc_timestamp,
    to_decimal,
)


DEFAULT_FORBIDDEN_PII_FIELDS: Set[str] = {
    "email",
    "national_id",
    "passport_no",
    "phone_number",
    "home_address",
}


class MarketContextTimeline:
    """Read-only chronological index of market snapshots with staleness checks."""

    def __init__(self, snapshots: Sequence[MarketSnapshot], stale_threshold_seconds: float = 5.0) -> None:
        self._stale_threshold_seconds = float(stale_threshold_seconds)
        self._by_instrument: Dict[str, List[MarketSnapshot]] = {}
        for snap in snapshots:
            self._by_instrument.setdefault(snap.instrument, []).append(snap)
        for instrument in self._by_instrument:
            self._by_instrument[instrument].sort(key=lambda s: s.timestamp_utc)

    def lookup(self, instrument: str, at_utc: datetime) -> MarketContextLookup:
        series = self._by_instrument.get(instrument, [])
        if not series:
            return MarketContextLookup(
                snapshot=None,
                age_seconds=None,
                is_stale=True,
                is_missing=True,
            )
        chosen: Optional[MarketSnapshot] = None
        for snap in series:
            if snap.timestamp_utc <= at_utc:
                chosen = snap
            else:
                break
        if chosen is None:
            return MarketContextLookup(
                snapshot=None,
                age_seconds=None,
                is_stale=True,
                is_missing=True,
            )
        age = (at_utc - chosen.timestamp_utc).total_seconds()
        return MarketContextLookup(
            snapshot=chosen,
            age_seconds=age,
            is_stale=age > self._stale_threshold_seconds,
            is_missing=False,
        )

    def slice_window(
        self,
        instrument: str,
        start_utc: datetime,
        end_utc: datetime,
    ) -> List[MarketSnapshot]:
        series = self._by_instrument.get(instrument, [])
        selected: List[MarketSnapshot] = []
        prior: Optional[MarketSnapshot] = None
        for snap in series:
            if snap.timestamp_utc < start_utc:
                prior = snap
            elif snap.timestamp_utc <= end_utc:
                selected.append(snap)
            else:
                break
        if prior is not None:
            return [prior] + selected
        return selected


@dataclass(frozen=True)
class ImmutableEventTimeline:
    """Canonical, deduplicated, chronologically ordered order event log and lifecycle map."""

    events: Tuple[OrderEvent, ...]
    orders: Dict[str, OrderLifecycleRecord]
    stats: IngestionStats
    rejected_records: Tuple[Dict[str, Any], ...]

    def events_by_id(self) -> Dict[str, OrderEvent]:
        return {evt.event_id: evt for evt in self.events}


def normalize_raw_event(
    raw: Dict[str, Any],
    forbidden_pii_fields: Optional[Set[str]] = None,
) -> Tuple[Optional[OrderEvent], Optional[str], bool]:
    """Validate and normalize a raw dictionary into an OrderEvent.

    Returns (event, error_reason, is_pii_violation).
    """
    if not isinstance(raw, dict):
        return None, "Event payload must be a JSON object", False

    pii_fields = forbidden_pii_fields if forbidden_pii_fields is not None else DEFAULT_FORBIDDEN_PII_FIELDS
    present_pii = [k for k in raw.keys() if k.lower() in pii_fields and raw.get(k) not in (None, "")]
    if present_pii:
        return None, f"Forbidden unmasked PII fields present: {', '.join(sorted(present_pii))}", True

    required_fields = (
        "event_id",
        "event_ts_utc",
        "venue",
        "instrument",
        "order_id",
        "event_type",
        "side",
        "quantity",
        "price",
    )
    missing_req = [f for f in required_fields if raw.get(f) in (None, "")]
    if missing_req:
        return None, f"Missing required event fields: {', '.join(missing_req)}", False

    try:
        event_ts = parse_utc_timestamp(str(raw["event_ts_utc"]))
        ingest_ts = (
            parse_utc_timestamp(str(raw["ingest_ts_utc"]))
            if raw.get("ingest_ts_utc") not in (None, "")
            else event_ts
        )
        event_type = EventType(str(raw["event_type"]).upper())
        side = Side(str(raw["side"]).upper())
        quantity = to_decimal(raw["quantity"], QTY_QUANTUM)
        price = to_decimal(raw["price"], PRICE_QUANTUM)
        venue_seq = int(raw.get("venue_seq", 0))
    except (ValueError, TypeError) as exc:
        return None, f"Validation error: {exc}", False

    if quantity < Decimal("0"):
        return None, "Quantity cannot be negative", False
    if price < Decimal("0"):
        return None, "Price cannot be negative", False
    if event_type in (EventType.NEW_ORDER, EventType.PARTIAL_FILL, EventType.FILL) and quantity <= Decimal("0"):
        return None, f"{event_type.value} requires positive quantity", False

    currency = str(raw.get("currency", "GBP")).upper()
    if currency == "GBX":
        return None, "Minor currency unit GBX rejected; normalize prices to major unit GBP before ingestion", False

    def _opt_str(key: str) -> Optional[str]:
        val = raw.get(key)
        if val is None:
            return None
        s = str(val).strip()
        return s if s else None

    event = OrderEvent(
        event_id=str(raw["event_id"]).strip(),
        correlation_id=str(raw.get("correlation_id") or f"CORR-{raw['event_id']}").strip(),
        event_ts_utc=event_ts,
        ingest_ts_utc=ingest_ts,
        venue=str(raw["venue"]).strip().upper(),
        venue_seq=venue_seq,
        instrument=str(raw["instrument"]).strip().upper(),
        order_id=str(raw["order_id"]).strip(),
        event_type=event_type,
        side=side,
        quantity=quantity,
        price=price,
        currency=currency,
        account_id=_opt_str("account_id"),
        trader_id=_opt_str("trader_id"),
        beneficial_owner_id=_opt_str("beneficial_owner_id"),
        desk_id=_opt_str("desk_id"),
        algo_id=_opt_str("algo_id"),
        participant_role=str(raw.get("participant_role") or "AGENCY").strip().upper(),
        counterparty_order_id=_opt_str("counterparty_order_id"),
        execution_id=_opt_str("execution_id"),
        cancel_reason=_opt_str("cancel_reason"),
        scenario_id=_opt_str("scenario_id"),
        source_system=str(raw.get("source_system") or "SYNTHETIC_FIXTURE").strip(),
    )
    return event, None, False


def build_event_timeline(
    raw_events: Iterable[Any],
    forbidden_pii_fields: Optional[Set[str]] = None,
) -> ImmutableEventTimeline:
    """Ingest, validate, deduplicate, deterministically sort, and reconstruct order lifecycles."""
    raw_count = 0
    duplicates_dropped = 0
    malformed_rejected = 0
    pii_rejected = 0
    out_of_order_count = 0

    seen_by_event_id: Dict[str, OrderEvent] = {}
    seen_by_semantic_key: Dict[str, OrderEvent] = {}
    rejected_records: List[Dict[str, Any]] = []
    max_seen_sort_key: Optional[Tuple[datetime, int, str]] = None

    for item in raw_events:
        raw_count += 1
        if isinstance(item, OrderEvent):
            evt = item
            err = None
            is_pii = False
        else:
            evt, err, is_pii = normalize_raw_event(item, forbidden_pii_fields=forbidden_pii_fields)

        if err is not None or evt is None:
            malformed_rejected += 1
            if is_pii:
                pii_rejected += 1
            rejected_records.append(
                {
                    "raw_index": raw_count - 1,
                    "event_id": item.get("event_id") if isinstance(item, dict) else None,
                    "reason": err,
                    "pii_violation": is_pii,
                }
            )
            continue

        sem_key = evt.semantic_dedupe_key()
        existing = seen_by_event_id.get(evt.event_id) or seen_by_semantic_key.get(sem_key)
        if existing is not None:
            duplicates_dropped += 1
            # Keep the earliest-ingested canonical copy deterministically regardless of arrival order
            if (evt.ingest_ts_utc, evt.event_id) < (existing.ingest_ts_utc, existing.event_id):
                seen_by_event_id[existing.event_id] = evt
                seen_by_event_id[evt.event_id] = evt
                seen_by_semantic_key[sem_key] = evt
            continue

        seen_by_event_id[evt.event_id] = evt
        seen_by_semantic_key[sem_key] = evt

        current_key = evt.sort_key()
        if max_seen_sort_key is not None and current_key < max_seen_sort_key:
            out_of_order_count += 1
        else:
            max_seen_sort_key = current_key

    # Canonical deterministic ordering guarantees arrival-order invariance
    accepted: List[OrderEvent] = sorted(
        seen_by_semantic_key.values(),
        key=lambda e: e.sort_key(),
    )

    missing_id_events = sum(1 for e in accepted if e.missing_identifier_fields())
    orders = _reconstruct_order_lifecycles(accepted)

    stats = IngestionStats(
        raw_events_received=raw_count,
        canonical_events_accepted=len(accepted),
        duplicates_dropped=duplicates_dropped,
        out_of_order_reordered=out_of_order_count,
        malformed_events_rejected=malformed_rejected,
        missing_identifier_events=missing_id_events,
        pii_violations_rejected=pii_rejected,
    )
    return ImmutableEventTimeline(
        events=tuple(accepted),
        orders=orders,
        stats=stats,
        rejected_records=tuple(rejected_records),
    )


def _reconstruct_order_lifecycles(events: Sequence[OrderEvent]) -> Dict[str, OrderLifecycleRecord]:
    grouped: Dict[str, List[OrderEvent]] = {}
    for evt in events:
        grouped.setdefault(evt.order_id, []).append(evt)

    records: Dict[str, OrderLifecycleRecord] = {}
    terminal_statuses = {OrderStatus.FILLED, OrderStatus.CANCELED, OrderStatus.REJECTED, OrderStatus.EXPIRED}

    for order_id, order_events in grouped.items():
        first = order_events[0]
        original_qty = first.quantity
        limit_price = first.price
        status = OrderStatus.PENDING_NEW
        filled_qty = Decimal("0.0000")
        canceled_qty = Decimal("0.0000")
        replace_count = 0
        terminal_ts: Optional[datetime] = None
        cancel_reason: Optional[str] = None
        anomalies: List[str] = []

        if first.event_type != EventType.NEW_ORDER:
            anomalies.append(f"orphan_lifecycle_start:{first.event_type.value}")

        account_id = first.account_id
        trader_id = first.trader_id
        beneficial_owner_id = first.beneficial_owner_id
        desk_id = first.desk_id
        algo_id = first.algo_id
        participant_role = first.participant_role

        for evt in order_events:
            # Fill in identifiers if populated on later lifecycle messages
            account_id = account_id or evt.account_id
            trader_id = trader_id or evt.trader_id
            beneficial_owner_id = beneficial_owner_id or evt.beneficial_owner_id
            desk_id = desk_id or evt.desk_id
            algo_id = algo_id or evt.algo_id

            if status in terminal_statuses and evt.event_type != EventType.ACK:
                anomalies.append(f"post_terminal_event:{evt.event_type.value}@{evt.event_id}")

            if evt.event_type == EventType.NEW_ORDER:
                original_qty = evt.quantity
                limit_price = evt.price
                status = OrderStatus.OPEN
            elif evt.event_type == EventType.ACK:
                if status == OrderStatus.PENDING_NEW:
                    status = OrderStatus.OPEN
            elif evt.event_type == EventType.REPLACE:
                replace_count += 1
                if evt.quantity > Decimal("0"):
                    original_qty = evt.quantity
                if evt.price > Decimal("0"):
                    limit_price = evt.price
                if status == OrderStatus.PENDING_NEW:
                    status = OrderStatus.OPEN
            elif evt.event_type == EventType.PARTIAL_FILL:
                filled_qty = to_decimal(filled_qty + evt.quantity, QTY_QUANTUM)
                status = OrderStatus.PARTIALLY_FILLED
            elif evt.event_type == EventType.FILL:
                filled_qty = to_decimal(filled_qty + evt.quantity, QTY_QUANTUM)
                status = OrderStatus.FILLED
                terminal_ts = evt.event_ts_utc
            elif evt.event_type == EventType.CANCEL:
                rem = max(Decimal("0.0000"), to_decimal(original_qty - filled_qty, QTY_QUANTUM))
                canceled_qty = evt.quantity if evt.quantity > Decimal("0") else rem
                status = OrderStatus.CANCELED
                terminal_ts = evt.event_ts_utc
                cancel_reason = evt.cancel_reason or cancel_reason
            elif evt.event_type == EventType.REJECT:
                status = OrderStatus.REJECTED
                terminal_ts = evt.event_ts_utc
            elif evt.event_type == EventType.EXPIRE:
                status = OrderStatus.EXPIRED
                terminal_ts = evt.event_ts_utc

        if filled_qty > original_qty and original_qty > Decimal("0"):
            anomalies.append(f"overfill:{filled_qty}>{original_qty}")

        lifetime_ms: Optional[int] = None
        if terminal_ts is not None:
            delta_ms = int(round((terminal_ts - first.event_ts_utc).total_seconds() * 1000))
            lifetime_ms = max(0, delta_ms)

        missing_fields: List[str] = []
        if not account_id:
            missing_fields.append("account_id")
        if not trader_id:
            missing_fields.append("trader_id")
        if not beneficial_owner_id:
            missing_fields.append("beneficial_owner_id")

        entity_key = next(
            (c for c in (account_id, beneficial_owner_id, trader_id, algo_id) if c),
            f"UNKNOWN_ENTITY:{first.venue}:{first.instrument}",
        )

        records[order_id] = OrderLifecycleRecord(
            order_id=order_id,
            venue=first.venue,
            instrument=first.instrument,
            side=first.side,
            entity_key=entity_key,
            account_id=account_id,
            trader_id=trader_id,
            beneficial_owner_id=beneficial_owner_id,
            desk_id=desk_id,
            algo_id=algo_id,
            participant_role=participant_role,
            original_qty=original_qty,
            limit_price=limit_price,
            currency=first.currency,
            status=status,
            created_ts_utc=first.event_ts_utc,
            last_event_ts_utc=order_events[-1].event_ts_utc,
            terminal_ts_utc=terminal_ts,
            lifetime_ms=lifetime_ms,
            filled_qty=filled_qty,
            canceled_qty=canceled_qty,
            replace_count=replace_count,
            event_ids=tuple(e.event_id for e in order_events),
            cancel_reason=cancel_reason,
            anomalies=tuple(anomalies),
            missing_identifier_fields=tuple(missing_fields),
        )

    return records
