"""Validation tests for historical and parametric VaR/ES on known distributions."""

from __future__ import annotations

import math
import random
import unittest
from pathlib import Path
from statistics import NormalDist

from hedge_fund_risk.config import load_config
from hedge_fund_risk.snapshot import (
    build_valuation_snapshot,
    load_market_payload,
    load_positions_payload,
)
from hedge_fund_risk.var_es import (
    compute_var_es_summary,
    historical_var_es_from_losses,
    load_historical_returns,
    parametric_normal_var_es,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestVarAndExpectedShortfall(unittest.TestCase):
    def test_parametric_normal_exact_analytical_values_and_loss_sign(self) -> None:
        """Validate closed-form Normal VaR/ES against N(mu, sigma^2) and positive loss sign."""
        mu = 1000.0  # expected daily gain of £1,000
        sigma = 100000.0
        nd = NormalDist(0.0, 1.0)

        for cl in (0.95, 0.99):
            var_1d, es_1d = parametric_normal_var_es(mu, sigma, cl, horizon_days=1)
            z = nd.inv_cdf(cl)
            expected_var = -mu + z * sigma
            expected_es = -mu + (nd.pdf(z) / (1.0 - cl)) * sigma

            self.assertAlmostEqual(var_1d, expected_var, places=6)
            self.assertAlmostEqual(es_1d, expected_es, places=6)
            self.assertGreater(var_1d, 0.0)
            self.assertGreater(es_1d, var_1d)

        # Verify 10-day horizon scaling (mean scales by h, std scales by sqrt(h))
        var_10d, es_10d = parametric_normal_var_es(0.0, sigma, 0.99, horizon_days=10)
        var_1d_zero, es_1d_zero = parametric_normal_var_es(0.0, sigma, 0.99, horizon_days=1)
        self.assertAlmostEqual(var_10d, var_1d_zero * math.sqrt(10.0), places=6)
        self.assertAlmostEqual(es_10d, es_1d_zero * math.sqrt(10.0), places=6)

    def test_historical_var_es_known_discrete_distribution(self) -> None:
        """Validate exact quantile interpolation and ES on 0..100 loss grid."""
        # Losses 0, 1, 2, ..., 100 (101 points)
        losses = [float(i) for i in range(101)]
        var95, es95 = historical_var_es_from_losses(losses, 0.95, horizon_days=1)
        var99, es99 = historical_var_es_from_losses(losses, 0.99, horizon_days=1)

        # At n=101: idx = 0.95 * 100 = 95.0 -> exact 95.0; idx = 0.99 * 100 = 99.0 -> exact 99.0
        self.assertAlmostEqual(var95, 95.0, places=9)
        self.assertAlmostEqual(var99, 99.0, places=9)
        self.assertGreaterEqual(es95, var95)
        self.assertGreaterEqual(es99, var99)
        self.assertGreater(var99, var95)
        self.assertGreater(es99, es95)

    def test_historical_converges_to_normal_analytical_on_large_sample(self) -> None:
        """Historical VaR/ES on 20,000 draws from N(0, 100^2) matches analytical within 2.5%."""
        rng = random.Random(12345)
        sigma = 100.0
        losses = [rng.gauss(0.0, sigma) for _ in range(20000)]

        h_var95, h_es95 = historical_var_es_from_losses(losses, 0.95)
        p_var95, p_es95 = parametric_normal_var_es(0.0, sigma, 0.95)
        self.assertLess(abs(h_var95 - p_var95) / p_var95, 0.025)
        self.assertLess(abs(h_es95 - p_es95) / p_es95, 0.025)

    def test_portfolio_var_es_euler_reconciliation_and_nonlinear_warning(self) -> None:
        config = load_config(REPO_ROOT / "configs" / "default_risk_config.json")
        pos, _ = load_positions_payload(REPO_ROOT / "fixtures" / "positions.json")
        mkt, _ = load_market_payload(REPO_ROOT / "fixtures" / "market_snapshot.json")
        _, ret_series, _ = load_historical_returns(REPO_ROOT / "fixtures" / "historical_returns.csv")

        snap = build_valuation_snapshot(pos, mkt, config)
        summary = compute_var_es_summary(snap, ret_series, config)

        # Check all metrics satisfy ES >= VaR > 0 and 99% > 95%
        by_key = {(m.method, m.confidence_level): m for m in summary.metrics}
        for method in ("historical", "parametric_normal"):
            m95 = by_key[(method, 0.95)]
            m99 = by_key[(method, 0.99)]
            self.assertGreater(m95.var_gbp, 0.0)
            self.assertGreaterEqual(m95.es_gbp, m95.var_gbp)
            self.assertGreater(m99.var_gbp, m95.var_gbp)
            self.assertGreaterEqual(m99.es_gbp, m99.var_gbp)

        # Euler component VaR sum equals parametric 99% VaR
        param_99 = by_key[("parametric_normal", 0.99)]
        comp_sum = sum(summary.component_var_99_gbp.values())
        self.assertAlmostEqual(comp_sum, param_99.var_gbp, delta=1.0)

        # Nonlinear FTSE put option explicitly surfaced in metadata & warnings
        self.assertIn("UKX_DEC26_P8000", summary.nonlinear_instruments)
        self.assertTrue(summary.assumption_metadata["nonlinear_positions_present"])
        self.assertGreaterEqual(len(summary.nonlinear_warnings), 1)


if __name__ == "__main__":
    unittest.main()
