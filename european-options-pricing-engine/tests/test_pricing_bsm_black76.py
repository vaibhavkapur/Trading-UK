"""Phase 1 tests: BSM (with dividend yield & discounting), Black-76, parity, monotonicity, and edge cases."""

from __future__ import annotations

import math
import unittest

from options_engine.models import OptionType, PricingModel
from options_engine.pricing.black76 import price_black76
from options_engine.pricing.bsm import price_bsm
from options_engine.surface.arbitrage import check_put_call_parity


class TestPricingBsmAndBlack76(unittest.TestCase):
    def test_bsm_classic_textbook_values(self) -> None:
        # Independent textbook benchmark (Hull): S=100, K=100, T=1.0, r=0.05, q=0.0, sigma=0.20
        call = price_bsm(100.0, 100.0, 1.0, 0.05, 0.0, 0.20, OptionType.CALL)
        put = price_bsm(100.0, 100.0, 1.0, 0.05, 0.0, 0.20, OptionType.PUT)
        self.assertAlmostEqual(call.price, 10.450583572185565, places=10)
        self.assertAlmostEqual(put.price, 5.573526022256971, places=10)
        self.assertAlmostEqual(call.greeks.delta, 0.6368306511756191, places=10)
        self.assertAlmostEqual(put.greeks.delta, -0.3631693488243809, places=10)
        self.assertAlmostEqual(call.greeks.gamma, put.greeks.gamma, places=12)
        self.assertAlmostEqual(call.greeks.vega, put.greeks.vega, places=12)

    def test_bsm_put_call_parity_with_dividend_yield(self) -> None:
        for s, k, t, r, q, vol in [
            (8200.0, 7800.0, 0.25, 0.045, 0.036, 0.18),
            (8200.0, 8200.0, 0.50, 0.045, 0.036, 0.17),
            (8200.0, 8800.0, 1.00, 0.045, 0.036, 0.22),
            (4950.0, 4950.0, 0.75, 0.031, 0.032, 0.19),
            (100.0, 100.0, 0.50, -0.005, 0.02, 0.25),  # Negative interest rate regime
        ]:
            c = price_bsm(s, k, t, r, q, vol, OptionType.CALL)
            p = price_bsm(s, k, t, r, q, vol, OptionType.PUT)
            holds, residual = check_put_call_parity(PricingModel.BSM, c.price, p.price, s, k, t, r, q, tolerance=1e-9)
            self.assertTrue(holds, f"BSM parity failed with residual={residual}")
            # Delta parity: Delta_C - Delta_P == exp(-qT)
            self.assertAlmostEqual(c.greeks.delta - p.greeks.delta, math.exp(-q * t), places=11)

    def test_black76_put_call_parity_and_equivalence_to_bsm_q_equals_r(self) -> None:
        for f, k, t, r, vol in [
            (8220.0, 7800.0, 0.25, 0.045, 0.19),
            (8220.0, 8220.0, 0.50, 0.045, 0.17),
            (4945.0, 5200.0, 1.00, 0.031, 0.21),
        ]:
            c76 = price_black76(f, k, t, r, vol, OptionType.CALL)
            p76 = price_black76(f, k, t, r, vol, OptionType.PUT)
            holds, residual = check_put_call_parity(PricingModel.BLACK76, c76.price, p76.price, f, k, t, r, 0.0, tolerance=1e-9)
            self.assertTrue(holds, f"Black-76 parity failed: {residual}")

            # Black-76 price, delta, gamma, vega, theta match BSM with S=F, q=r
            c_bsm = price_bsm(f, k, t, r, r, vol, OptionType.CALL)
            self.assertAlmostEqual(c76.price, c_bsm.price, places=10)
            self.assertAlmostEqual(c76.greeks.delta, c_bsm.greeks.delta, places=10)
            self.assertAlmostEqual(c76.greeks.gamma, c_bsm.greeks.gamma, places=10)
            self.assertAlmostEqual(c76.greeks.vega, c_bsm.greeks.vega, places=10)
            self.assertAlmostEqual(c76.greeks.theta, c_bsm.greeks.theta, places=10)
            # Black-76 rho is strictly -T * V (distinct from BSM)
            self.assertAlmostEqual(c76.greeks.rho, -t * c76.price, places=11)
            self.assertAlmostEqual(p76.greeks.rho, -t * p76.price, places=11)

    def test_strike_and_volatility_monotonicity(self) -> None:
        strikes = [7200.0, 7600.0, 8000.0, 8200.0, 8400.0, 8800.0, 9200.0]
        calls = [price_bsm(8200.0, k, 0.5, 0.045, 0.036, 0.18, OptionType.CALL).price for k in strikes]
        puts = [price_bsm(8200.0, k, 0.5, 0.045, 0.036, 0.18, OptionType.PUT).price for k in strikes]

        for i in range(len(strikes) - 1):
            self.assertGreater(calls[i], calls[i + 1], "Calls must strictly decrease with strike")
            self.assertLess(puts[i], puts[i + 1], "Puts must strictly increase with strike")

        vols = [0.05, 0.10, 0.20, 0.35, 0.60]
        atm_calls = [price_bsm(8200.0, 8200.0, 0.5, 0.045, 0.036, v, OptionType.CALL).price for v in vols]
        for i in range(len(vols) - 1):
            self.assertLess(atm_calls[i], atm_calls[i + 1], "Option price must strictly increase with volatility")

    def test_expired_and_zero_volatility_edge_cases(self) -> None:
        # Expired BSM ITM call & OTM put
        c_exp = price_bsm(8200.0, 8000.0, 0.0, 0.045, 0.036, 0.18, OptionType.CALL)
        p_exp = price_bsm(8200.0, 8000.0, 0.0, 0.045, 0.036, 0.18, OptionType.PUT)
        self.assertTrue(c_exp.is_expired)
        self.assertAlmostEqual(c_exp.price, 200.0, places=12)
        self.assertAlmostEqual(p_exp.price, 0.0, places=12)
        self.assertEqual(c_exp.greeks.delta, 1.0)
        self.assertEqual(p_exp.greeks.delta, 0.0)
        self.assertEqual(c_exp.greeks.vega, 0.0)
        self.assertEqual(c_exp.greeks.gamma, 0.0)

        # Zero-vol BSM deterministic discounted forward payoff
        t, r, q = 0.5, 0.05, 0.02
        c_zv = price_bsm(105.0, 100.0, t, r, q, 0.0, OptionType.CALL)
        expected_c = 105.0 * math.exp(-q * t) - 100.0 * math.exp(-r * t)
        self.assertAlmostEqual(c_zv.price, expected_c, places=12)
        self.assertAlmostEqual(c_zv.greeks.delta, math.exp(-q * t), places=12)
        self.assertEqual(c_zv.greeks.gamma, 0.0)
        self.assertEqual(c_zv.greeks.vega, 0.0)

        # Zero-vol Black-76 ITM put
        p76_zv = price_black76(95.0, 100.0, t, r, 0.0, OptionType.PUT)
        expected_p76 = math.exp(-r * t) * 5.0
        self.assertAlmostEqual(p76_zv.price, expected_p76, places=12)
        self.assertAlmostEqual(p76_zv.greeks.delta, -math.exp(-r * t), places=12)
        self.assertAlmostEqual(p76_zv.greeks.rho, -t * expected_p76, places=12)

    def test_invalid_inputs_raise_value_error(self) -> None:
        with self.assertRaises(ValueError):
            price_bsm(-100.0, 100.0, 0.5, 0.04, 0.01, 0.2, OptionType.CALL)
        with self.assertRaises(ValueError):
            price_bsm(100.0, 0.0, 0.5, 0.04, 0.01, 0.2, OptionType.CALL)
        with self.assertRaises(ValueError):
            price_bsm(100.0, 100.0, -0.1, 0.04, 0.01, 0.2, OptionType.CALL)
        with self.assertRaises(ValueError):
            price_black76(100.0, 100.0, 0.5, 0.04, -0.2, OptionType.PUT)


if __name__ == "__main__":
    unittest.main()
