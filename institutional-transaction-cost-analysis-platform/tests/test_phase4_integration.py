"""Phase 4 tests: end-to-end CLI demo, reproducible exports (JSON/CSV/MD/HTML), and determinism."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from tca_platform.cli import main as cli_main

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestPhase4IntegrationAndReporting(unittest.TestCase):
    def test_offline_demo_cli_generates_all_reproducible_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "demo_out"
            rc = cli_main(["--root", str(PROJECT_ROOT), "demo", "--output-dir", str(out_dir)])
            self.assertEqual(rc, 0)

            expected_files = [
                "tca_report.json",
                "tca_report.md",
                "dashboard.html",
                "parent_tca.csv",
                "child_fills_tca.csv",
                "aggregations.csv",
                "tca_store.sqlite3",
                "golden_verification.json",
                "failure_recovery_drill.json",
            ]
            for name in expected_files:
                fpath = out_dir / name
                self.assertTrue(fpath.exists(), f"Missing expected artifact: {name}")
                self.assertGreater(fpath.stat().st_size, 0, f"Empty artifact: {name}")

            report_json = json.loads((out_dir / "tca_report.json").read_text(encoding="utf-8"))
            self.assertEqual(report_json["metadata"]["reporting_currency"], "GBP")
            self.assertEqual(report_json["metadata"]["summary_counts"]["total_orders"], 16)
            self.assertEqual(report_json["metadata"]["summary_counts"]["valid_orders"], 16)
            self.assertIsNotNone(report_json["schedule_comparison"])

            golden = json.loads((out_dir / "golden_verification.json").read_text(encoding="utf-8"))
            self.assertTrue(golden["passed"])

            html_text = (out_dir / "dashboard.html").read_text(encoding="utf-8")
            self.assertIn("SCHEDULE_A_AGGRESSIVE_IS", html_text)
            self.assertIn("SCHEDULE_B_PASSIVE_VWAP", html_text)
            self.assertIn("<svg", html_text)

            md_text = (out_dir / "tca_report.md").read_text(encoding="utf-8")
            self.assertIn("Sample-Selection & Causal Inference Limitations", md_text)

    def test_golden_check_cli_command_exits_zero(self) -> None:
        rc = cli_main(["--root", str(PROJECT_ROOT), "golden-check"])
        self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
