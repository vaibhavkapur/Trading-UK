import unittest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import evaluate_baselines  # noqa: E402


class TestEvaluateBaselines(unittest.TestCase):
    def _sample_report(self):
        return {
            "config_version": "1.0.0-offline-sim",
            "smart_net_price": {
                "overall_fill_rate_pct": 100.0,
                "avg_impl_shortfall_bps": 2.1,
                "total_fees_rep": 120.0,
                "parents": [
                    {
                        "parent_id": "P-1",
                        "target_qty": 1000,
                        "filled_qty": 1000,
                        "reserved_qty": 0,
                        "venue_splits": [
                            {"venue": "CHIX", "filled_qty": 600},
                            {"venue": "XLON", "filled_qty": 400},
                        ],
                    }
                ],
            },
            "naive_best_price": {
                "overall_fill_rate_pct": 45.0,
                "avg_impl_shortfall_bps": 9.8,
                "total_fees_rep": 60.0,
                "parents": [
                    {
                        "parent_id": "P-1",
                        "target_qty": 1000,
                        "filled_qty": 450,
                        "reserved_qty": 0,
                        "venue_splits": [{"venue": "TRQX", "filled_qty": 450}],
                    }
                ],
            },
            "single_primary_venue": {
                "overall_fill_rate_pct": 100.0,
                "avg_impl_shortfall_bps": 8.4,
                "total_fees_rep": 180.0,
                "parents": [
                    {
                        "parent_id": "P-1",
                        "target_qty": 1000,
                        "filled_qty": 1000,
                        "reserved_qty": 0,
                        "venue_splits": [{"venue": "XLON", "filled_qty": 1000}],
                    }
                ],
            },
        }

    def test_valid_report_passes(self):
        ok, errors, summary = evaluate_baselines.evaluate_report(self._sample_report())
        self.assertTrue(ok, msg=errors)
        self.assertAlmostEqual(summary["is_improvement_vs_naive_bps"], 7.7, places=4)
        self.assertAlmostEqual(summary["is_improvement_vs_single_bps"], 6.3, places=4)

    def test_overfill_invariant_violation_fails(self):
        data = self._sample_report()
        data["smart_net_price"]["parents"][0]["reserved_qty"] = 100
        ok, errors, _ = evaluate_baselines.evaluate_report(data)
        self.assertFalse(ok)
        self.assertTrue(any("quantity invariant violated" in e for e in errors))

    def test_worse_sor_shortfall_fails(self):
        data = self._sample_report()
        data["smart_net_price"]["avg_impl_shortfall_bps"] = 12.5
        ok, errors, _ = evaluate_baselines.evaluate_report(data)
        self.assertFalse(ok)
        self.assertTrue(any("worse than Naive" in e for e in errors))


if __name__ == "__main__":
    unittest.main()
