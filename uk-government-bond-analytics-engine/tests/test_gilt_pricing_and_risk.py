"""Phase 2 tests: Gilt cash-flow schedules, accrued interest boundaries, YTM round-trip, and DV01."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
import unittest

from gilt_analytics.errors import ValidationError
from gilt_analytics.pricing.bond_pricer import (
    accrued_interest,
    price_from_yield,
    value_gilt_from_clean_price,
    value_gilt_from_yield,
    yield_from_clean_price,
    yield_from_dirty_price,
)
from gilt_analytics.pricing.schedule import build_gilt_schedule
from gilt_analytics.service import GiltAnalyticsService


class TestGiltPricingAndRisk(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.service = GiltAnalyticsService()
        cls.calendar = cls.service.calendar
        cls.config = cls.service.config

    def test_schedule_regular_and_short_first_coupon(self) -> None:
        # Regular 10Y gilt
        g10 = self.service.gilts_by_isin["GB00SYN00104"]
        sched = build_gilt_schedule(g10, self.calendar)
        self.assertEqual(sched[0].accrual_start, date(2024, 9, 7))
        self.assertEqual(sched[0].accrual_end, date(2025, 3, 7))
        self.assertEqual(sched[-1].accrual_end, date(2036, 9, 7))
        self.assertEqual(sched[-1].principal_amount_per_100, Decimal("100.00"))
        self.assertEqual(len(sched), 24)
        self.assertTrue(all(not p.is_irregular for p in sched))

        # Irregular short first coupon gilt (issue 2026-05-01, first coupon 2026-09-07)
        g_short = self.service.gilts_by_isin["GB00SYN00070"]
        sched_s = build_gilt_schedule(g_short, self.calendar)
        self.assertTrue(sched_s[0].is_irregular)
        self.assertEqual(sched_s[0].accrual_start, date(2026, 5, 1))
        self.assertEqual(sched_s[0].accrual_end, date(2026, 9, 7))
        # Quasi-period is 2026-03-07 to 2026-09-07 (184 days); active days = 129
        expected_first_cpn = (Decimal("4.375") / Decimal("2")) * (Decimal("129") / Decimal("184"))
        self.assertAlmostEqual(float(sched_s[0].coupon_amount_per_100), float(expected_first_cpn), places=8)
        self.assertTrue(all(not p.is_irregular for p in sched_s[1:]))

    def test_accrued_interest_boundaries_cum_and_ex_dividend(self) -> None:
        # UKT 4.250% 07/06/2031: coupon period 2025-12-07 to 2026-06-07 (182 days)
        # Ex-dividend date is 2026-05-28 (7 UK business days before 2026-06-07)
        g5 = self.service.gilts_by_isin["GB00SYN00054"]

        # 1) Exact coupon date: 0 accrued
        ai_on_cpn = accrued_interest(g5, date(2025, 12, 7), self.calendar)
        self.assertFalse(ai_on_cpn.is_ex_dividend)
        self.assertEqual(ai_on_cpn.accrued_per_100, Decimal("0.000000"))

        # 2) One day before ex-dividend date (2026-05-27): cum-dividend positive accrued
        ai_cum = accrued_interest(g5, date(2026, 5, 27), self.calendar)
        self.assertFalse(ai_cum.is_ex_dividend)
        expected_cum = (4.25 / 2.0) * ((date(2026, 5, 27) - date(2025, 12, 7)).days / 182.0)
        self.assertAlmostEqual(float(ai_cum.accrued_per_100), expected_cum, places=6)

        # 3) On ex-dividend date (2026-05-28): jumps negative!
        ai_xd = accrued_interest(g5, date(2026, 5, 28), self.calendar)
        self.assertTrue(ai_xd.is_ex_dividend)
        expected_xd = -(4.25 / 2.0) * ((date(2026, 6, 7) - date(2026, 5, 28)).days / 182.0)
        self.assertAlmostEqual(float(ai_xd.accrued_per_100), expected_xd, places=6)
        self.assertLess(ai_xd.accrued_per_100, Decimal("0"))

        # 4) Day before coupon date (2026-06-06): -1/182 of half-coupon
        ai_last = accrued_interest(g5, date(2026, 6, 6), self.calendar)
        self.assertTrue(ai_last.is_ex_dividend)
        self.assertAlmostEqual(float(ai_last.accrued_per_100), -(4.25 / 2.0) * (1.0 / 182.0), places=6)

        # 5) Clean price > Dirty price during ex-dividend period
        clean_xd, dirty_xd, _ = price_from_yield(g5, date(2026, 6, 1), 0.044, self.calendar)
        self.assertGreater(clean_xd, dirty_xd)

    def test_price_yield_roundtrip_all_conventional_gilts(self) -> None:
        settle = date(2026, 5, 18)
        tol = self.config.numerical_tolerances.price_roundtrip_tol

        for gilt in self.service.list_gilts():
            # Test across multiple yield regimes including par, low, high, and zero yield
            for y_in in (0.005, 0.035, 0.045, 0.075):
                clean, dirty, _ = price_from_yield(
                    gilt, settle, y_in, self.calendar, rounding=self.config.rounding
                )
                y_from_clean = yield_from_clean_price(
                    gilt, settle, clean, self.calendar, tolerances=self.config.numerical_tolerances
                )
                y_from_dirty = yield_from_dirty_price(
                    gilt, settle, dirty, self.calendar, tolerances=self.config.numerical_tolerances
                )
                self.assertLess(abs(y_from_clean - y_in), 1e-6, f"Clean YTM roundtrip failed for {gilt.isin}")
                self.assertLess(abs(y_from_dirty - y_in), 1e-6, f"Dirty YTM roundtrip failed for {gilt.isin}")

                clean_back, dirty_back, _ = price_from_yield(
                    gilt, settle, y_from_clean, self.calendar, rounding=self.config.rounding
                )
                self.assertLessEqual(abs(float(clean_back - clean)), tol)
                self.assertLessEqual(abs(float(dirty_back - dirty)), tol)

    def test_positive_yield_shift_lowers_value_and_dv01_matches_finite_difference(self) -> None:
        td = date(2026, 5, 15)
        for isin in ("GB00SYN00021", "GB00SYN00054", "GB00SYN00104", "GB00SYN00203", "GB00SYN00302"):
            gilt = self.service.gilts_by_isin[isin]
            base = value_gilt_from_clean_price(
                gilt=gilt,
                trade_date=td,
                clean_price=gilt.market_clean_price,
                calendar=self.calendar,
                tolerances=self.config.numerical_tolerances,
                rounding=self.config.rounding,
            )
            up_25 = value_gilt_from_yield(
                gilt=gilt,
                trade_date=td,
                ytm=base.yield_to_maturity + 0.0025,
                calendar=self.calendar,
                rounding=self.config.rounding,
            )
            dn_25 = value_gilt_from_yield(
                gilt=gilt,
                trade_date=td,
                ytm=base.yield_to_maturity - 0.0025,
                calendar=self.calendar,
                rounding=self.config.rounding,
            )
            # Positive yield shift strictly lowers value; negative shift strictly raises value
            self.assertLess(up_25.dirty_price, base.dirty_price)
            self.assertGreater(dn_25.dirty_price, base.dirty_price)
            # Positive convexity: rally gain > sell-off loss for equal ±25bp yield shift
            gain = dn_25.dirty_price - base.dirty_price
            loss = base.dirty_price - up_25.dirty_price
            self.assertGreater(gain, loss)
            # Analytic DV01 agrees with central finite-difference DV01
            self.assertLess(base.dv01_fd_rel_error, self.config.numerical_tolerances.dv01_fd_rel_tol)
            self.assertGreater(base.dv01_per_100, Decimal("0"))
            self.assertGreater(base.convexity, 0.0)

    def test_ytm_solver_failure_cases(self) -> None:
        g10 = self.service.gilts_by_isin["GB00SYN00104"]
        settle = date(2026, 5, 18)
        with self.assertRaises(ValidationError):
            yield_from_dirty_price(g10, settle, Decimal("0.00"), self.calendar)
        with self.assertRaises(ValidationError):
            yield_from_dirty_price(g10, settle, Decimal("-5.00"), self.calendar)


if __name__ == "__main__":
    unittest.main()
