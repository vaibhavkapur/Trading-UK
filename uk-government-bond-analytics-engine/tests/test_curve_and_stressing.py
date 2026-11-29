"""Phase 3 tests: GBP yield curve construction, bootstrapping, interpolation, and key-rate stress."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import unittest

from gilt_analytics.conventions import year_fraction
from gilt_analytics.curve.bootstrap import bootstrap_gbp_curve, load_bootstrap_instruments
from gilt_analytics.curve.yield_curve import GBPYieldCurve, tent_weight
from gilt_analytics.errors import CurveBootstrapError, ValidationError
from gilt_analytics.models import (
    BootstrapInstrument,
    CurvePillar,
    DayCountConvention,
    GiltSpec,
)
from gilt_analytics.pricing.bond_pricer import accrued_interest
from gilt_analytics.service import GiltAnalyticsService


class TestCurveAndStressing(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.service = GiltAnalyticsService()
        cls.calendar = cls.service.calendar
        cls.config = cls.service.config
        cls.boe_curve = cls.service.boe_curve

    def test_boe_curve_interpolation_methods_and_discount_monotonicity(self) -> None:
        curve_path = self.config.resolve_fixture("boe_yield_curve")
        for method in ("linear_zero", "cubic_spline_zero", "log_linear_df"):
            curve = GBPYieldCurve.from_boe_fixture(curve_path, interpolation=method)
            # Exact reproduction of knot zero rates
            for p in curve.pillars:
                self.assertAlmostEqual(curve.zero_rate(p.maturity_years), p.zero_rate, places=10)
            # Discount factors strictly decreasing with positive zero rates
            prev_df = 1.0
            for t in (0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 15.0, 20.0, 30.0):
                df = curve.discount_factor(t)
                self.assertGreater(df, 0.0)
                self.assertLess(df, prev_df)
                prev_df = df
            # Positive forward rates and sensible par yields
            fwd_5_10 = curve.forward_rate(5.0, 10.0)
            self.assertGreater(fwd_5_10, 0.03)
            self.assertLess(fwd_5_10, 0.08)
            par_10 = curve.par_yield(10.0)
            self.assertGreater(par_10, 0.03)
            self.assertLess(par_10, 0.07)

    def test_bootstrap_reprices_all_input_instruments_accurately(self) -> None:
        val_date, instruments, prov = load_bootstrap_instruments(
            self.config.resolve_fixture("bootstrap_instruments")
        )
        boot_curve = bootstrap_gbp_curve(
            valuation_date=val_date,
            instruments=instruments,
            calendar=self.calendar,
            provenance=prov,
            tolerances=self.config.numerical_tolerances,
        )

        for inst in instruments:
            if inst.instrument_type == "TREASURY_BILL":
                t = year_fraction(val_date, inst.maturity_date, DayCountConvention.ACT_365F)
                expected_df = 1.0 / (1.0 + inst.simple_yield * t)
                self.assertAlmostEqual(boot_curve.discount_factor(t), expected_df, places=10)
            else:
                gilt = GiltSpec(
                    isin=inst.isin,
                    short_name=inst.instrument_id,
                    coupon_rate=inst.coupon_rate,
                    issue_date=inst.issue_date,
                    maturity_date=inst.maturity_date,
                    frequency=inst.frequency,
                    market_clean_price=inst.clean_price,
                )
                ai = accrued_interest(gilt, val_date, self.calendar)
                expected_dirty = float(inst.clean_price + ai.accrued_per_100)
                repriced_dirty = boot_curve.dirty_price_gilt_float(gilt, val_date, self.calendar)
                self.assertAlmostEqual(repriced_dirty, expected_dirty, places=6)

    def test_tent_weights_partition_of_unity(self) -> None:
        pillars = (2.0, 5.0, 10.0, 20.0, 30.0)
        for t in (0.0, 0.5, 1.5, 2.0, 3.7, 5.0, 8.2, 10.0, 14.5, 20.0, 27.3, 30.0, 40.0):
            total_w = sum(tent_weight(t, i, pillars) for i in range(len(pillars)))
            self.assertAlmostEqual(total_w, 1.0, places=12)

    def test_key_rate_dv01_sums_to_parallel_curve_dv01(self) -> None:
        pillars = self.config.curve.key_rate_pillars_years
        settle = date(2026, 5, 18)
        for isin in ("GB00SYN00021", "GB00SYN00104", "GB00SYN00302"):
            gilt = self.service.gilts_by_isin[isin]
            kr = self.boe_curve.key_rate_dv01_per_100(gilt, settle, self.calendar, pillars, bump_bps=1.0)
            par_dv01 = self.boe_curve.curve_parallel_dv01_per_100(gilt, settle, self.calendar, bump_bps=1.0)
            sum_kr = sum(kr.values())
            rel_err = abs(sum_kr - par_dv01) / max(abs(par_dv01), 1e-12)
            self.assertLess(rel_err, 5e-3, f"KRDV01 sum mismatch for {isin}: {sum_kr} vs {par_dv01}")

    def test_z_spread_roundtrip_matches_market_price(self) -> None:
        settle = date(2026, 5, 18)
        g10 = self.service.gilts_by_isin["GB00SYN00104"]
        ai = accrued_interest(g10, settle, self.calendar)
        target_dirty = g10.market_clean_price + ai.accrued_per_100
        z_bps = self.boe_curve.solve_z_spread_bps(g10, settle, target_dirty, self.calendar)
        repriced = self.boe_curve.dirty_price_gilt_float(g10, settle, self.calendar, z_spread_bps=z_bps)
        self.assertAlmostEqual(repriced, float(target_dirty), places=6)

    def test_curve_and_bootstrap_failure_cases(self) -> None:
        # Duplicate pillar maturity rejected
        with self.assertRaises(CurveBootstrapError):
            GBPYieldCurve(
                curve_id="BAD",
                valuation_date=date(2026, 5, 18),
                pillars=[
                    CurvePillar("2Y", 2.0, 0.04),
                    CurvePillar("2Y_DUP", 2.0, 0.045),
                ],
            )
        # Unsupported interpolation rejected
        with self.assertRaises(CurveBootstrapError):
            GBPYieldCurve(
                curve_id="BAD_INTERP",
                valuation_date=date(2026, 5, 18),
                pillars=[CurvePillar("1Y", 1.0, 0.04), CurvePillar("5Y", 5.0, 0.045)],
                interpolation="unknown_spline",
            )
        # Invalid forward window rejected
        with self.assertRaises(ValidationError):
            self.boe_curve.forward_rate(10.0, 5.0)
        # Bootstrap instrument matured in past rejected
        with self.assertRaises(CurveBootstrapError):
            bootstrap_gbp_curve(
                valuation_date=date(2026, 5, 18),
                instruments=[
                    BootstrapInstrument("OLD_TB", "TREASURY_BILL", date(2026, 5, 1), simple_yield=0.04),
                    BootstrapInstrument("GOOD_TB", "TREASURY_BILL", date(2026, 8, 18), simple_yield=0.04),
                ],
                calendar=self.calendar,
            )


if __name__ == "__main__":
    unittest.main()
