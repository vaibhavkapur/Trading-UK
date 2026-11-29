"""Phase 3 tests: alert deduplication, evidence timelines, indicator-vs-misconduct guardrails,
stale market context penalty, SQLite persistence, service facade, and failure/recovery drill.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import tempfile
import unittest

from surveillance_engine.adapters.api import SurveillanceServiceFacade
from surveillance_engine.adapters.fixtures_loader import (
    load_json_file,
    load_jsonl_events,
    load_market_snapshots,
)
from surveillance_engine.adapters.sqlite_store import JsonlAuditSink, SqliteCaseRepository
from surveillance_engine.application.engine import SurveillanceEngine
from surveillance_engine.domain.cases import build_case_from_alert, record_reviewer_disposition
from surveillance_engine.domain.lifecycle import MarketContextTimeline, build_event_timeline
from surveillance_engine.domain.models import (
    CaseStatus,
    INDICATOR_DISCLAIMER,
    ReviewDisposition,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestPhase3CasesAndControls(unittest.TestCase):
    def setUp(self) -> None:
        self.config_path = PROJECT_ROOT / "configs" / "surveillance_config_v1.json"
        self.config = load_json_file(self.config_path)
        self.snapshots = load_market_snapshots(PROJECT_ROOT / "fixtures" / "market_context.json")
        self.training_events = load_jsonl_events(PROJECT_ROOT / "fixtures" / "training_events.jsonl")

    def test_every_case_has_evidence_market_context_and_indicator_disclaimer(self) -> None:
        engine = SurveillanceEngine(config=self.config)
        res = engine.replay(self.training_events, self.snapshots, dataset_name="p3")

        self.assertEqual(len(res.cases), 3)
        for case in res.cases:
            self.assertTrue(case.indicator_only)
            self.assertEqual(case.classification_disclaimer, INDICATOR_DISCLAIMER)
            self.assertIn("NOT CONFIRMED MISCONDUCT", case.classification_disclaimer)
            self.assertGreater(len(case.evidence_timeline), 0)
            self.assertGreater(len(case.market_context_timeline), 0)
            self.assertEqual(len(case.evidence_digest_sha256), 64)

    def test_empty_evidence_timeline_is_rejected(self) -> None:
        engine = SurveillanceEngine(config=self.config)
        res = engine.replay(self.training_events, self.snapshots, dataset_name="empty_ev")
        empty_timeline = build_event_timeline([])
        ctx = MarketContextTimeline(self.snapshots)
        with self.assertRaises(ValueError):
            build_case_from_alert(res.alerts[0], empty_timeline, ctx)

    def test_stale_or_missing_market_context_reduces_confidence(self) -> None:
        pst_events = [e for e in self.training_events if e.get("scenario_id") == "TRN-S06-ANOM-PST"]
        engine = SurveillanceEngine(config=self.config)
        fresh = engine.replay(pst_events, self.snapshots, dataset_name="fresh_ctx")
        missing = engine.replay(pst_events, [], dataset_name="missing_ctx")

        self.assertEqual(len(fresh.alerts), 1)
        self.assertEqual(len(missing.alerts), 1)
        self.assertLess(missing.alerts[0].confidence, fresh.alerts[0].confidence)
        self.assertIn("market_context_missing", missing.alerts[0].data_quality_notes)

    def test_reviewer_disposition_persistence_audit_and_guardrails(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "store.sqlite3"
            audit_path = tmp / "audit.jsonl"

            repo = SqliteCaseRepository(db_path)
            audit = JsonlAuditSink(audit_path)
            engine = SurveillanceEngine(config=self.config, repository=repo, audit_sink=audit)

            res = engine.replay(self.training_events, self.snapshots, dataset_name="persist_test")
            target = res.cases[0]

            # Guardrails: empty reviewer or short rationale or UNREVIEWED rejected
            with self.assertRaises(ValueError):
                record_reviewer_disposition(
                    target, "", ReviewDisposition.BENIGN_FALSE_POSITIVE, "Valid rationale text",
                    datetime.now(timezone.utc), "CORR-BAD-1"
                )
            with self.assertRaises(ValueError):
                record_reviewer_disposition(
                    target, "REV-1", ReviewDisposition.BENIGN_FALSE_POSITIVE, "short",
                    datetime.now(timezone.utc), "CORR-BAD-2"
                )
            with self.assertRaises(ValueError):
                record_reviewer_disposition(
                    target, "REV-1", ReviewDisposition.UNREVIEWED, "Valid rationale text",
                    datetime.now(timezone.utc), "CORR-BAD-3"
                )

            # Valid escalation (indicator-only; confirmed_misconduct always False)
            action = engine.record_disposition(
                case=target,
                reviewer_id="REV-LDN-99",
                disposition=ReviewDisposition.ESCALATED_FOR_COMPLIANCE_REVIEW,
                rationale="Reviewed timeline and market context; escalating indicator for compliance inquiry.",
                recorded_ts_utc=datetime(2026, 3, 10, 10, 0, 0, tzinfo=timezone.utc),
                correlation_id="CORR-REV-99",
            )
            self.assertFalse(action.confirmed_misconduct)
            self.assertEqual(target.status, CaseStatus.CLOSED)

            # Reload from SQLite via fresh repository & facade
            facade = SurveillanceServiceFacade(
                db_path=db_path, config_path=self.config_path, audit_path=audit_path
            )
            reloaded = facade.get_case(target.case_id)
            self.assertIsNotNone(reloaded)
            assert reloaded is not None
            self.assertEqual(reloaded["status"], "CLOSED")
            self.assertEqual(reloaded["disposition"], "ESCALATED_FOR_COMPLIANCE_REVIEW")
            self.assertEqual(len(reloaded["reviewer_actions"]), 1)
            self.assertFalse(reloaded["reviewer_actions"][0]["confirmed_misconduct"])

            # Submit second disposition through facade on another case
            second_id = res.cases[1].case_id
            resp = facade.submit_disposition(
                case_id=second_id,
                reviewer_id="REV-LDN-100",
                disposition="NEEDS_ADDITIONAL_CONTEXT",
                rationale="Awaiting L3 venue book replay from trading desk.",
            )
            self.assertEqual(resp["status"], "IN_REVIEW")

            # Missing case returns None / raises KeyError
            self.assertIsNone(facade.get_case("CASE-DOES-NOT-EXIST"))
            with self.assertRaises(KeyError):
                facade.submit_disposition(
                    case_id="CASE-DOES-NOT-EXIST",
                    reviewer_id="REV-1",
                    disposition="BENIGN_FALSE_POSITIVE",
                    rationale="Valid rationale string",
                )

            # Audit trail contains both replay and disposition events
            audit_lines = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
            event_types = {row["event_type"] for row in audit_lines}
            self.assertIn("SURVEILLANCE_REPLAY_COMPLETED", event_types)
            self.assertIn("REVIEWER_DISPOSITION_RECORDED", event_types)

    def test_failure_and_recovery_drill_rejects_bad_records_and_recovers_valid_signal(self) -> None:
        fail_events = load_jsonl_events(PROJECT_ROOT / "fixtures" / "failure_recovery_events.jsonl")
        engine = SurveillanceEngine(config=self.config)
        res = engine.replay(fail_events, self.snapshots, dataset_name="fail_recovery")

        self.assertEqual(res.timeline.stats.raw_events_received, 10)
        self.assertEqual(res.timeline.stats.malformed_events_rejected, 4)
        self.assertEqual(res.timeline.stats.pii_violations_rejected, 1)
        self.assertEqual(res.timeline.stats.duplicates_dropped, 2)
        self.assertEqual(res.timeline.stats.canonical_events_accepted, 4)
        self.assertEqual(len(res.alerts), 1)
        self.assertEqual(res.alerts[0].indicator_type.value, "IND-PST-02")


if __name__ == "__main__":
    unittest.main()
