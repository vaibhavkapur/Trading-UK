"""Phase 2 tests: deterministic forward curves, spread signs, depth, and cash/position ledger."""

from __future__ import annotations

import unittest
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

from lme_sim.calendar import PromptCalendar
from lme_sim.contracts import ContractRegistry
from lme_sim.ledger import FillRecord, PortfolioLedger
from lme_sim.market import SyntheticMarketGenerator
from lme_sim.types import OrderSide

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = PROJECT_ROOT / "fixtures"


class TestMarketAndLedger(unittest.TestCase):
    def setUp(self) -> None:
        self.contracts = ContractRegistry.from_json_file(FIXTURES / "contracts.json")
        self.calendar = PromptCalendar.from_json_file(FIXTURES / "holidays.json")
        self.gen = SyntheticMarketGenerator(self.contracts, self.calendar, seed=42)
        self.val_date = date(2026, 6, 15)
        self.as_of = datetime(2026, 6, 15, 9, 0, tzinfo=timezone.utc)

    def test_curve_spread_signs_reconcile_contango_and_backwardation(self) -> None:
        contango = self.gen.generate_snapshot(
            "s1", self.val_date, self.as_of, regime="contango", curve_slope_bps_per_month=Decimal("50")
        )
        backwardation = self.gen.generate_snapshot(
            "s2", self.val_date, self.as_of, regime="backwardation", curve_slope_bps_per_month=Decimal("-80")
        )
        cash_d = self.calendar.cash_date(self.val_date)
        three_m = self.calendar.three_month_date(self.val_date)

        cu_cont = contango.get_curve("CU_SYN")
        cu_back = backwardation.get_curve("CU_SYN")

        # spread = far - near: positive in contango, negative in backwardation
        cont_spread = cu_cont.calendar_spread(cash_d, three_m)
        back_spread = cu_back.calendar_spread(cash_d, three_m)
        self.assertGreater(cont_spread, Decimal("0"))
        self.assertLess(back_spread, Decimal("0"))
        self.assertEqual(
            cont_spread,
            cu_cont.mid_price_for_prompt(three_m) - cu_cont.mid_price_for_prompt(cash_d),
        )
        self.assertEqual(
            back_spread,
            cu_back.mid_price_for_prompt(three_m) - cu_back.mid_price_for_prompt(cash_d),
        )

    def test_deterministic_depth_reproducibility(self) -> None:
        snap_a = self.gen.generate_snapshot("a", self.val_date, self.as_of, regime="contango")
        snap_b = self.gen.generate_snapshot("b", self.val_date, self.as_of, regime="contango")
        cu = self.contracts.get("CU_SYN")
        three_m = self.calendar.three_month_date(self.val_date)

        book_a = snap_a.get_or_build_book(cu, three_m)
        book_b = snap_b.get_or_build_book(cu, three_m)
        self.assertEqual(book_a.bids, book_b.bids)
        self.assertEqual(book_a.asks, book_b.asks)
        self.assertLess(book_a.best_bid, book_a.best_ask)  # type: ignore[arg-type]

    def test_ledger_bookkeeping_carry_margin_and_reconciliation(self) -> None:
        snap = self.gen.generate_snapshot("s1", self.val_date, self.as_of, regime="contango")
        ledger = PortfolioLedger(self.contracts, initial_cash_usd=Decimal("1000000.00"))
        three_m = self.calendar.three_month_date(self.val_date)
        cash_d = self.calendar.cash_date(self.val_date)

        # Buy 4 lots (100t) of CU_SYN at 9500, sell 2 lots (50t) at 9540 -> realized = +40 * 50 = +2000
        ledger.record_fill(
            FillRecord(
                "F1", "O1", "C1", self.as_of, "CU_SYN", three_m, OrderSide.BUY, 4,
                Decimal("100"), Decimal("9500.00"), Decimal("950000.00"),
            )
        )
        realized = ledger.record_fill(
            FillRecord(
                "F2", "O2", "C2", self.as_of, "CU_SYN", three_m, OrderSide.SELL, 2,
                Decimal("50"), Decimal("9540.00"), Decimal("477000.00"),
            )
        )
        self.assertEqual(realized, Decimal("2000.00"))
        self.assertEqual(ledger.get_position("CU_SYN", three_m).net_lots, 2)
        self.assertEqual(ledger.get_position("CU_SYN", three_m).net_tonnes, Decimal("50"))

        # Add an offsetting short on Cash to verify spread margin offset
        im_outright_only = ledger.calculate_initial_margin(snap)
        ledger.record_fill(
            FillRecord(
                "F3", "O3", "C3", self.as_of, "CU_SYN", cash_d, OrderSide.SELL, 2,
                Decimal("50"), Decimal("9400.00"), Decimal("470000.00"),
            )
        )
        im_spread = ledger.calculate_initial_margin(snap)
        self.assertLess(im_spread, im_outright_only)

        carry = ledger.accrue_carry(self.as_of, snap, days=1)
        self.assertNotEqual(carry.warehouse_rent_usd, Decimal("0.00"))

        summary = ledger.summary(snap)
        self.assertTrue(summary.reconciled)
        self.assertEqual(summary.reconciliation_diff_usd, Decimal("0.00"))
        self.assertEqual(summary.open_maturities, 2)


if __name__ == "__main__":
    unittest.main()
