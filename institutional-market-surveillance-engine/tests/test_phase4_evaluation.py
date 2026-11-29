"""Phase 4 tests: held-out precision/recall evaluation, optional Project 25/27 adapters,
and end-to-end offline CLI demo & evaluation verification.
"""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from surveillance_engine.adapters.fixtures_loader import (
    load_json_file,
    load_jsonl_events,
    load_market_snapshots,
    normalize_fca_control_order,
    normalize_fix_gateway_event,
)
from surveillance_engine.application.engine import SurveillanceEngine
from surveillance_engine.cli import main as cli_main
from surveillance_engine.domain.lifecycle import build_event_timeline


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestPhase4EvaluationAndIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_json_file(PROJECT_ROOT / "configs" / "surveillance_config_v1.json")
        self.snapshots = load_market_snapshots(PROJECT_ROOT / "fixtures" / "market_context.json")
        self.ground_truth = load_json_file(PROJECT_ROOT / "fixtures" / "ground_truth.json")

    def test_heldout_evaluation_precision_recall_and_zero_benign_high_cancel_fp(self) -> None:
        heldout_events = load_jsonl_events(PROJECT_ROOT / "fixtures" / "heldout_events.jsonl")
        engine = SurveillanceEngine(config=self.config)
        _, report = engine.evaluate(
            raw_events=heldout_events,
            market_snapshots=self.snapshots,
            ground_truth_scenarios=self.ground_truth["heldout"],
            dataset_name="heldout_test",
        )

        self.assertEqual(report.total_scenarios, 9)
        self.assertEqual(report.anomalous_scenarios, 4)
        self.assertEqual(report.benign_scenarios, 5)
        self.assertEqual(report.benign_high_cancel_scenarios, 3)
        self.assertEqual(report.benign_high_cancel_false_positives, 0)
        self.assertAlmostEqual(report.benign_high_cancel_fpr, 0.0, delta=1e-6)
        self.assertAlmostEqual(report.precision, 1.0, delta=1e-6)
        self.assertAlmostEqual(report.recall, 1.0, delta=1e-6)
        self.assertAlmostEqual(report.f1_score, 1.0, delta=1e-6)
        self.assertEqual(set(report.per_indicator.keys()), {"IND-UCR-01", "IND-PST-02", "IND-LAY-03"})

    def test_optional_project_25_and_27_event_source_adapters(self) -> None:
        fix_sample = {
            "cl_ord_id": "ORD-DEMO-001",
            "symbol": "AZN.L",
            "side": "BUY",
            "order_qty": "200",
            "price": "115.20",
            "currency": "GBP",
            "account": "ACC-FIX-01",
            "timestamp_utc": "2026-03-10T09:30:00.000000Z",
        }
        fca_sample = {
            "intent_id": "INT-0001",
            "correlation_id": "CORR-DEMO-0001",
            "strategy_id": "UK-EQ-MM-01",
            "instrument": "AZN.L",
            "side": "BUY",
            "quantity": "100",
            "limit_price": "115.20",
            "currency": "GBP",
            "timestamp_utc": "2026-03-10T09:30:00Z",
        }
        e1 = normalize_fix_gateway_event(fix_sample, seq=1)
        e2 = normalize_fca_control_order(fca_sample, seq=2)
        tl = build_event_timeline([e1, e2])
        self.assertEqual(tl.stats.canonical_events_accepted, 2)
        self.assertEqual(tl.stats.malformed_events_rejected, 0)
        self.assertEqual(tl.events[0].source_system, "PROJECT_25_FIX_GATEWAY")
        self.assertEqual(tl.events[1].source_system, "PROJECT_27_FCA_CONTROL_ENGINE")

    def test_cli_demo_and_evaluate_run_offline_with_zero_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            demo_dir = Path(tmpdir) / "demo"
            eval_dir = Path(tmpdir) / "eval"

            rc_demo = cli_main(["--root", str(PROJECT_ROOT), "demo", "--output-dir", str(demo_dir)])
            self.assertEqual(rc_demo, 0)

            for fname in (
                "demo_summary.json",
                "cases_export.json",
                "heldout_evaluation.json",
                "failure_recovery_report.json",
                "surveillance_store.sqlite3",
                "audit_trail.jsonl",
            ):
                self.assertTrue((demo_dir / fname).exists(), f"Missing demo artifact: {fname}")

            summary = json.loads((demo_dir / "demo_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["demo_replay"]["alerts_generated"], 3)
            self.assertGreaterEqual(len(summary["recorded_dispositions"]), 2)
            self.assertEqual(summary["heldout_evaluation"]["metrics"]["benign_high_cancel_fpr"], 0.0)

            cases = json.loads((demo_dir / "cases_export.json").read_text(encoding="utf-8"))
            self.assertTrue(all(c["indicator_only"] is True for c in cases))
            self.assertTrue(all(len(c["evidence_timeline"]) > 0 for c in cases))

            rc_eval = cli_main(["--root", str(PROJECT_ROOT), "evaluate", "--output-dir", str(eval_dir)])
            self.assertEqual(rc_eval, 0)
            self.assertTrue((eval_dir / "heldout_evaluation.json").exists())


if __name__ == "__main__":
    unittest.main()
