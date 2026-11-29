import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import analyze_sweep  # noqa: E402


class TestAnalyzeSweep(unittest.TestCase):
    def sample_sweep(self):
        return {
            "fixture": "fixtures/xlon_xams_dual_listing.ndjson",
            "points": [
                {
                    "one_way_latency_us": 0,
                    "report": {
                        "attempts_submitted": 10,
                        "attempts_hedged_complete": 9,
                        "one_leg_events": 1,
                        "expected_gross_pnl_eur": 100.0,
                        "realized_net_pnl_eur": 40.0,
                        "total_fees_eur": 15.0,
                        "total_fx_cost_eur": 10.0,
                        "total_unwind_cost_eur": 5.0,
                    },
                },
                {
                    "one_way_latency_us": 1000,
                    "report": {
                        "attempts_submitted": 10,
                        "attempts_hedged_complete": 3,
                        "one_leg_events": 4,
                        "expected_gross_pnl_eur": 100.0,
                        "realized_net_pnl_eur": -10.0,
                        "total_fees_eur": 14.0,
                        "total_fx_cost_eur": 9.0,
                        "total_unwind_cost_eur": 25.0,
                    },
                },
            ],
        }

    def test_breakeven_interpolation(self):
        data = self.sample_sweep()
        summary = analyze_sweep.summarize_sweep(data)
        # 40 -> -10 over [0, 1000] crosses 0 at 800.0 us
        self.assertAlmostEqual(summary["breakeven_one_way_latency_us"], 800.0, places=1)
        self.assertEqual(summary["rows"][0]["capture_pct"], 40.0)
        self.assertEqual(summary["rows"][1]["one_leg_rate_pct"], 40.0)

    def test_cli_reads_and_writes_summary(self):
        data = self.sample_sweep()
        with tempfile.TemporaryDirectory() as tmp:
            in_path = Path(tmp) / "sweep.json"
            out_path = Path(tmp) / "summary.json"
            in_path.write_text(json.dumps(data), encoding="utf-8")
            rc = analyze_sweep.main([str(in_path), "--out-json", str(out_path)])
            self.assertEqual(rc, 0)
            written = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertAlmostEqual(written["breakeven_one_way_latency_us"], 800.0, places=1)

    def test_invalid_payload_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text('{"foo": 1}', encoding="utf-8")
            with self.assertRaises(ValueError):
                analyze_sweep.load_sweep(bad)


if __name__ == "__main__":
    unittest.main()
