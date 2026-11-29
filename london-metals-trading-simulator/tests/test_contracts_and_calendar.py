"""Phase 1 tests: contracts, lot/tonne rounding, exact Decimal types, and prompt-date calendar."""

from __future__ import annotations

import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

from lme_sim.calendar import PromptCalendar
from lme_sim.contracts import ContractRegistry, ContractSpec, LotRoundingMode
from lme_sim.types import parse_utc_timestamp, quantize_money, to_decimal

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = PROJECT_ROOT / "fixtures"


class TestContractsAndDecimalTypes(unittest.TestCase):
    def setUp(self) -> None:
        self.registry = ContractRegistry.from_json_file(FIXTURES / "contracts.json")

    def test_lot_to_tonne_conversion_reconciles(self) -> None:
        cu = self.registry.get("CU_SYN")
        al = self.registry.get("AL_SYN")
        ni = self.registry.get("NI_SYN")

        self.assertEqual(cu.lots_to_tonnes(4), Decimal("100"))
        self.assertEqual(cu.lots_to_tonnes(-3), Decimal("-75"))
        self.assertEqual(al.lots_to_tonnes(10), Decimal("250"))
        self.assertEqual(ni.lots_to_tonnes(5), Decimal("30"))
        self.assertFalse(cu.exchange_certified)

    def test_tonnes_to_lots_rounding_modes(self) -> None:
        cu = self.registry.get("CU_SYN")

        lots, residual = cu.tonnes_to_lots(Decimal("125"), LotRoundingMode.STRICT)
        self.assertEqual(lots, 5)
        self.assertEqual(residual, Decimal("0"))

        with self.assertRaises(ValueError):
            cu.tonnes_to_lots(Decimal("110"), LotRoundingMode.STRICT)

        lots_down, res_down = cu.tonnes_to_lots(Decimal("115"), LotRoundingMode.ROUND_DOWN)
        self.assertEqual(lots_down, 4)
        self.assertEqual(res_down, Decimal("15"))

        lots_up, res_up = cu.tonnes_to_lots(Decimal("115"), LotRoundingMode.ROUND_HALF_UP)
        self.assertEqual(lots_up, 5)
        self.assertEqual(res_up, Decimal("-10"))

    def test_invalid_contract_and_float_rejection(self) -> None:
        with self.assertRaises(TypeError):
            to_decimal(12.34)  # type: ignore[arg-type]

        with self.assertRaises(ValueError):
            ContractSpec(
                symbol="BAD",
                name="Bad",
                inspired_by="None",
                currency="USD",
                tonnes_per_lot=25,
                tick_size=Decimal("0.50"),
                reference_cash_price=Decimal("1000"),
                default_half_spread=Decimal("1"),
                warehouse_rent_per_tonne_day=Decimal("0.50"),
                exchange_certified=True,
            )

        self.assertEqual(quantize_money(Decimal("10.005")), Decimal("10.00"))  # ROUND_HALF_EVEN
        self.assertEqual(quantize_money(Decimal("10.015")), Decimal("10.02"))

        with self.assertRaises(ValueError):
            parse_utc_timestamp("2026-06-15T09:00:00")  # naive timestamp rejected


class TestPromptCalendar(unittest.TestCase):
    def setUp(self) -> None:
        self.cal = PromptCalendar.from_json_file(FIXTURES / "holidays.json")
        self.val_date = date(2026, 6, 15)  # Monday

    def test_standard_cash_and_three_month_dates(self) -> None:
        self.assertEqual(self.cal.cash_date(self.val_date), date(2026, 6, 17))
        self.assertEqual(self.cal.three_month_date(self.val_date), date(2026, 9, 15))

    def test_valid_daily_weekly_monthly_prompts(self) -> None:
        res_cash = self.cal.validate_prompt_date(date(2026, 6, 17), self.val_date)
        self.assertTrue(res_cash.valid)
        self.assertEqual(res_cash.tenor_bucket, "CASH")

        res_3m = self.cal.validate_prompt_date(date(2026, 9, 15), self.val_date)
        self.assertTrue(res_3m.valid)
        self.assertEqual(res_3m.tenor_bucket, "3M")

        weekly = self.cal.weekly_prompt_dates(self.val_date)
        self.assertGreater(len(weekly), 8)
        res_week = self.cal.validate_prompt_date(weekly[0], self.val_date)
        self.assertTrue(res_week.valid)
        self.assertEqual(res_week.tenor_bucket, "WEEKLY_3_6M")

        monthly = self.cal.monthly_prompt_dates(self.val_date)
        self.assertGreater(len(monthly), 5)
        res_month = self.cal.validate_prompt_date(monthly[0], self.val_date)
        self.assertTrue(res_month.valid)
        self.assertEqual(res_month.tenor_bucket, "MONTHLY_6_15M")

    def test_invalid_prompt_dates_rejected(self) -> None:
        # Weekend (Saturday)
        self.assertFalse(self.cal.validate_prompt_date(date(2026, 6, 20), self.val_date).valid)
        # London Summer Bank Holiday
        hol = self.cal.validate_prompt_date(date(2026, 8, 31), self.val_date)
        self.assertFalse(hol.valid)
        self.assertIn("holiday", hol.reason.lower())
        # Earlier than Cash (T+1)
        early = self.cal.validate_prompt_date(date(2026, 6, 16), self.val_date)
        self.assertFalse(early.valid)
        # Thursday in 3M-6M window (2026-10-01 is Thursday)
        non_wed = self.cal.validate_prompt_date(date(2026, 10, 1), self.val_date)
        self.assertFalse(non_wed.valid)
        # Non-3rd-Wednesday in 6M-15M window (2027-02-03 is 1st Wednesday)
        non_third_wed = self.cal.validate_prompt_date(date(2027, 2, 3), self.val_date)
        self.assertFalse(non_third_wed.valid)
        # Beyond max horizon (2028)
        too_far = self.cal.validate_prompt_date(date(2028, 3, 15), self.val_date)
        self.assertFalse(too_far.valid)


if __name__ == "__main__":
    unittest.main()
