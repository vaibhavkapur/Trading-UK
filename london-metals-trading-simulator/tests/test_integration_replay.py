"""End-to-end integration and offline replay tests via CLI."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from lme_sim.cli import main as cli_main

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestIntegrationReplay(unittest.TestCase):
    def test_validate_fixtures_cli(self) -> None:
        rc = cli_main(["validate-fixtures"])
        self.assertEqual(rc, 0)

    def test_offline_copper_spread_demo_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_json = Path(tmpdir) / "demo_report.json"
            db_path = str(Path(tmpdir) / "demo.db")
            rc = cli_main(
                [
                    "demo",
                    "--output-json",
                    str(out_json),
                    "--db",
                    db_path,
                    "--backend",
                    "sqlite",
                ]
            )
            self.assertEqual(rc, 0)
            self.assertTrue(out_json.exists())

            report = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertTrue(report["ledger_summary"]["reconciled"])
            self.assertEqual(report["ledger_summary"]["reconciliation_diff_usd"], "0.00")

            alert_codes = {a["code"] for a in report["alerts"]}
            self.assertIn("PARTIAL_SPREAD_LEG_IMBALANCE", alert_codes)
            self.assertIn("DUPLICATE_ORDER_RECONCILED", alert_codes)
            self.assertIn("INVALID_PROMPT_DATE", alert_codes)

            # Ensure all 4 stress scenarios were evaluated
            self.assertEqual(len(report["stress_scenarios"]), 4)


if __name__ == "__main__":
    unittest.main()
