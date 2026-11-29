"""Tests for daily risk report rendering, reproducibility/replay, and reconciliation."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from hedge_fund_risk.engine import run_daily_risk
from hedge_fund_risk.models import ReportStatus
from hedge_fund_risk.report import (
    render_markdown_report,
    render_terminal_summary,
    report_to_json,
    write_report_bundle,
)
from hedge_fund_risk.storage import RiskAuditStore

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestReportAndReconciliation(unittest.TestCase):
    def _run(self, correlation_id: str) -> object:
        return run_daily_risk(
            config_path=REPO_ROOT / "configs" / "default_risk_config.json",
            positions_path=REPO_ROOT / "fixtures" / "positions.json",
            market_path=REPO_ROOT / "fixtures" / "market_snapshot.json",
            returns_path=REPO_ROOT / "fixtures" / "historical_returns.csv",
            stress_path=REPO_ROOT / "fixtures" / "stress_scenarios.json",
            correlation_id=correlation_id,
        )

    def test_deterministic_replay_produces_identical_risk_numbers(self) -> None:
        r1 = self._run("REPLAY-001")
        r2 = self._run("REPLAY-002")

        self.assertEqual(r1.status, ReportStatus.COMPLETE)
        self.assertEqual(r1.config_hash, r2.config_hash)
        self.assertEqual(r1.input_hashes, r2.input_hashes)
        self.assertEqual(r1.snapshot.nav_gbp, r2.snapshot.nav_gbp)
        self.assertEqual(r1.exposure, r2.exposure)
        self.assertEqual(r1.var_es, r2.var_es)
        self.assertEqual(r1.stress_results, r2.stress_results)
        self.assertEqual(r1.backtest, r2.backtest)

        # Reconciliation checks all pass
        self.assertTrue(r1.reconciliation_checks["valuation_complete"])
        self.assertTrue(r1.reconciliation_checks["nav_reconciled"])
        self.assertTrue(r1.reconciliation_checks["gross_reconciled"])
        self.assertTrue(r1.reconciliation_checks["net_reconciled"])
        self.assertTrue(r1.reconciliation_checks["component_var_euler_reconciled"])

    def test_report_bundle_serialization_and_audit_retrieval(self) -> None:
        report = self._run("REPORT-BUNDLE-001")
        md = render_markdown_report(report)
        term = render_terminal_summary(report)
        raw_json = report_to_json(report)
        parsed = json.loads(raw_json)

        self.assertIn("Daily Portfolio Risk Report", md)
        self.assertIn("Nonlinear Position Limitations", md)
        self.assertIn("Stress Scenarios", md)
        self.assertIn("REPORT-BUNDLE-001", term)
        self.assertEqual(parsed["correlation_id"], "REPORT-BUNDLE-001")
        self.assertEqual(parsed["status"], "COMPLETE")

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            written = write_report_bundle(report, tmp)
            self.assertTrue(written["json"].exists())
            self.assertTrue(written["markdown"].exists())

            store = RiskAuditStore(tmp / "audit.sqlite")
            store.save_report(report)
            loaded = store.get_report_json("REPORT-BUNDLE-001")
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded["config_hash"], report.config_hash)


if __name__ == "__main__":
    unittest.main()
