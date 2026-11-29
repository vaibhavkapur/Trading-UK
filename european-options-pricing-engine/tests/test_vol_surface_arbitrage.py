"""Phase 3 tests: synthetic volatility surface interpolation and static-arbitrage diagnostics."""

from __future__ import annotations

import unittest

from options_engine.models import PricingModel
from options_engine.service import PricingService
from options_engine.surface.arbitrage import diagnose_surface_arbitrage
from options_engine.surface.vol_surface import VolatilitySlice, VolatilitySurface, build_synthetic_surface
from options_engine.validation import ValidationError


class TestVolatilitySurfaceAndArbitrage(unittest.TestCase):
    def setUp(self) -> None:
        self.service = PricingService()

    def test_synthetic_surface_is_arbitrage_free_and_recovers_exact_nodes(self) -> None:
        surf = build_synthetic_surface(
            underlying="UKX",
            spot=8200.0,
            strikes=[7400, 7700, 8000, 8200, 8400, 8700, 9000],
            expiries_years=[0.1, 0.25, 0.5, 1.0],
        )
        diag = diagnose_surface_arbitrage(surf)
        self.assertTrue(diag.is_arbitrage_free, f"Unexpected arbitrage violations: {diag.violations}")
        self.assertGreater(diag.checks_run, 50)

        # Exact node recovery
        node_slice = surf.slices[1]
        for k, expected_vol in zip(node_slice.strikes, node_slice.implied_vols):
            res = surf.implied_volatility(k, node_slice.expiry_years)
            self.assertAlmostEqual(res.implied_volatility, expected_vol, places=10)
            self.assertFalse(res.extrapolated_strike)
            self.assertFalse(res.extrapolated_expiry)

    def test_total_variance_interpolation_and_extrapolation_flags(self) -> None:
        surf = self.service.load_vol_surface_fixture(key="clean_surface")
        diag = self.service.diagnose_surface(surf)
        self.assertTrue(diag.is_arbitrage_free)

        # Interior point: total variance lies between adjacent slices
        q = surf.implied_volatility(strike=8150.0, expiry_years=0.375)
        self.assertFalse(q.extrapolated_strike)
        self.assertFalse(q.extrapolated_expiry)
        self.assertGreater(q.implied_volatility, 0.14)
        self.assertLess(q.implied_volatility, 0.20)

        # Wing & expiry extrapolation explicitly flagged
        ext = surf.implied_volatility(strike=6500.0, expiry_years=1.5)
        self.assertTrue(ext.extrapolated_strike)
        self.assertTrue(ext.extrapolated_expiry)

    def test_detects_butterfly_and_calendar_arbitrage_on_perturbed_fixture(self) -> None:
        broken = self.service.load_vol_surface_fixture(key="arbitrage_surface")
        diag = self.service.diagnose_surface(broken)
        self.assertFalse(diag.is_arbitrage_free)
        self.assertGreater(diag.summary_by_check["butterfly_convexity"], 0)
        self.assertGreater(diag.summary_by_check["calendar_total_variance"], 0)

    def test_detects_strike_monotonicity_violation(self) -> None:
        # Extreme jump in IV at higher strike causes call price to rise with strike
        slc = VolatilitySlice(
            expiry_years=0.5,
            strikes=(7800.0, 8000.0, 8200.0),
            implied_vols=(0.05, 0.05, 0.85),
            risk_free_rate=0.045,
            dividend_yield=0.036,
        )
        surf = VolatilitySurface("UKX", 8200.0, PricingModel.BSM, [slc])
        diag = diagnose_surface_arbitrage(surf)
        self.assertFalse(diag.is_arbitrage_free)
        self.assertGreater(diag.summary_by_check["strike_monotonicity"], 0)

    def test_invalid_surface_slice_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            VolatilitySlice(0.25, (8200.0, 8000.0), (0.18, 0.17), 0.04, 0.02)  # Unsorted strikes
        with self.assertRaises(ValidationError):
            VolatilitySlice(-0.1, (8000.0, 8200.0), (0.18, 0.17), 0.04, 0.02)  # Negative expiry


if __name__ == "__main__":
    unittest.main()
