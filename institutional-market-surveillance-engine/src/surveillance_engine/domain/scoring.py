"""Alert scoring, severity classification, confidence adjustment, and deduplication."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
import hashlib
from typing import Any, Dict, List, Sequence, Tuple

from surveillance_engine.domain.lifecycle import MarketContextTimeline
from surveillance_engine.domain.models import (
    AlertSeverity,
    DetectorFinding,
    INDICATOR_DISCLAIMER,
    SCORE_QUANTUM,
    SurveillanceAlert,
    format_utc_timestamp,
    to_decimal,
)


def score_and_deduplicate_findings(
    findings: Sequence[DetectorFinding],
    market_context: MarketContextTimeline,
    config: Dict[str, Any],
) -> Tuple[List[SurveillanceAlert], int]:
    """Score detector findings, attach market context, and deduplicate overlapping windows.

    Returns (deduplicated_alerts, suppressed_duplicate_count).
    """
    config_version = str(config.get("config_version", "1.0.0"))
    scoring_cfg = config.get("scoring", {})
    dedupe_window_seconds = int(scoring_cfg.get("deduplication_window_seconds", 120))
    min_alert_score = to_decimal(scoring_cfg.get("min_alert_score", "35.00"), SCORE_QUANTUM)
    missing_id_penalty = to_decimal(scoring_cfg.get("missing_identifier_confidence_penalty", "0.25"))
    stale_ctx_penalty = to_decimal(scoring_cfg.get("stale_context_confidence_penalty", "0.15"))

    bands = scoring_cfg.get("severity_bands", {})
    high_thr = to_decimal(bands.get("HIGH", "80.00"), SCORE_QUANTUM)
    med_thr = to_decimal(bands.get("MEDIUM", "60.00"), SCORE_QUANTUM)

    # Canonical ordering guarantees identical deduplication regardless of input ordering
    ordered = sorted(
        findings,
        key=lambda f: (
            f.indicator_type.value,
            f.entity_key,
            f.instrument,
            f.window_start_utc,
            f.window_end_utc,
            -f.base_score,
            f.supporting_event_ids,
        ),
    )

    dedupe_delta = timedelta(seconds=dedupe_window_seconds)
    clusters: List[List[DetectorFinding]] = []

    for finding in ordered:
        placed = False
        for cluster in clusters:
            anchor = cluster[0]
            same_bucket = (
                anchor.indicator_type == finding.indicator_type
                and anchor.entity_key == finding.entity_key
                and anchor.instrument == finding.instrument
            )
            if not same_bucket:
                continue
            cluster_end = max(f.window_end_utc for f in cluster)
            if finding.window_start_utc <= cluster_end + dedupe_delta:
                cluster.append(finding)
                placed = True
                break
        if not placed:
            clusters.append([finding])

    alerts: List[SurveillanceAlert] = []
    suppressed_count = 0

    for cluster in clusters:
        suppressed_count += max(0, len(cluster) - 1)
        # Pick the strongest finding as canonical representative while preserving full evidence union
        rep = max(
            cluster,
            key=lambda f: (
                f.base_score,
                len(f.supporting_event_ids),
                f.window_end_utc,
            ),
        )
        win_start = min(f.window_start_utc for f in cluster)
        win_end = max(f.window_end_utc for f in cluster)
        merged_event_ids = tuple(sorted({eid for f in cluster for eid in f.supporting_event_ids}))
        merged_order_ids = tuple(sorted({oid for f in cluster for oid in f.supporting_order_ids}))
        merged_corr_ids = tuple(sorted({cid for f in cluster for cid in f.correlation_ids}))
        merged_dq = tuple(sorted({note for f in cluster for note in f.data_quality_notes}))
        merged_benign = tuple(sorted({note for f in cluster for note in f.benign_context_notes}))
        merged_scenarios = tuple(sorted({sid for f in cluster for sid in f.scenario_ids}))

        ctx = market_context.lookup(rep.instrument, win_end)
        confidence = rep.confidence
        dq_notes = list(merged_dq)

        if any("missing_identifier" in note for note in merged_dq):
            confidence = max(Decimal("0.20"), confidence - missing_id_penalty)
        if ctx.is_missing:
            confidence = max(Decimal("0.20"), confidence - stale_ctx_penalty)
            dq_notes.append("market_context_missing")
        elif ctx.is_stale:
            confidence = max(Decimal("0.20"), confidence - stale_ctx_penalty)
            dq_notes.append(f"market_context_stale:age_s={round(ctx.age_seconds or 0.0, 3)}")

        confidence = to_decimal(min(Decimal("1.00"), max(Decimal("0.10"), confidence)), SCORE_QUANTUM)
        final_score = to_decimal(min(Decimal("100.00"), max(Decimal("0.00"), rep.base_score)), SCORE_QUANTUM)

        if final_score < min_alert_score:
            continue

        if final_score >= high_thr:
            severity = AlertSeverity.HIGH
        elif final_score >= med_thr:
            severity = AlertSeverity.MEDIUM
        else:
            severity = AlertSeverity.LOW

        dedupe_bucket = int(win_start.timestamp()) // max(1, dedupe_window_seconds)
        dedupe_raw = "|".join(
            [
                rep.indicator_type.value,
                rep.entity_key,
                rep.instrument,
                str(dedupe_bucket),
            ]
        )
        dedupe_key = hashlib.sha256(dedupe_raw.encode("utf-8")).hexdigest()[:16]

        alert_fingerprint = "|".join(
            [
                config_version,
                dedupe_key,
                format_utc_timestamp(win_start),
                ",".join(merged_order_ids),
            ]
        )
        alert_id = "ALT-" + hashlib.sha256(alert_fingerprint.encode("utf-8")).hexdigest()[:12].upper()

        alerts.append(
            SurveillanceAlert(
                alert_id=alert_id,
                dedupe_key=dedupe_key,
                config_version=config_version,
                indicator_type=rep.indicator_type,
                severity=severity,
                score=final_score,
                confidence=confidence,
                entity_key=rep.entity_key,
                instrument=rep.instrument,
                window_start_utc=win_start,
                window_end_utc=win_end,
                created_ts_utc=win_end,
                summary=rep.summary,
                metrics=dict(rep.metrics, merged_findings_in_cluster=len(cluster)),
                supporting_event_ids=merged_event_ids,
                supporting_order_ids=merged_order_ids,
                correlation_ids=merged_corr_ids,
                market_context=ctx,
                data_quality_notes=tuple(sorted(set(dq_notes))),
                benign_context_notes=merged_benign,
                scenario_ids=merged_scenarios,
                indicator_only=True,
                classification_disclaimer=INDICATOR_DISCLAIMER,
            )
        )

    # Sort alerts deterministically by severity/score descending then window_start_utc
    severity_rank = {AlertSeverity.HIGH: 0, AlertSeverity.MEDIUM: 1, AlertSeverity.LOW: 2}
    alerts.sort(
        key=lambda a: (
            severity_rank[a.severity],
            -a.score,
            a.window_start_utc,
            a.alert_id,
        )
    )
    return alerts, suppressed_count
