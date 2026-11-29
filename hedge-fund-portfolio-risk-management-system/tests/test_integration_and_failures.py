"""Integration, CLI, and failure-mode tests (missing price/FX, stale data, degraded mode)."""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from hedge_fund_risk.cli import main as cli_main
from hedge_fund_risk.config import load_config, parse_config_dict
from hedge_fund_risk.engine import RiskEngine
from hedge_fund_risk.models import ReportStatus
from hedge_fund_risk.snapshot import load_market_payload, load_positions_payload
from hedge_fund_risk.stress import load_stress_scenarios
from hedge_fund_risk.var_es import load_historical_returns

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestIntegrationAndFailures(unittest.TestCase):
    def setUp(self) -> None:
        self.raw_cfg = json.loads(
            (REPO_ROOT / "configs" / "default_risk_config.json").read_text(encoding="utf-8")
        )
        self.config = load_config(REPO_ROOT / "configs" / "default_risk_config.json")
        self.positions, _ = load_positions_payload(REPO_ROOT / "fixtures" / "positions.json")
        self.market, _ = load_market_payload(REPO_ROOT / "fixtures" / "market_snapshot.json")
        self.ret_dates, self.ret_series, _ = load_historical_returns(
            REPO_ROOT / "fixtures" / "historical_returns.csv"
        )
        self.scenarios, _ = load_stress_scenarios(REPO_ROOT / "fixtures" / "stress_scenarios.json")

    def test_missing_price_blocks_report_by_default(self) -> None:
        broken_mkt = copy.deepcopy(self.market)
        broken_mkt["quotes"].pop("AZN.L")

        report = RiskEngine(self.config).run_from_payloads(
            self.positions, broken_mkt, self.ret_dates, self.ret_series, self.scenarios
        )
        self.assertEqual(report.status, ReportStatus.BLOCKED)
        self.assertIn("AZN.L", report.snapshot.missing_prices)
        self.assertIsNone(report.exposure)
        self.assertIsNone(report.var_es)

    def test_missing_fx_blocks_report_by_default(self) -> None:
        broken_mkt = copy.deepcopy(self.market)
        broken_mkt["fx_rates_to_gbp"].pop("USD")

        report = RiskEngine(self.config).run_from_payloads(
            self.positions, broken_mkt, self.ret_dates, self.ret_series, self.scenarios
        )
        self.assertEqual(report.status, ReportStatus.BLOCKED)
        self.assertIn("USD", report.snapshot.missing_fx)
        self.assertIsNone(report.exposure)

    def test_missing_price_marks_incomplete_in_degraded_mode(self) -> None:
        degraded_dict = copy.deepcopy(self.raw_cfg)
        degraded_dict["data_quality"]["block_report_on_missing_data"] = False
        degraded_cfg = parse_config_dict(degraded_dict)

        broken_mkt = copy.deepcopy(self.market)
        broken_mkt["quotes"].pop("NVDA.US")

        report = RiskEngine(degraded_cfg).run_from_payloads(
            self.positions, broken_mkt, self.ret_dates, self.ret_series, self.scenarios
        )
        self.assertEqual(report.status, ReportStatus.INCOMPLETE)
        self.assertIn("NVDA.US", report.snapshot.missing_prices)
        self.assertFalse(report.reconciliation_checks["valuation_complete"])
        self.assertIsNotNone(report.exposure)
        self.assertTrue(
            any("REPORT INCOMPLETE" in d for d in report.uncertainty_disclosures)
        )

    def test_stale_quote_warning_vs_blocking(self) -> None:
        stale_mkt = copy.deepcopy(self.market)
        # 8 hours stale (> 180m threshold)
        stale_mkt["quotes"]["SHEL.L"]["timestamp"] = "2026-06-15T08:00:00+01:00"

        # Default config warns on stale data but completes
        warn_report = RiskEngine(self.config).run_from_payloads(
            self.positions, stale_mkt, self.ret_dates, self.ret_series, self.scenarios
        )
        self.assertEqual(warn_report.status, ReportStatus.COMPLETE)
        self.assertIn("SHEL.L", warn_report.snapshot.stale_quotes)

        # Strict stale-blocking config blocks report
        strict_dict = copy.deepcopy(self.raw_cfg)
        strict_dict["data_quality"]["block_report_on_stale_data"] = True
        strict_cfg = parse_config_dict(strict_dict)
        blocked_report = RiskEngine(strict_cfg).run_from_payloads(
            self.positions, stale_mkt, self.ret_dates, self.ret_series, self.scenarios
        )
        self.assertEqual(blocked_report.status, ReportStatus.BLOCKED)
        self.assertIn("SHEL.L", blocked_report.snapshot.stale_quotes)

    def test_missing_return_series_blocks_report(self) -> None:
        broken_ret = dict(self.ret_series)
        broken_ret.pop("ASML.AS")

        report = RiskEngine(self.config).run_from_payloads(
            self.positions, self.market, self.ret_dates, broken_ret, self.scenarios
        )
        self.assertEqual(report.status, ReportStatus.BLOCKED)
        self.assertIn("ASML.AS", report.status_reason)

    def test_invalid_non_positive_price_blocks_report(self) -> None:
        bad_mkt = copy.deepcopy(self.market)
        bad_mkt["quotes"]["BARC.L"]["price"] = "-1.50"

        report = RiskEngine(self.config).run_from_payloads(
            self.positions, bad_mkt, self.ret_dates, self.ret_series, self.scenarios
        )
        self.assertEqual(report.status, ReportStatus.BLOCKED)
        self.assertIn("BARC.L", report.snapshot.missing_prices)

    def test_cli_demo_and_breach_workflow_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "demo"
            rc = cli_main(["demo", "--output-dir", str(out_dir)])
            self.assertEqual(rc, 0)
            self.assertTrue((out_dir / "daily_risk_report.json").exists())
            self.assertTrue((out_dir / "daily_risk_report.md").exists())
            self.assertTrue((out_dir / "blocked_missing_fx_report.json").exists())
            self.assertTrue((out_dir / "demo_manifest.json").exists())
            self.assertTrue((out_dir / "risk_audit.sqlite").exists())

            manifest = json.loads((out_dir / "demo_manifest.json").read_text(encoding="utf-8"))
            self.assertGreaterEqual(len(manifest["reports_saved"]), 3)
            self.assertGreaterEqual(len(manifest["acknowledged_breaches"]), 1)

            rc_list = cli_main(["list-breaches", "--db", str(out_dir / "risk_audit.sqlite")])
            self.assertEqual(rc_list, 0)


if __name__ == "__main__":
    unittest.main()
