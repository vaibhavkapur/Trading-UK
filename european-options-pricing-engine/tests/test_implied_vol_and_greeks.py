"""Phase 2 tests: implied-volatility inversion, no-arbitrage bounds, and finite-difference Greek checks."""

from __future__ import annotations

import unittest

from options_engine.models import OptionType, PricingModel
from options_engine.pricing.dispatcher import no_arbitrage_bounds, price_option
from options_engine.pricing.finite_diff import verify_greeks_finite_difference
from options_engine.pricing.implied_vol import solve_implied_volatility
from options_engine.validation import NoArbitrageViolationError, ValidationError


class TestImpliedVolAndGreeks(unittest.TestCase):
    def test_iv_round_trip_bsm_and_black76(self) -> None:
        cases = [
            # (model, S/F, K, T, r, q, true_vol, option_type)
            (PricingModel.BSM, 8200.0, 7400.0, 0.25, 0.045, 0.036, 0.195, OptionType.CALL),
            (PricingModel.BSM, 8200.0, 8200.0, 0.50, 0.045, 0.036, 0.168, OptionType.CALL),
            (PricingModel.BSM, 8200.0, 9000.0, 0.50, 0.045, 0.036, 0.155, OptionType.CALL),
            (PricingModel.BSM, 8200.0, 7800.0, 0.25, 0.045, 0.036, 0.184, OptionType.PUT),
            (PricingModel.BSM, 124.50, 160.0, 0.10, 0.045, 0.019, 0.650, OptionType.CALL),  # High vol OTM
            (PricingModel.BSM, 100.0, 100.0, 2.00, 0.040, 0.015, 0.030, OptionType.PUT),   # Low vol long dated
            (PricingModel.BLACK76, 8220.0, 8200.0, 0.25, 0.045, 0.0, 0.172, OptionType.CALL),
            (PricingModel.BLACK76, 4945.0, 4600.0, 0.75, 0.031, 0.0, 0.225, OptionType.PUT),
        ]
        for model, s, k, t, r, q, true_vol, otype in cases:
            px = price_option(model, s, k, t, r, q, true_vol, otype).price
            iv_out = solve_implied_volatility(model, px, s, k, t, r, q, otype)
            self.assertAlmostEqual(
                iv_out.implied_volatility,
                true_vol,
                places=7,
                msg=f"Round-trip IV failed for {model} {otype} K={k} true_vol={true_vol}",
            )
            self.assertLess(abs(iv_out.price_error), 1e-8)

    def test_iv_rejects_no_arbitrage_bound_violations(self) -> None:
        lo, hi = no_arbitrage_bounds(PricingModel.BSM, 8200.0, 7800.0, 0.25, 0.045, 0.036, OptionType.CALL)
        # Below intrinsic lower bound
        with self.assertRaises(NoArbitrageViolationError):
            solve_implied_volatility(PricingModel.BSM, lo - 5.0, 8200.0, 7800.0, 0.25, 0.045, 0.036, OptionType.CALL)
        # Above upper bound (discounted spot)
        with self.assertRaises(NoArbitrageViolationError):
            solve_implied_volatility(PricingModel.BSM, hi + 1.0, 8200.0, 7800.0, 0.25, 0.045, 0.036, OptionType.CALL)
        # Exactly at upper bound (infinite vol)
        with self.assertRaises(NoArbitrageViolationError):
            solve_implied_volatility(PricingModel.BSM, hi, 8200.0, 7800.0, 0.25, 0.045, 0.036, OptionType.CALL)
        # Exactly at intrinsic lower bound -> zero volatility cleanly returned
        zero_iv = solve_implied_volatility(PricingModel.BSM, lo, 8200.0, 7800.0, 0.25, 0.045, 0.036, OptionType.CALL)
        self.assertEqual(zero_iv.implied_volatility, 0.0)
        self.assertEqual(zero_iv.method, "intrinsic_boundary")

    def test_iv_rejects_expired_or_negative_price(self) -> None:
        with self.assertRaises(ValidationError):
            solve_implied_volatility(PricingModel.BSM, 100.0, 8200.0, 8100.0, 0.0, 0.045, 0.036, OptionType.CALL)
        with self.assertRaises(ValidationError):
            solve_implied_volatility(PricingModel.BSM, -5.0, 8200.0, 8100.0, 0.25, 0.045, 0.036, OptionType.CALL)

    def test_analytic_greeks_agree_with_finite_differences(self) -> None:
        test_vectors = [
            (PricingModel.BSM, 8200.0, 8000.0, 0.50, 0.045, 0.036, 0.18, OptionType.CALL),
            (PricingModel.BSM, 8200.0, 8400.0, 0.50, 0.045, 0.036, 0.18, OptionType.PUT),
            (PricingModel.BSM, 124.50, 125.0, 0.25, 0.045, 0.019, 0.25, OptionType.CALL),
            (PricingModel.BLACK76, 8220.0, 8200.0, 0.25, 0.045, 0.0, 0.17, OptionType.CALL),
            (PricingModel.BLACK76, 4945.0, 4800.0, 0.75, 0.031, 0.0, 0.20, OptionType.PUT),
        ]
        for model, s, k, t, r, q, vol, otype in test_vectors:
            report = verify_greeks_finite_difference(model, s, k, t, r, q, vol, otype)
            self.assertTrue(
                report.all_passed,
                f"Finite-difference Greek mismatch for {model} {otype}: {report.to_dict()}",
            )


if __name__ == "__main__":
    unittest.main()
