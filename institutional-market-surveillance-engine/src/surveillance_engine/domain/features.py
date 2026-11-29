"""Deterministic rolling-window feature extraction for order-flow surveillance."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from statistics import median
from typing import Dict, List, Optional, Sequence, Tuple

from surveillance_engine.domain.lifecycle import ImmutableEventTimeline
from surveillance_engine.domain.models import (
    EventType,
    OrderEvent,
    OrderLifecycleRecord,
    QTY_QUANTUM,
    RATIO_QUANTUM,
    Side,
    WindowFeatureSnapshot,
    to_decimal,
)


def compute_window_features(
    timeline: ImmutableEventTimeline,
    window_seconds: int = 60,
    short_lifetime_ms: int = 500,
) -> List[WindowFeatureSnapshot]:
    """Compute event-anchored rolling window features per (entity_key, instrument).

    Operates strictly over the deduplicated, canonically ordered timeline so
    out-of-order arrivals and duplicate messages yield identical feature values.
    """
    grouped: Dict[Tuple[str, str], List[OrderEvent]] = {}
    for evt in timeline.events:
        rec = timeline.orders.get(evt.order_id)
        entity_key = rec.entity_key if rec is not None else evt.entity_key()
        grouped.setdefault((entity_key, evt.instrument), []).append(evt)

    window_delta = timedelta(seconds=window_seconds)
    snapshots: List[WindowFeatureSnapshot] = []

    for (entity_key, instrument) in sorted(grouped.keys()):
        series = grouped[(entity_key, instrument)]
        # Anchor windows on cancel/fill/new activity peaks; emit one snapshot per unique window slice
        seen_slices: set = set()
        left = 0
        for right, anchor_evt in enumerate(series):
            win_start = anchor_evt.event_ts_utc - window_delta
            while left < right and series[left].event_ts_utc < win_start:
                left += 1

            window_events = series[left : right + 1]
            slice_key = (window_events[0].event_id, window_events[-1].event_id, len(window_events))
            if slice_key in seen_slices:
                continue
            seen_slices.add(slice_key)

            snap = _summarize_window(
                entity_key=entity_key,
                instrument=instrument,
                window_events=window_events,
                orders=timeline.orders,
                short_lifetime_ms=short_lifetime_ms,
            )
            snapshots.append(snap)

    return snapshots


def _summarize_window(
    entity_key: str,
    instrument: str,
    window_events: Sequence[OrderEvent],
    orders: Dict[str, OrderLifecycleRecord],
    short_lifetime_ms: int,
) -> WindowFeatureSnapshot:
    new_order_ids: List[str] = []
    cancel_order_ids: List[str] = []
    fill_count = 0
    partial_fill_count = 0
    replace_count = 0
    buy_qty = Decimal("0.0000")
    sell_qty = Decimal("0.0000")
    buy_levels: set = set()
    sell_levels: set = set()
    missing_id_events = 0
    roles: set = set()
    lifetimes_ms: List[int] = []
    short_cancel_count = 0
    order_ids_seen: List[str] = []
    order_ids_set: set = set()

    for evt in window_events:
        if evt.order_id not in order_ids_set:
            order_ids_set.add(evt.order_id)
            order_ids_seen.append(evt.order_id)

        rec = orders.get(evt.order_id)
        if rec is not None:
            roles.add(rec.participant_role)
            if rec.missing_identifier_fields:
                missing_id_events += 1
        elif evt.missing_identifier_fields():
            missing_id_events += 1
            roles.add(evt.participant_role)
        else:
            roles.add(evt.participant_role)

        if evt.event_type == EventType.NEW_ORDER:
            new_order_ids.append(evt.order_id)
            if evt.side == Side.BUY:
                buy_qty = to_decimal(buy_qty + evt.quantity, QTY_QUANTUM)
                buy_levels.add(evt.price)
            else:
                sell_qty = to_decimal(sell_qty + evt.quantity, QTY_QUANTUM)
                sell_levels.add(evt.price)
        elif evt.event_type == EventType.CANCEL:
            cancel_order_ids.append(evt.order_id)
            if rec is not None and rec.lifetime_ms is not None:
                lifetimes_ms.append(rec.lifetime_ms)
                if rec.lifetime_ms <= short_lifetime_ms:
                    short_cancel_count += 1
        elif evt.event_type == EventType.FILL:
            fill_count += 1
        elif evt.event_type == EventType.PARTIAL_FILL:
            partial_fill_count += 1
        elif evt.event_type == EventType.REPLACE:
            replace_count += 1

    order_count = len(new_order_ids)
    cancel_count = len(cancel_order_ids)
    total_fills = fill_count + partial_fill_count

    if order_count > 0:
        cancel_ratio = to_decimal(Decimal(cancel_count) / Decimal(order_count), RATIO_QUANTUM)
        fill_ratio = to_decimal(Decimal(total_fills) / Decimal(order_count), RATIO_QUANTUM)
    else:
        cancel_ratio = Decimal("0.000000")
        fill_ratio = Decimal("0.000000")

    if cancel_count > 0:
        short_share = to_decimal(Decimal(short_cancel_count) / Decimal(cancel_count), RATIO_QUANTUM)
    else:
        short_share = Decimal("0.000000")

    total_qty = buy_qty + sell_qty
    if total_qty > Decimal("0"):
        side_imbalance = to_decimal(abs(buy_qty - sell_qty) / total_qty, RATIO_QUANTUM)
    else:
        side_imbalance = Decimal("0.000000")

    missing_ratio = (
        to_decimal(Decimal(missing_id_events) / Decimal(len(window_events)), RATIO_QUANTUM)
        if window_events
        else Decimal("0.000000")
    )

    med_lifetime: Optional[float] = float(median(lifetimes_ms)) if lifetimes_ms else None

    return WindowFeatureSnapshot(
        entity_key=entity_key,
        instrument=instrument,
        window_start_utc=window_events[0].event_ts_utc,
        window_end_utc=window_events[-1].event_ts_utc,
        order_count=order_count,
        cancel_count=cancel_count,
        fill_count=fill_count,
        partial_fill_count=partial_fill_count,
        replace_count=replace_count,
        cancel_to_order_ratio=cancel_ratio,
        fill_to_order_ratio=fill_ratio,
        short_lifetime_cancel_count=short_cancel_count,
        short_lifetime_cancel_share=short_share,
        median_order_lifetime_ms=med_lifetime,
        buy_order_qty=buy_qty,
        sell_order_qty=sell_qty,
        side_imbalance_ratio=side_imbalance,
        distinct_buy_price_levels=len(buy_levels),
        distinct_sell_price_levels=len(sell_levels),
        missing_identifier_ratio=missing_ratio,
        participant_roles=tuple(sorted(roles)),
        event_ids=tuple(e.event_id for e in window_events),
        order_ids=tuple(order_ids_seen),
    )
