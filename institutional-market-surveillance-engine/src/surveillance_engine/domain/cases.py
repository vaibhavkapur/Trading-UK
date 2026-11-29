"""Case construction, evidence timeline packaging, and human-review disposition workflow.

Every SurveillanceCase MUST:
1. Contain a non-empty immutable evidence timeline linked to source event IDs.
2. Attach contemporaneous market context snapshots and staleness metadata.
3. Explicitly distinguish an observable surveillance indicator from confirmed misconduct.
"""

from __future__ import annotations

from datetime import datetime
import hashlib
from typing import Any, Dict, List, Optional, Sequence

from surveillance_engine.domain.lifecycle import ImmutableEventTimeline, MarketContextTimeline
from surveillance_engine.domain.models import (
    CaseStatus,
    INDICATOR_DISCLAIMER,
    ReviewDisposition,
    ReviewerAction,
    SurveillanceAlert,
    SurveillanceCase,
    format_utc_timestamp,
    stable_json_digest,
)


def build_case_from_alert(
    alert: SurveillanceAlert,
    timeline: ImmutableEventTimeline,
    market_context: MarketContextTimeline,
    pseudonymize: bool = False,
) -> SurveillanceCase:
    """Create a reviewable case with tamper-evident evidence timeline and market context."""
    events_by_id = timeline.events_by_id()
    supporting_events = [
        events_by_id[eid] for eid in alert.supporting_event_ids if eid in events_by_id
    ]
    supporting_events.sort(key=lambda e: e.sort_key())

    if not supporting_events:
        raise ValueError(
            f"Cannot build SurveillanceCase for alert {alert.alert_id}: supporting evidence timeline is empty"
        )

    evidence_timeline = [evt.to_dict(pseudonymize=pseudonymize) for evt in supporting_events]
    ctx_snaps = market_context.slice_window(
        instrument=alert.instrument,
        start_utc=alert.window_start_utc,
        end_utc=alert.window_end_utc,
    )
    market_context_timeline = [snap.to_dict() for snap in ctx_snaps]

    evidence_digest = stable_json_digest(
        {
            "alert_id": alert.alert_id,
            "config_version": alert.config_version,
            "indicator_type": alert.indicator_type.value,
            "evidence_timeline": evidence_timeline,
            "market_context_timeline": market_context_timeline,
        }
    )

    case_id = "CASE-" + alert.alert_id.replace("ALT-", "")
    return SurveillanceCase(
        case_id=case_id,
        alert=alert,
        status=CaseStatus.OPEN,
        disposition=ReviewDisposition.UNREVIEWED,
        evidence_timeline=evidence_timeline,
        market_context_timeline=market_context_timeline,
        evidence_digest_sha256=evidence_digest,
        created_ts_utc=alert.created_ts_utc,
        updated_ts_utc=alert.created_ts_utc,
        reviewer_actions=[],
        indicator_only=True,
        classification_disclaimer=INDICATOR_DISCLAIMER,
    )


def record_reviewer_disposition(
    case: SurveillanceCase,
    reviewer_id: str,
    disposition: ReviewDisposition,
    rationale: str,
    recorded_ts_utc: datetime,
    correlation_id: str,
) -> ReviewerAction:
    """Record a human reviewer's disposition on a surveillance case.

    Enforces auditability and prevents automated or prototype-level classification
    of an alert as proven market abuse.
    """
    if not reviewer_id or not reviewer_id.strip():
        raise ValueError("reviewer_id must be a non-empty string")
    if not rationale or len(rationale.strip()) < 8:
        raise ValueError("rationale must be at least 8 characters to document human review reasoning")
    if disposition == ReviewDisposition.UNREVIEWED:
        raise ValueError("Cannot record UNREVIEWED as an explicit reviewer disposition")
    if not case.evidence_timeline:
        raise ValueError(f"Case {case.case_id} lacks evidence timeline; review cannot proceed")

    fingerprint = "|".join(
        [
            case.case_id,
            reviewer_id.strip(),
            disposition.value,
            format_utc_timestamp(recorded_ts_utc),
            correlation_id,
            str(len(case.reviewer_actions)),
        ]
    )
    action_id = "ACT-" + hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()[:12].upper()

    action = ReviewerAction(
        action_id=action_id,
        case_id=case.case_id,
        reviewer_id=reviewer_id.strip(),
        disposition=disposition,
        rationale=rationale.strip(),
        recorded_ts_utc=recorded_ts_utc,
        correlation_id=correlation_id,
        confirmed_misconduct=False,
    )
    case.reviewer_actions.append(action)
    case.disposition = disposition
    case.updated_ts_utc = recorded_ts_utc
    if disposition == ReviewDisposition.NEEDS_ADDITIONAL_CONTEXT:
        case.status = CaseStatus.IN_REVIEW
    else:
        case.status = CaseStatus.CLOSED
    return action


def build_reviewer_queue(
    cases: Sequence[SurveillanceCase],
    status_filter: Optional[CaseStatus] = None,
) -> List[Dict[str, Any]]:
    """Produce a prioritized reviewer queue ordered by severity, score, and timestamp."""
    severity_rank = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
    filtered = [c for c in cases if status_filter is None or c.status == status_filter]
    filtered.sort(
        key=lambda c: (
            0 if c.status != CaseStatus.CLOSED else 1,
            severity_rank.get(c.alert.severity.value, 9),
            -c.alert.score,
            c.created_ts_utc,
            c.case_id,
        )
    )
    return [
        {
            "case_id": c.case_id,
            "alert_id": c.alert.alert_id,
            "indicator_type": c.alert.indicator_type.value,
            "severity": c.alert.severity.value,
            "score": str(c.alert.score),
            "confidence": str(c.alert.confidence),
            "entity_key": c.alert.entity_key,
            "instrument": c.alert.instrument,
            "status": c.status.value,
            "disposition": c.disposition.value,
            "evidence_event_count": len(c.evidence_timeline),
            "indicator_only": c.indicator_only,
            "summary": c.alert.summary,
        }
        for c in filtered
    ]
