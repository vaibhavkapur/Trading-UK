"""SurveillanceEngine application orchestrator."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from surveillance_engine.domain.cases import (
    build_case_from_alert,
    build_reviewer_queue,
    record_reviewer_disposition,
)
from surveillance_engine.domain.detectors import DetectionDiagnostics, run_all_detectors
from surveillance_engine.domain.evaluation import (
    EvaluationReport,
    evaluate_alerts_against_ground_truth,
)
from surveillance_engine.domain.lifecycle import (
    ImmutableEventTimeline,
    MarketContextTimeline,
    build_event_timeline,
)
from surveillance_engine.domain.models import (
    CaseStatus,
    INDICATOR_DISCLAIMER,
    MarketSnapshot,
    ReviewDisposition,
    ReviewerAction,
    SurveillanceAlert,
    SurveillanceCase,
    format_utc_timestamp,
)
from surveillance_engine.domain.scoring import score_and_deduplicate_findings
from surveillance_engine.ports.interfaces import AuditSinkPort, CaseRepositoryPort


@dataclass(frozen=True)
class ReplayResult:
    """Complete reproducible output of a surveillance replay run."""

    run_id: str
    config_version: str
    correlation_id: str
    dataset_name: str
    timeline: ImmutableEventTimeline
    diagnostics: DetectionDiagnostics
    alerts: Tuple[SurveillanceAlert, ...]
    suppressed_duplicate_alerts: int
    cases: Tuple[SurveillanceCase, ...]
    reviewer_queue: List[Dict[str, Any]]

    def summary_dict(self) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "config_version": self.config_version,
            "correlation_id": self.correlation_id,
            "dataset_name": self.dataset_name,
            "disclaimer": INDICATOR_DISCLAIMER,
            "ingestion_stats": self.timeline.stats.to_dict(),
            "reconstructed_orders": len(self.timeline.orders),
            "alerts_generated": len(self.alerts),
            "suppressed_duplicate_alerts": self.suppressed_duplicate_alerts,
            "benign_suppressions_count": len(self.diagnostics.benign_suppressions),
            "data_quality_observations_count": len(self.diagnostics.data_quality_observations),
            "cases_created": len(self.cases),
            "alerts_by_indicator": _count_by(self.alerts, lambda a: a.indicator_type.value),
            "alerts_by_severity": _count_by(self.alerts, lambda a: a.severity.value),
            "benign_suppressions": list(self.diagnostics.benign_suppressions),
            "data_quality_observations": list(self.diagnostics.data_quality_observations),
            "rejected_records": list(self.timeline.rejected_records),
        }


class SurveillanceEngine:
    """Coordinates deterministic replay, alerting, case evidence, and human dispositions."""

    def __init__(
        self,
        config: Dict[str, Any],
        repository: Optional[CaseRepositoryPort] = None,
        audit_sink: Optional[AuditSinkPort] = None,
    ) -> None:
        self._config = config
        self._repository = repository
        self._audit_sink = audit_sink

    @property
    def config_version(self) -> str:
        return str(self._config.get("config_version", "1.0.0"))

    def replay(
        self,
        raw_events: Iterable[Any],
        market_snapshots: Sequence[MarketSnapshot],
        dataset_name: str = "unnamed_replay",
        correlation_id: str = "CORR-REPLAY-001",
    ) -> ReplayResult:
        privacy_cfg = self._config.get("privacy_and_retention", {})
        forbidden_pii = set(privacy_cfg.get("forbidden_pii_fields", [])) or None
        pseudonymize = bool(privacy_cfg.get("pseudonymize_identifiers_in_exports", False))
        stale_sec = float(
            self._config.get("timestamp_semantics", {}).get("stale_market_context_seconds", 5.0)
        )

        timeline = build_event_timeline(raw_events, forbidden_pii_fields=forbidden_pii)
        market_ctx = MarketContextTimeline(market_snapshots, stale_threshold_seconds=stale_sec)

        findings, diagnostics = run_all_detectors(
            timeline=timeline,
            market_context=market_ctx,
            config=self._config,
        )
        alerts, suppressed_dupes = score_and_deduplicate_findings(
            findings=findings,
            market_context=market_ctx,
            config=self._config,
        )
        cases = [
            build_case_from_alert(
                alert=alert,
                timeline=timeline,
                market_context=market_ctx,
                pseudonymize=pseudonymize,
            )
            for alert in alerts
        ]

        run_seed = "|".join(
            [
                self.config_version,
                dataset_name,
                correlation_id,
                str(timeline.stats.canonical_events_accepted),
                ",".join(a.alert_id for a in alerts),
            ]
        )
        run_id = "RUN-" + hashlib.sha256(run_seed.encode("utf-8")).hexdigest()[:12].upper()
        queue = build_reviewer_queue(cases)

        result = ReplayResult(
            run_id=run_id,
            config_version=self.config_version,
            correlation_id=correlation_id,
            dataset_name=dataset_name,
            timeline=timeline,
            diagnostics=diagnostics,
            alerts=tuple(alerts),
            suppressed_duplicate_alerts=suppressed_dupes,
            cases=tuple(cases),
            reviewer_queue=queue,
        )

        if self._repository is not None:
            run_record = result.summary_dict()
            run_record["created_ts_utc"] = format_utc_timestamp(datetime.now(timezone.utc))
            self._repository.save_run(run_record)
            for case in cases:
                self._repository.save_case(case)

        if self._audit_sink is not None:
            self._audit_sink.record(
                event_type="SURVEILLANCE_REPLAY_COMPLETED",
                correlation_id=correlation_id,
                payload={
                    "run_id": run_id,
                    "config_version": self.config_version,
                    "dataset_name": dataset_name,
                    "ingestion_stats": timeline.stats.to_dict(),
                    "alerts_generated": len(alerts),
                    "suppressed_duplicate_alerts": suppressed_dupes,
                    "case_ids": [c.case_id for c in cases],
                },
            )

        return result

    def record_disposition(
        self,
        case: SurveillanceCase,
        reviewer_id: str,
        disposition: ReviewDisposition,
        rationale: str,
        recorded_ts_utc: Optional[datetime] = None,
        correlation_id: str = "CORR-REVIEW-001",
    ) -> ReviewerAction:
        ts = recorded_ts_utc or datetime.now(timezone.utc)
        action = record_reviewer_disposition(
            case=case,
            reviewer_id=reviewer_id,
            disposition=disposition,
            rationale=rationale,
            recorded_ts_utc=ts,
            correlation_id=correlation_id,
        )
        if self._repository is not None:
            self._repository.save_reviewer_action(case, action)
        if self._audit_sink is not None:
            self._audit_sink.record(
                event_type="REVIEWER_DISPOSITION_RECORDED",
                correlation_id=correlation_id,
                payload={
                    "case_id": case.case_id,
                    "alert_id": case.alert.alert_id,
                    "action_id": action.action_id,
                    "reviewer_id": action.reviewer_id,
                    "disposition": action.disposition.value,
                    "case_status": case.status.value,
                    "confirmed_misconduct": action.confirmed_misconduct,
                },
            )
        return action

    def evaluate(
        self,
        raw_events: Iterable[Any],
        market_snapshots: Sequence[MarketSnapshot],
        ground_truth_scenarios: Sequence[Dict[str, Any]],
        dataset_name: str = "heldout_evaluation",
        correlation_id: str = "CORR-EVAL-001",
    ) -> Tuple[ReplayResult, EvaluationReport]:
        replay_result = self.replay(
            raw_events=raw_events,
            market_snapshots=market_snapshots,
            dataset_name=dataset_name,
            correlation_id=correlation_id,
        )
        report = evaluate_alerts_against_ground_truth(
            alerts=replay_result.alerts,
            ground_truth_scenarios=ground_truth_scenarios,
            dataset_name=dataset_name,
            config_version=self.config_version,
        )
        if self._audit_sink is not None:
            self._audit_sink.record(
                event_type="EVALUATION_COMPLETED",
                correlation_id=correlation_id,
                payload={
                    "dataset_name": dataset_name,
                    "config_version": self.config_version,
                    "precision": report.precision,
                    "recall": report.recall,
                    "f1_score": report.f1_score,
                    "false_positive_rate": report.false_positive_rate,
                    "benign_high_cancel_fpr": report.benign_high_cancel_fpr,
                },
            )
        return replay_result, report

    def get_reviewer_queue(self, status: Optional[CaseStatus] = None) -> List[Dict[str, Any]]:
        if self._repository is None:
            return []
        cases = self._repository.list_cases(status=status)
        return build_reviewer_queue(cases, status_filter=status)


def _count_by(items: Sequence[Any], key_fn: Any) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for item in items:
        k = str(key_fn(item))
        counts[k] = counts.get(k, 0) + 1
    return dict(sorted(counts.items()))
