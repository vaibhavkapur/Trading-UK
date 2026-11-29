"""Phase 3 tests: aggregations, insufficient-data detection, sample-size warnings, and SQLite persistence."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from tca_platform.adapters.sqlite_store import SQLiteTCAStore
from tca_platform.application.service import TCAPipelineService
from tca_platform.domain.config import TCAConfig
from tca_platform.domain.models import DataQualityStatus
from tca_platform.domain.simulator import (
    generate_failure_and_recovery_datasets,
    generate_portfolio_demo_dataset,
)


class TestPhase3ReliabilityAndControls(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = TCAConfig()

    def test_unfilled_order_without_close_price_flagged_as_insufficient_data_not_zero(self) -> None:
        payload = {
            "dataset_name": "missing_close_test",
            "parent_orders": [
                {
                    "parent_order_id": "ORD-UNFILLED-NOCLOSE",
                    "instrument": "THIN.L",
                    "side": "BUY",
                    "target_qty": "1000",
                    "currency": "GBP",
                    "decision_ts": "2026-03-18T09:00:00Z",
                    "arrival_ts": "2026-03-18T09:00:00Z",
                    "completion_ts": "2026-03-18T09:10:00Z",
                    "strategy": "VWAP_PASSIVE",
                    "schedule_id": "S1",
                    "broker": "B1",
                }
            ],
            "child_fills": [
                {
                    "fill_id": "F-THIN-1",
                    "parent_order_id": "ORD-UNFILLED-NOCLOSE",
                    "instrument": "THIN.L",
                    "side": "BUY",
                    "fill_qty": "500",
                    "fill_price": "10.05",
                    "currency": "GBP",
                    "exec_ts": "2026-03-18T09:02:00Z",
                    "venue": "XLON",
                    "fees": {"commission": "1.00"},
                }
            ],
            "market_quotes": [
                {"instrument": "THIN.L", "ts": "2026-03-18T08:59:55Z", "bid": "9.99", "ask": "10.01", "bid_size": "500", "ask_size": "500", "currency": "GBP"}
            ],
            "market_trades": [],
            "fx_rates": [],
        }
        service = TCAPipelineService(config=self.cfg)
        report = service.run_from_payload(payload)
        res = report.parent_results[0]
        self.assertEqual(res.status, DataQualityStatus.INSUFFICIENT_DATA)
        self.assertIsNone(res.implementation_shortfall.opportunity_cost_bps)
        self.assertIsNone(res.implementation_shortfall.total_is_bps)
        self.assertIsNone(res.vwap_slippage_bps)
        self.assertIn("MISSING_CLOSE_FOR_OPPORTUNITY_COST", res.reason_codes)

    def test_aggregations_cover_strategy_venue_size_and_market_conditions(self) -> None:
        dataset = generate_portfolio_demo_dataset(seed=42)
        service = TCAPipelineService(config=self.cfg)
        report = service.run_from_payload(
            dataset,
            schedule_a_id="SCHEDULE_A_AGGRESSIVE_IS",
            schedule_b_id="SCHEDULE_B_PASSIVE_VWAP",
        )
        for dim in ("overall", "schedule", "strategy", "broker", "order_size", "market_condition", "instrument", "currency"):
            self.assertIn(dim, report.aggregations)
            self.assertGreater(len(report.aggregations[dim]), 0)

        # Venue attribution populated across multiple venues
        venues = {v.venue for v in report.venue_attribution}
        self.assertIn("XLON", venues)
        self.assertGreaterEqual(len(venues), 3)

        # Schedule comparison computes deltas cleanly
        self.assertIsNotNone(report.schedule_comparison)
        sc = report.schedule_comparison
        assert sc is not None
        self.assertIsNotNone(sc.delta_total_is_bps)
        self.assertIsNotNone(sc.lower_cost_schedule)

    def test_failure_and_recovery_drill_and_sqlite_audit_persistence(self) -> None:
        faulty, remediated = generate_failure_and_recovery_datasets()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "tca_audit.sqlite3"
            store = SQLiteTCAStore(db_path)
            service = TCAPipelineService(config=self.cfg, store=store)

            r_fault = service.run_from_payload(faulty, run_id="run-fault", correlation_id="corr-test")
            by_id_fault = {p.parent_order_id: p for p in r_fault.parent_results}

            # Lookahead blocked, stale rejected, missing FX flagged, duplicate deduplicated cleanly
            self.assertEqual(by_id_fault["ORD-LOOKAHEAD"].status, DataQualityStatus.INSUFFICIENT_DATA)
            self.assertIn("NO_PRIOR_QUOTE_LOOKAHEAD_BLOCKED", by_id_fault["ORD-LOOKAHEAD"].reason_codes)

            self.assertEqual(by_id_fault["ORD-STALE"].status, DataQualityStatus.INSUFFICIENT_DATA)
            self.assertIn("STALE_QUOTE", by_id_fault["ORD-STALE"].reason_codes)

            self.assertEqual(by_id_fault["ORD-MISSING-FX"].status, DataQualityStatus.INSUFFICIENT_DATA)
            self.assertIn("MISSING_FX_RATE", by_id_fault["ORD-MISSING-FX"].reason_codes)

            # Duplicate replay was deduplicated rather than overfilling/double-counting
            self.assertEqual(by_id_fault["ORD-DUP-REPLAY"].filled_qty, Decimal("2000"))
            self.assertIn("DUPLICATE_FILL_DEDUPLICATED", by_id_fault["ORD-DUP-REPLAY"].reason_codes)

            # Remediated replay recovers all 4 orders to VALID
            r_ok = service.run_from_payload(remediated, run_id="run-ok", correlation_id="corr-test")
            self.assertEqual(r_ok.summary_counts["valid_orders"], 4)
            self.assertEqual(r_ok.summary_counts["insufficient_data_orders"], 0)

            # Verify SQLite persistence and correlation audit trail
            runs = store.list_runs()
            self.assertEqual(len(runs), 2)
            events = store.list_audit_events("run-fault")
            self.assertTrue(any(e["event_type"] == "RUN_STARTED" for e in events))
            self.assertTrue(any(e["event_type"] == "ORDER_QUALITY_FLAG" for e in events))
            self.assertTrue(any(e["event_type"] == "RUN_COMPLETED" for e in events))


if __name__ == "__main__":
    unittest.main()
