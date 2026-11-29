"""Phase 1 tests: UK London calendar, day-count conventions, metadata contracts, and controls."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import unittest

from gilt_analytics.calendar import UKLondonCalendar, add_months
from gilt_analytics.config import load_config
from gilt_analytics.conventions import round_gbp, year_fraction
from gilt_analytics.errors import StaleDataError, UnsupportedInstrumentError, ValidationError
from gilt_analytics.models import DayCountConvention, GiltSpec, GiltType, ProvenanceMetadata
from gilt_analytics.service import GiltAnalyticsService
from gilt_analytics.validation import (
    validate_gilt_spec,
    validate_isin,
    validate_market_data_freshness,
    validate_settlement_window,
)


class TestCalendarAndConventions(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.config = load_config()
        cls.calendar = UKLondonCalendar.from_fixture(cls.config.resolve_fixture("uk_bank_holidays"))

    def test_t_plus_1_settlement_skips_weekends_and_bank_holidays(self) -> None:
        # Friday 2026-05-15 -> Monday 2026-05-18
        self.assertEqual(self.calendar.settlement_date(date(2026, 5, 15)), date(2026, 5, 18))
        # Friday 2026-05-22 before Spring Bank Holiday (Mon 2026-05-25) -> Tuesday 2026-05-26
        self.assertEqual(self.calendar.settlement_date(date(2026, 5, 22)), date(2026, 5, 26))
        # Thursday before Good Friday 2026-04-03 and Easter Monday 2026-04-06 -> Tuesday 2026-04-07
        self.assertEqual(self.calendar.settlement_date(date(2026, 4, 2)), date(2026, 4, 7))

    def test_ex_dividend_date_7_uk_business_days_crossing_bank_holiday(self) -> None:
        # Coupon date Sunday 2026-06-07:
        # 7 UK business days prior (skipping Spring Bank Holiday Mon 2026-05-25):
        # 1: Jun 5 (Fri), 2: Jun 4 (Thu), 3: Jun 3 (Wed), 4: Jun 2 (Tue),
        # 5: Jun 1 (Mon), 6: May 29 (Fri), 7: May 28 (Thu)
        ex_div = self.calendar.ex_dividend_date(date(2026, 6, 7), ex_dividend_business_days=7)
        self.assertEqual(ex_div, date(2026, 5, 28))

    def test_payment_date_following_adjustment(self) -> None:
        # 2026-06-07 is Sunday -> Following UK business day is Monday 2026-06-08
        self.assertEqual(self.calendar.adjust_following(date(2026, 6, 7)), date(2026, 6, 8))
        # 2026-05-25 is Spring Bank Holiday -> Tuesday 2026-05-26
        self.assertEqual(self.calendar.adjust_following(date(2026, 5, 25)), date(2026, 5, 26))

    def test_day_count_conventions(self) -> None:
        # ACT/365F exact 365 days = 1.0
        self.assertAlmostEqual(
            year_fraction(date(2026, 1, 1), date(2027, 1, 1), DayCountConvention.ACT_365F),
            1.0,
            places=12,
        )
        # ACT/ACT_ISDA across leap year 2028 (366 days) = 1.0
        self.assertAlmostEqual(
            year_fraction(date(2028, 1, 1), date(2029, 1, 1), DayCountConvention.ACT_ACT_ISDA),
            1.0,
            places=12,
        )
        # ACT/ACT_ICMA full semi-annual period = 0.5
        self.assertAlmostEqual(
            year_fraction(
                date(2026, 3, 7),
                date(2026, 9, 7),
                DayCountConvention.ACT_ACT_ICMA,
                frequency=2,
                ref_start=date(2026, 3, 7),
                ref_end=date(2026, 9, 7),
            ),
            0.5,
            places=12,
        )

    def test_add_months_clamps_month_end(self) -> None:
        self.assertEqual(add_months(date(2026, 1, 31), 1), date(2026, 2, 28))
        self.assertEqual(add_months(date(2028, 1, 31), 1), date(2028, 2, 29))
        self.assertEqual(add_months(date(2026, 1, 31), 6), date(2026, 7, 31))

    def test_decimal_rounding_gbp(self) -> None:
        self.assertEqual(round_gbp(Decimal("123.455"), "ROUND_HALF_UP"), Decimal("123.46"))
        self.assertEqual(round_gbp(Decimal("123.454"), "ROUND_HALF_UP"), Decimal("123.45"))

    def test_index_linked_gilt_explicitly_rejected(self) -> None:
        service = GiltAnalyticsService()
        linker = service.gilts_by_isin["GB00SYNIL019"]
        self.assertEqual(linker.gilt_type, GiltType.INDEX_LINKED)
        with self.assertRaises(UnsupportedInstrumentError) as ctx:
            validate_gilt_spec(linker, controls=self.config.controls)
        self.assertIn("INDEX_LINKED", str(ctx.exception))
        self.assertIn("RPI", str(ctx.exception))

    def test_validation_failure_cases(self) -> None:
        with self.assertRaises(ValidationError):
            validate_isin("INVALID")

        bad_gilt = GiltSpec(
            isin="GB00SYN00999",
            short_name="Bad Dates",
            coupon_rate=Decimal("0.04"),
            issue_date=date(2030, 1, 1),
            maturity_date=date(2029, 1, 1),
        )
        with self.assertRaises(ValidationError):
            validate_gilt_spec(bad_gilt)

        good_gilt = GiltSpec(
            isin="GB00SYN00999",
            short_name="Valid Gilt",
            coupon_rate=Decimal("0.04"),
            issue_date=date(2024, 1, 1),
            maturity_date=date(2028, 1, 1),
        )
        with self.assertRaises(ValidationError):
            validate_settlement_window(good_gilt, date(2028, 1, 1))
        with self.assertRaises(ValidationError):
            validate_settlement_window(good_gilt, date(2023, 12, 31))

    def test_stale_market_data_rejected(self) -> None:
        prov = ProvenanceMetadata(
            dataset_id="stale_test",
            source="synthetic",
            as_of_utc="2026-05-01T16:30:00Z",
            revision="1.0",
            licence="CC0-1.0",
            adjustment_convention="test",
        )
        now_utc = datetime(2026, 5, 15, 16, 30, tzinfo=timezone.utc)
        with self.assertRaises(StaleDataError):
            validate_market_data_freshness(prov, now_utc, max_age_hours=72.0)

        # Within threshold passes
        fresh_ref = datetime(2026, 5, 2, 12, 0, tzinfo=timezone.utc)
        validate_market_data_freshness(prov, fresh_ref, max_age_hours=72.0)


if __name__ == "__main__":
    unittest.main()
