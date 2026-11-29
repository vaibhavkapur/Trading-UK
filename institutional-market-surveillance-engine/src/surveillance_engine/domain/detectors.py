"""Deterministic surveillance rule detectors with benign-context safeguards.

Implemented observable indicator rules:
1. IND-UCR-01: Unusual Cancellation Ratio (order-to-cancel burst)
2. IND-PST-02: Potential Self-Trading / Wash-Like Execution Indicator
3. IND-LAY-03: Layering / Spoofing-Like Asymmetric Order-Book Pattern

All rules produce raw DetectorFindings (never confirmed misconduct) and account
for benign market-making, volatility spikes, risk-control mass cancels, and
missing participant identifiers.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from surveillance_engine.domain.features import compute_window_features
from surveillance_engine.domain.lifecycle import ImmutableEventTimeline, MarketContextTimeline
from surveillance_engine.domain.models import (
    DetectorFinding,
    EventType,
    IndicatorType,
    NOTIONAL_QUANTUM,
    OrderEvent,
    OrderLifecycleRecord,
    RATIO_QUANTUM,
    SCORE_QUANTUM,
    Side,
    to_decimal,
)


RISK_CONTROL_CANCEL_REASONS: Set[str] = {
    "KILL_SWITCH",
    "RISK_HALT",
    "SESSION_DISCONNECT",
    "EXCHANGE_HALT",
    "PRE_TRADE_CONTROL",
}


@dataclass(frozen=True)
class DetectionDiagnostics:
    """Audit counts of benign suppressions and data-quality observations."""

    benign_suppressions: Tuple[Dict[str, Any], ...]
    data_quality_observations: Tuple[Dict[str, Any], ...]


def run_all_detectors(
    timeline: ImmutableEventTimeline,
    market_context: MarketContextTimeline,
    config: Dict[str, Any],
) -> Tuple[List[DetectorFinding], DetectionDiagnostics]:
    """Execute all enabled deterministic detectors over the canonical timeline."""
    detectors_cfg = config.get("detectors", {})
    findings: List[DetectorFinding] = []
    suppressions: List[Dict[str, Any]] = []
    dq_observations: List[Dict[str, Any]] = []

    ucr_cfg = detectors_cfg.get("unusual_cancellation_ratio", {})
    if ucr_cfg.get("enabled", True):
        ucr_findings, ucr_suppressions = detect_unusual_cancellation_ratio(
            timeline=timeline,
            market_context=market_context,
            cfg=ucr_cfg,
        )
        findings.extend(ucr_findings)
        suppressions.extend(ucr_suppressions)

    pst_cfg = detectors_cfg.get("potential_self_trading", {})
    if pst_cfg.get("enabled", True):
        pst_findings, pst_dq = detect_potential_self_trading(
            timeline=timeline,
            cfg=pst_cfg,
        )
        findings.extend(pst_findings)
        dq_observations.extend(pst_dq)

    lay_cfg = detectors_cfg.get("layering_like_pattern", {})
    if lay_cfg.get("enabled", True):
        lay_findings, lay_suppressions = detect_layering_like_pattern(
            timeline=timeline,
            market_context=market_context,
            cfg=lay_cfg,
        )
        findings.extend(lay_findings)
        suppressions.extend(lay_suppressions)

    return findings, DetectionDiagnostics(
        benign_suppressions=tuple(suppressions),
        data_quality_observations=tuple(dq_observations),
    )


def detect_unusual_cancellation_ratio(
    timeline: ImmutableEventTimeline,
    market_context: MarketContextTimeline,
    cfg: Dict[str, Any],
) -> Tuple[List[DetectorFinding], List[Dict[str, Any]]]:
    """Detect IND-UCR-01 while mitigating benign high-cancel scenarios."""
    window_seconds = int(cfg.get("window_seconds", 60))
    min_orders = int(cfg.get("min_orders", 8))
    min_cancel_ratio = to_decimal(cfg.get("min_cancel_to_order_ratio", "0.85"), RATIO_QUANTUM)
    max_fill_ratio = to_decimal(cfg.get("max_fill_ratio", "0.10"), RATIO_QUANTUM)
    short_lifetime_ms = int(cfg.get("short_lifetime_ms", 500))
    min_short_share = to_decimal(cfg.get("min_short_lifetime_cancel_share", "0.70"), RATIO_QUANTUM)

    benign_cfg = cfg.get("benign_context", {})
    max_vol_bps = to_decimal(benign_cfg.get("max_volatility_bps_for_standard_threshold", "35.0"))
    vol_cancel_ratio = to_decimal(benign_cfg.get("volatility_elevated_cancel_ratio", "0.97"), RATIO_QUANTUM)
    vol_min_orders = int(benign_cfg.get("volatility_elevated_min_orders", 20))
    mm_roles = set(benign_cfg.get("market_maker_roles", ["REGISTERED_MM", "LIQUIDITY_PROVIDER"]))
    mm_min_orders = int(benign_cfg.get("market_maker_min_orders", 25))
    mm_cancel_ratio = to_decimal(benign_cfg.get("market_maker_min_cancel_ratio", "0.96"), RATIO_QUANTUM)
    mm_max_lifetime_ms = int(benign_cfg.get("market_maker_max_short_lifetime_ms", 150))
    exempt_states = set(
        benign_cfg.get("exempt_market_states", ["AUCTION_OPEN", "AUCTION_CLOSE", "VOLATILITY_INTERRUPTION"])
    )

    events_by_id = timeline.events_by_id()
    features = compute_window_features(
        timeline=timeline,
        window_seconds=window_seconds,
        short_lifetime_ms=short_lifetime_ms,
    )

    findings: List[DetectorFinding] = []
    suppressions: List[Dict[str, Any]] = []
    suppressed_keys: Set[Tuple[str, str, str]] = set()

    for feat in features:
        if feat.order_count < min_orders:
            continue
        if feat.cancel_to_order_ratio < min_cancel_ratio:
            continue
        if feat.fill_to_order_ratio > max_fill_ratio:
            continue
        if feat.short_lifetime_cancel_share < min_short_share:
            continue

        window_events = [events_by_id[eid] for eid in feat.event_ids if eid in events_by_id]
        cancel_events = [e for e in window_events if e.event_type == EventType.CANCEL]

        # 1) Risk-control / kill-switch mass-cancel exemption
        if cancel_events and all((e.cancel_reason or "").upper() in RISK_CONTROL_CANCEL_REASONS for e in cancel_events):
            skey = (feat.entity_key, feat.instrument, "risk_control_mass_cancel")
            if skey not in suppressed_keys:
                suppressed_keys.add(skey)
                suppressions.append(
                    {
                        "indicator_type": IndicatorType.UNUSUAL_CANCELLATION_RATIO.value,
                        "entity_key": feat.entity_key,
                        "instrument": feat.instrument,
                        "reason": "risk_control_mass_cancel",
                        "order_count": feat.order_count,
                        "cancel_to_order_ratio": str(feat.cancel_to_order_ratio),
                    }
                )
            continue

        # 2) Auction / volatility interruption market-state exemption
        ctx = market_context.lookup(feat.instrument, feat.window_end_utc)
        if ctx.snapshot is not None and ctx.snapshot.market_state in exempt_states:
            skey = (feat.entity_key, feat.instrument, f"exempt_state:{ctx.snapshot.market_state}")
            if skey not in suppressed_keys:
                suppressed_keys.add(skey)
                suppressions.append(
                    {
                        "indicator_type": IndicatorType.UNUSUAL_CANCELLATION_RATIO.value,
                        "entity_key": feat.entity_key,
                        "instrument": feat.instrument,
                        "reason": f"exempt_market_state:{ctx.snapshot.market_state}",
                        "order_count": feat.order_count,
                        "cancel_to_order_ratio": str(feat.cancel_to_order_ratio),
                    }
                )
            continue

        # 3) Registered market-maker two-sided quote-refresh mitigation
        is_mm = bool(set(feat.participant_roles).intersection(mm_roles))
        if is_mm:
            two_sided_balanced = feat.side_imbalance_ratio <= Decimal("0.35")
            within_mm_tolerance = (
                feat.order_count < mm_min_orders
                or feat.cancel_to_order_ratio < mm_cancel_ratio
                or (feat.median_order_lifetime_ms is not None and feat.median_order_lifetime_ms > mm_max_lifetime_ms)
            )
            if two_sided_balanced or within_mm_tolerance:
                skey = (feat.entity_key, feat.instrument, "benign_market_maker_quote_refresh")
                if skey not in suppressed_keys:
                    suppressed_keys.add(skey)
                    suppressions.append(
                        {
                            "indicator_type": IndicatorType.UNUSUAL_CANCELLATION_RATIO.value,
                            "entity_key": feat.entity_key,
                            "instrument": feat.instrument,
                            "reason": "benign_market_maker_quote_refresh",
                            "order_count": feat.order_count,
                            "cancel_to_order_ratio": str(feat.cancel_to_order_ratio),
                            "side_imbalance_ratio": str(feat.side_imbalance_ratio),
                        }
                    )
                continue

        # 4) Volatility-spike quote-refresh mitigation
        if ctx.snapshot is not None and ctx.snapshot.volatility_bps > max_vol_bps:
            if feat.order_count < vol_min_orders or feat.cancel_to_order_ratio < vol_cancel_ratio:
                skey = (feat.entity_key, feat.instrument, "benign_high_volatility_repricing")
                if skey not in suppressed_keys:
                    suppressed_keys.add(skey)
                    suppressions.append(
                        {
                            "indicator_type": IndicatorType.UNUSUAL_CANCELLATION_RATIO.value,
                            "entity_key": feat.entity_key,
                            "instrument": feat.instrument,
                            "reason": "benign_high_volatility_repricing",
                            "volatility_bps": str(ctx.snapshot.volatility_bps),
                            "order_count": feat.order_count,
                            "cancel_to_order_ratio": str(feat.cancel_to_order_ratio),
                        }
                    )
                continue

        # Score computation (exact Decimal)
        ratio_excess = max(Decimal("0"), feat.cancel_to_order_ratio - min_cancel_ratio)
        volume_bonus = min(Decimal("18.00"), Decimal(feat.order_count - min_orders) * Decimal("1.50"))
        short_bonus = feat.short_lifetime_cancel_share * Decimal("20.00")
        imbalance_bonus = feat.side_imbalance_ratio * Decimal("12.00")
        base_score = to_decimal(
            Decimal("42.00") + ratio_excess * Decimal("120.00") + volume_bonus + short_bonus + imbalance_bonus,
            SCORE_QUANTUM,
        )
        base_score = min(Decimal("96.00"), base_score)

        dq_notes: List[str] = []
        confidence = Decimal("0.90")
        if feat.missing_identifier_ratio > Decimal("0"):
            dq_notes.append(
                f"missing_identifiers_in_window:ratio={feat.missing_identifier_ratio}"
            )
            confidence = max(Decimal("0.40"), confidence - feat.missing_identifier_ratio * Decimal("0.30"))

        corr_ids = tuple(sorted({e.correlation_id for e in window_events}))
        scenario_ids = tuple(sorted({e.scenario_id for e in window_events if e.scenario_id}))

        findings.append(
            DetectorFinding(
                indicator_type=IndicatorType.UNUSUAL_CANCELLATION_RATIO,
                entity_key=feat.entity_key,
                instrument=feat.instrument,
                window_start_utc=feat.window_start_utc,
                window_end_utc=feat.window_end_utc,
                base_score=base_score,
                confidence=to_decimal(confidence, SCORE_QUANTUM),
                summary=(
                    f"Elevated cancellation ratio ({feat.cancel_to_order_ratio}) with "
                    f"{feat.cancel_count}/{feat.order_count} orders canceled and "
                    f"{feat.short_lifetime_cancel_share} short-lived (<={short_lifetime_ms}ms) "
                    f"on {feat.instrument}."
                ),
                metrics={
                    "order_count": feat.order_count,
                    "cancel_count": feat.cancel_count,
                    "fill_count": feat.fill_count + feat.partial_fill_count,
                    "cancel_to_order_ratio": str(feat.cancel_to_order_ratio),
                    "fill_to_order_ratio": str(feat.fill_to_order_ratio),
                    "short_lifetime_cancel_share": str(feat.short_lifetime_cancel_share),
                    "median_order_lifetime_ms": feat.median_order_lifetime_ms,
                    "side_imbalance_ratio": str(feat.side_imbalance_ratio),
                    "missing_identifier_ratio": str(feat.missing_identifier_ratio),
                },
                supporting_event_ids=feat.event_ids,
                supporting_order_ids=feat.order_ids,
                correlation_ids=corr_ids,
                data_quality_notes=tuple(dq_notes),
                benign_context_notes=(),
                scenario_ids=scenario_ids,
            )
        )

    return findings, suppressions


def detect_potential_self_trading(
    timeline: ImmutableEventTimeline,
    cfg: Dict[str, Any],
) -> Tuple[List[DetectorFinding], List[Dict[str, Any]]]:
    """Detect IND-PST-02 while safely handling missing entity identifiers."""
    max_cross_latency_ms = int(cfg.get("max_cross_latency_ms", 2500))
    min_notional = to_decimal(cfg.get("min_self_match_notional_gbp", "1000.00"), NOTIONAL_QUANTUM)
    identity_fields = list(cfg.get("identity_match_fields", ["beneficial_owner_id", "account_id", "trader_id"]))
    distinct_desk_dampener = to_decimal(cfg.get("distinct_desk_dampener", "0.20"))
    allow_inferred_without_ids = bool(cfg.get("allow_inferred_match_without_identifiers", False))

    fills_by_instrument: Dict[str, List[OrderEvent]] = {}
    for evt in timeline.events:
        if evt.event_type in (EventType.FILL, EventType.PARTIAL_FILL):
            fills_by_instrument.setdefault(evt.instrument, []).append(evt)

    findings: List[DetectorFinding] = []
    dq_observations: List[Dict[str, Any]] = []
    seen_pairs: Set[Tuple[str, str]] = set()

    for instrument in sorted(fills_by_instrument.keys()):
        fills = fills_by_instrument[instrument]
        buys = [f for f in fills if f.side == Side.BUY]
        sells = [f for f in fills if f.side == Side.SELL]

        for b in buys:
            b_rec = timeline.orders.get(b.order_id)
            for s in sells:
                if b.order_id == s.order_id:
                    continue
                pair_key = tuple(sorted((b.event_id, s.event_id)))
                if pair_key in seen_pairs:
                    continue

                latency_ms = abs(int(round((b.event_ts_utc - s.event_ts_utc).total_seconds() * 1000)))
                if latency_ms > max_cross_latency_ms:
                    continue

                explicit_link = (
                    (b.counterparty_order_id is not None and b.counterparty_order_id == s.order_id)
                    or (s.counterparty_order_id is not None and s.counterparty_order_id == b.order_id)
                    or (b.execution_id is not None and b.execution_id == s.execution_id)
                )
                price_match = b.price == s.price
                if not (explicit_link or price_match):
                    continue

                s_rec = timeline.orders.get(s.order_id)

                matched_fields: List[str] = []
                b_has_any_id = False
                s_has_any_id = False
                missing_fields_pair: Set[str] = set()

                for field_name in identity_fields:
                    b_val = _resolve_field(b, b_rec, field_name)
                    s_val = _resolve_field(s, s_rec, field_name)
                    if b_val:
                        b_has_any_id = True
                    else:
                        missing_fields_pair.add(f"buy:{field_name}")
                    if s_val:
                        s_has_any_id = True
                    else:
                        missing_fields_pair.add(f"sell:{field_name}")
                    if b_val and s_val and b_val == s_val:
                        matched_fields.append(f"{field_name}={b_val}")

                if not b_has_any_id or not s_has_any_id:
                    seen_pairs.add(pair_key)
                    dq_observations.append(
                        {
                            "indicator_type": IndicatorType.POTENTIAL_SELF_TRADING.value,
                            "instrument": instrument,
                            "buy_order_id": b.order_id,
                            "sell_order_id": s.order_id,
                            "reason": "missing_identifiers_prevents_self_match_attribution",
                            "missing_fields": sorted(missing_fields_pair),
                        }
                    )
                    if not allow_inferred_without_ids:
                        continue

                if not matched_fields:
                    continue

                matched_qty = min(b.quantity, s.quantity)
                matched_notional = to_decimal(matched_qty * b.price, NOTIONAL_QUANTUM)
                if matched_notional < min_notional:
                    continue

                seen_pairs.add(pair_key)

                b_desk = _resolve_field(b, b_rec, "desk_id")
                s_desk = _resolve_field(s, s_rec, "desk_id")
                b_algo = _resolve_field(b, b_rec, "algo_id")
                s_algo = _resolve_field(s, s_rec, "algo_id")
                distinct_desks = bool(b_desk and s_desk and b_desk != s_desk and b_algo != s_algo)

                # Base score scales with match specificity, explicit link, and notional
                score = Decimal("52.00")
                if explicit_link:
                    score += Decimal("15.00")
                score += Decimal(len(matched_fields)) * Decimal("7.00")
                if matched_notional >= Decimal("10000.00"):
                    score += Decimal("10.00")
                elif matched_notional >= Decimal("5000.00"):
                    score += Decimal("5.00")

                benign_notes: List[str] = []
                if distinct_desks:
                    score = score * (Decimal("1.00") - distinct_desk_dampener)
                    benign_notes.append(
                        f"distinct_desks_and_algos:{b_desk}/{b_algo}_vs_{s_desk}/{s_algo}"
                    )

                base_score = min(Decimal("96.00"), to_decimal(score, SCORE_QUANTUM))
                confidence = Decimal("0.92") if explicit_link else Decimal("0.78")
                dq_notes: List[str] = []
                if missing_fields_pair:
                    dq_notes.append(
                        f"partial_identifiers_missing:{','.join(sorted(missing_fields_pair))}"
                    )
                    confidence = max(Decimal("0.45"), confidence - Decimal("0.12"))

                entity_key = (
                    (b_rec.entity_key if b_rec else b.entity_key())
                    if b_has_any_id
                    else (s_rec.entity_key if s_rec else s.entity_key())
                )

                # Gather full lifecycle events for both buy and sell orders for evidence timeline
                support_event_ids: List[str] = []
                for oid in (b.order_id, s.order_id):
                    rec = timeline.orders.get(oid)
                    if rec is not None:
                        support_event_ids.extend(rec.event_ids)
                if b.event_id not in support_event_ids:
                    support_event_ids.append(b.event_id)
                if s.event_id not in support_event_ids:
                    support_event_ids.append(s.event_id)
                support_event_ids = sorted(set(support_event_ids))

                win_start = min(b.event_ts_utc, s.event_ts_utc)
                win_end = max(b.event_ts_utc, s.event_ts_utc)
                corr_ids = tuple(sorted({b.correlation_id, s.correlation_id}))
                scenario_ids = tuple(sorted({sid for sid in (b.scenario_id, s.scenario_id) if sid}))

                findings.append(
                    DetectorFinding(
                        indicator_type=IndicatorType.POTENTIAL_SELF_TRADING,
                        entity_key=entity_key,
                        instrument=instrument,
                        window_start_utc=win_start,
                        window_end_utc=win_end,
                        base_score=base_score,
                        confidence=to_decimal(confidence, SCORE_QUANTUM),
                        summary=(
                            f"Potential self-match between BUY {b.order_id} and SELL {s.order_id} "
                            f"on {instrument} for {matched_qty} @ {b.price} {b.currency} "
                            f"(notional {matched_notional} {b.currency}; matched {', '.join(matched_fields)})."
                        ),
                        metrics={
                            "buy_order_id": b.order_id,
                            "sell_order_id": s.order_id,
                            "matched_quantity": str(matched_qty),
                            "matched_price": str(b.price),
                            "matched_notional": str(matched_notional),
                            "currency": b.currency,
                            "cross_latency_ms": latency_ms,
                            "explicit_counterparty_link": explicit_link,
                            "matched_identity_fields": matched_fields,
                            "distinct_desks": distinct_desks,
                        },
                        supporting_event_ids=tuple(support_event_ids),
                        supporting_order_ids=tuple(sorted({b.order_id, s.order_id})),
                        correlation_ids=corr_ids,
                        data_quality_notes=tuple(dq_notes),
                        benign_context_notes=tuple(benign_notes),
                        scenario_ids=scenario_ids,
                    )
                )

    return findings, dq_observations


def detect_layering_like_pattern(
    timeline: ImmutableEventTimeline,
    market_context: MarketContextTimeline,
    cfg: Dict[str, Any],
) -> Tuple[List[DetectorFinding], List[Dict[str, Any]]]:
    """Detect IND-LAY-03: asymmetric multi-level resting orders canceled right after opposite-side fill."""
    window_seconds = int(cfg.get("window_seconds", 45))
    min_layered_orders = int(cfg.get("min_layered_orders", 4))
    min_distinct_levels = int(cfg.get("min_distinct_price_levels", 3))
    min_qty_ratio = to_decimal(cfg.get("min_layer_to_exec_qty_ratio", "3.0"), RATIO_QUANTUM)
    max_cancel_after_fill_ms = int(cfg.get("max_cancel_after_fill_ms", 3000))
    min_non_exec_cancel_ratio = to_decimal(cfg.get("min_non_exec_cancel_ratio", "0.80"), RATIO_QUANTUM)

    window_delta = timedelta(seconds=window_seconds)
    cancel_delta = timedelta(milliseconds=max_cancel_after_fill_ms)

    # Group orders and fills by (entity_key, instrument)
    fills_grouped: Dict[Tuple[str, str], List[OrderEvent]] = {}
    orders_grouped: Dict[Tuple[str, str], List[OrderLifecycleRecord]] = {}

    for rec in timeline.orders.values():
        orders_grouped.setdefault((rec.entity_key, rec.instrument), []).append(rec)
    for evt in timeline.events:
        if evt.event_type in (EventType.FILL, EventType.PARTIAL_FILL):
            rec = timeline.orders.get(evt.order_id)
            ekey = rec.entity_key if rec else evt.entity_key()
            fills_grouped.setdefault((ekey, evt.instrument), []).append(evt)

    findings: List[DetectorFinding] = []
    suppressions: List[Dict[str, Any]] = []

    for (entity_key, instrument) in sorted(fills_grouped.keys()):
        entity_orders = orders_grouped.get((entity_key, instrument), [])
        for fill_evt in fills_grouped[(entity_key, instrument)]:
            fill_ts = fill_evt.event_ts_utc
            opposite_side = Side.SELL if fill_evt.side == Side.BUY else Side.BUY
            lookback_start = fill_ts - window_delta
            cancel_deadline = fill_ts + cancel_delta

            # Candidate non-executing layered orders placed on opposite side before the fill
            layered_candidates = [
                rec
                for rec in entity_orders
                if rec.side == opposite_side
                and lookback_start <= rec.created_ts_utc <= fill_ts
                and rec.filled_qty == Decimal("0")
            ]

            if len(layered_candidates) < min_layered_orders:
                continue

            distinct_levels = {rec.limit_price for rec in layered_candidates}
            if len(distinct_levels) < min_distinct_levels:
                continue

            layered_qty = sum((rec.original_qty for rec in layered_candidates), Decimal("0"))
            qty_ratio = to_decimal(layered_qty / fill_evt.quantity, RATIO_QUANTUM)
            if qty_ratio < min_qty_ratio:
                continue

            rapidly_canceled = [
                rec
                for rec in layered_candidates
                if rec.terminal_ts_utc is not None
                and rec.canceled_qty > Decimal("0")
                and fill_ts <= rec.terminal_ts_utc <= cancel_deadline
            ]
            cancel_ratio = to_decimal(
                Decimal(len(rapidly_canceled)) / Decimal(len(layered_candidates)),
                RATIO_QUANTUM,
            )
            if cancel_ratio < min_non_exec_cancel_ratio:
                continue

            # Benign symmetric two-sided quoting check for registered market makers
            fill_order_rec = timeline.orders.get(fill_evt.order_id)
            is_mm = (
                fill_order_rec is not None
                and fill_order_rec.participant_role in {"REGISTERED_MM", "LIQUIDITY_PROVIDER"}
            )
            same_side_resting = [
                rec
                for rec in entity_orders
                if rec.side == fill_evt.side
                and rec.order_id != fill_evt.order_id
                and lookback_start <= rec.created_ts_utc <= fill_ts
            ]
            same_side_qty = sum((rec.original_qty for rec in same_side_resting), Decimal("0"))
            if is_mm and same_side_qty > Decimal("0") and layered_qty < same_side_qty * Decimal("3.0"):
                suppressions.append(
                    {
                        "indicator_type": IndicatorType.LAYERING_LIKE_PATTERN.value,
                        "entity_key": entity_key,
                        "instrument": instrument,
                        "reason": "benign_symmetric_mm_ladder_requote",
                        "layered_qty": str(layered_qty),
                        "same_side_qty": str(same_side_qty),
                    }
                )
                continue

            # Risk-control mass cancel check
            if all((rec.cancel_reason or "").upper() in RISK_CONTROL_CANCEL_REASONS for rec in rapidly_canceled):
                suppressions.append(
                    {
                        "indicator_type": IndicatorType.LAYERING_LIKE_PATTERN.value,
                        "entity_key": entity_key,
                        "instrument": instrument,
                        "reason": "risk_control_mass_cancel",
                    }
                )
                continue

            cancel_latencies_ms = [
                int(round((rec.terminal_ts_utc - fill_ts).total_seconds() * 1000))
                for rec in rapidly_canceled
                if rec.terminal_ts_utc is not None
            ]
            avg_cancel_after_fill_ms = (
                round(sum(cancel_latencies_ms) / len(cancel_latencies_ms), 2)
                if cancel_latencies_ms
                else 0.0
            )

            score = Decimal("54.00")
            score += min(Decimal("16.00"), Decimal(len(distinct_levels) - min_distinct_levels + 1) * Decimal("4.00"))
            score += min(Decimal("16.00"), (qty_ratio - min_qty_ratio) * Decimal("2.50"))
            score += cancel_ratio * Decimal("12.00")
            base_score = min(Decimal("97.00"), to_decimal(score, SCORE_QUANTUM))

            supporting_event_ids: List[str] = []
            supporting_order_ids: List[str] = [fill_evt.order_id]
            if fill_order_rec is not None:
                supporting_event_ids.extend(fill_order_rec.event_ids)
            else:
                supporting_event_ids.append(fill_evt.event_id)
            for rec in layered_candidates:
                supporting_order_ids.append(rec.order_id)
                supporting_event_ids.extend(rec.event_ids)

            events_by_id = timeline.events_by_id()
            support_events = [events_by_id[eid] for eid in set(supporting_event_ids) if eid in events_by_id]
            support_events.sort(key=lambda e: e.sort_key())

            win_start = support_events[0].event_ts_utc
            win_end = support_events[-1].event_ts_utc
            corr_ids = tuple(sorted({e.correlation_id for e in support_events}))
            scenario_ids = tuple(sorted({e.scenario_id for e in support_events if e.scenario_id}))

            missing_any = any(rec.missing_identifier_fields for rec in layered_candidates)
            dq_notes: List[str] = []
            confidence = Decimal("0.88")
            if missing_any:
                dq_notes.append("missing_identifiers_on_layered_orders")
                confidence = Decimal("0.68")

            findings.append(
                DetectorFinding(
                    indicator_type=IndicatorType.LAYERING_LIKE_PATTERN,
                    entity_key=entity_key,
                    instrument=instrument,
                    window_start_utc=win_start,
                    window_end_utc=win_end,
                    base_score=base_score,
                    confidence=to_decimal(confidence, SCORE_QUANTUM),
                    summary=(
                        f"Layering-like asymmetric pattern on {instrument}: {len(layered_candidates)} "
                        f"non-executing {opposite_side.value} orders across {len(distinct_levels)} price levels "
                        f"(qty ratio {qty_ratio}x vs {fill_evt.side.value} fill {fill_evt.order_id}), "
                        f"with {len(rapidly_canceled)}/{len(layered_candidates)} canceled within "
                        f"{avg_cancel_after_fill_ms}ms after fill."
                    ),
                    metrics={
                        "exec_order_id": fill_evt.order_id,
                        "exec_side": fill_evt.side.value,
                        "exec_quantity": str(fill_evt.quantity),
                        "exec_price": str(fill_evt.price),
                        "layered_side": opposite_side.value,
                        "layered_order_count": len(layered_candidates),
                        "distinct_price_levels": len(distinct_levels),
                        "layered_total_qty": str(layered_qty),
                        "layer_to_exec_qty_ratio": str(qty_ratio),
                        "rapidly_canceled_count": len(rapidly_canceled),
                        "non_exec_cancel_ratio": str(cancel_ratio),
                        "avg_cancel_after_fill_ms": avg_cancel_after_fill_ms,
                    },
                    supporting_event_ids=tuple(e.event_id for e in support_events),
                    supporting_order_ids=tuple(sorted(set(supporting_order_ids))),
                    correlation_ids=corr_ids,
                    data_quality_notes=tuple(dq_notes),
                    benign_context_notes=(),
                    scenario_ids=scenario_ids,
                )
            )

    return findings, suppressions


def _resolve_field(
    event: OrderEvent,
    record: Optional[OrderLifecycleRecord],
    field_name: str,
) -> Optional[str]:
    val = getattr(event, field_name, None)
    if val:
        return str(val)
    if record is not None:
        rec_val = getattr(record, field_name, None)
        if rec_val:
            return str(rec_val)
    return None
