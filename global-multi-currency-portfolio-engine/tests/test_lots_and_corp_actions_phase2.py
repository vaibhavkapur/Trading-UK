"""Phase 2 tests: FIFO vs Average Cost lots, settlement timing, dividends, and stock splits."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from decimal import Decimal

from portfolio_engine.config import EngineConfig
from portfolio_engine.engine import PortfolioEngine
from portfolio_engine.errors import InsufficientPositionError
from portfolio_engine.models import (
    DepositEvent,
    DividendEvent,
    StockSplitEvent,
    TradeEvent,
    TradeSide,
)


def utc(year: int, month: int, day: int, hour: int = 12) -> datetime:
    return datetime(year, month, day, hour, 0, tzinfo=timezone.utc)


class TestPhase2LotsAndCorporateActions(unittest.TestCase):
    def _build_multi_lot_events(self):
        return [
            DepositEvent(event_id="D1", timestamp=utc(2026, 1, 5, 9), currency="USD", amount=Decimal("50000.00")),
            TradeEvent(
                event_id="T1",
                timestamp=utc(2026, 1, 5, 10),
                settlement_date=utc(2026, 1, 6, 21),
                instrument_id="AAPL",
                side=TradeSide.BUY,
                quantity=Decimal("100"),
                price=Decimal("200.00"),
                currency="USD",
                fee_amount=Decimal("2.00"),
            ),
            TradeEvent(
                event_id="T2",
                timestamp=utc(2026, 1, 6, 10),
                settlement_date=utc(2026, 1, 7, 21),
                instrument_id="AAPL",
                side=TradeSide.BUY,
                quantity=Decimal("50"),
                price=Decimal("210.00"),
                currency="USD",
                fee_amount=Decimal("1.50"),
            ),
            StockSplitEvent(
                event_id="S1",
                timestamp=utc(2026, 1, 7, 8),
                instrument_id="AAPL",
                numerator=Decimal("2"),
                denominator=Decimal("1"),
            ),
            TradeEvent(
                event_id="T3",
                timestamp=utc(2026, 1, 8, 15),
                settlement_date=utc(2026, 1, 9, 16),
                instrument_id="AAPL",
                side=TradeSide.SELL,
                quantity=Decimal("250"),
                price=Decimal("112.00"),
                currency="USD",
                fee_amount=Decimal("2.50"),
            ),
        ]

    def test_fifo_vs_average_cost_after_split(self) -> None:
        events = self._build_multi_lot_events()

        fifo_engine = PortfolioEngine(config=EngineConfig(cost_basis_method="FIFO"))
        fifo_engine.apply_events(events)

        avg_engine = PortfolioEngine(config=EngineConfig(cost_basis_method="AVERAGE_COST"))
        avg_engine.apply_events(events)

        # After 2-for-1 split: Lot1 = 200 @ $100 ($20,000), Lot2 = 100 @ $105 ($10,500), Total = 300 sh, $30,500
        # Sell 250 @ $112 = $28,000 proceeds:
        # FIFO consumes 200*$100 + 50*$105 = $25,250 -> Realised = $2,750.00, Remaining 50 sh cost = $5,250.00
        # AVG consumes $30,500 * (250/300) = $25,416.67 -> Realised = $2,583.33, Remaining 50 sh cost = $5,083.33
        fifo_summary = fifo_engine.ledger.summary_accounts_by_currency()["USD"]
        avg_summary = avg_engine.ledger.summary_accounts_by_currency()["USD"]

        self.assertEqual(fifo_summary["realised_pnl"], Decimal("2750.00"))
        self.assertEqual(fifo_summary["position_cost"], Decimal("5250.00"))
        self.assertEqual(avg_summary["realised_pnl"], Decimal("2583.33"))
        self.assertEqual(avg_summary["position_cost"], Decimal("5083.33"))

        # Total economic P&L (realised + unrealised at mark-to-market) is identical under both methods
        remaining_mv = Decimal("50") * Decimal("114.00")
        fifo_total_pnl = fifo_summary["realised_pnl"] + (remaining_mv - fifo_summary["position_cost"])
        avg_total_pnl = avg_summary["realised_pnl"] + (remaining_mv - avg_summary["position_cost"])
        self.assertEqual(fifo_total_pnl, Decimal("3200.00"))
        self.assertEqual(avg_total_pnl, Decimal("3200.00"))
        self.assertTrue(fifo_engine.ledger.is_balanced())
        self.assertTrue(avg_engine.ledger.is_balanced())

    def test_settlement_date_distinguishes_settled_vs_pending_cash(self) -> None:
        engine = PortfolioEngine()
        engine.apply_events([
            DepositEvent(event_id="D1", timestamp=utc(2026, 1, 5, 9), currency="GBP", amount=Decimal("30000.00")),
            TradeEvent(
                event_id="BUY-AZN",
                timestamp=utc(2026, 1, 5, 10),
                settlement_date=utc(2026, 1, 7, 16),
                instrument_id="AZN.L",
                side=TradeSide.BUY,
                quantity=Decimal("100"),
                price=Decimal("100.00"),
                currency="GBP",
                fee_amount=Decimal("50.00"),
            ),
            DividendEvent(
                event_id="DIV-AZN",
                timestamp=utc(2026, 1, 6, 9),
                pay_date=utc(2026, 1, 8, 12),
                instrument_id="AZN.L",
                currency="GBP",
                gross_amount=Decimal("200.00"),
                withholding_tax=Decimal("0.00"),
            ),
        ])

        # On Jan 5 EOD: buy is unsettled (-10,050 pending payable), settled cash is still 30,000
        day1 = engine.ledger.summary_accounts_by_currency(utc(2026, 1, 5, 17))["GBP"]
        self.assertEqual(day1["settled_cash"], Decimal("30000.00"))
        self.assertEqual(day1["pending_settlement"], Decimal("-10050.00"))
        self.assertEqual(day1["trade_date_cash"], Decimal("19950.00"))

        # On Jan 6 EOD: buy still unsettled (-10,050), dividend accrued (+200 receivable) -> net pending -9,850
        day2 = engine.ledger.summary_accounts_by_currency(utc(2026, 1, 6, 17))["GBP"]
        self.assertEqual(day2["settled_cash"], Decimal("30000.00"))
        self.assertEqual(day2["pending_settlement"], Decimal("-9850.00"))
        self.assertEqual(day2["trade_date_cash"], Decimal("20150.00"))

        # On Jan 7 EOD: buy settled (19,950 settled cash), dividend still receivable (+200)
        day3 = engine.ledger.summary_accounts_by_currency(utc(2026, 1, 7, 17))["GBP"]
        self.assertEqual(day3["settled_cash"], Decimal("19950.00"))
        self.assertEqual(day3["pending_settlement"], Decimal("200.00"))

        # On Jan 8 EOD: both settled -> settled cash 20,150, pending 0
        day4 = engine.ledger.summary_accounts_by_currency(utc(2026, 1, 8, 17))["GBP"]
        self.assertEqual(day4["settled_cash"], Decimal("20150.00"))
        self.assertEqual(day4["pending_settlement"], Decimal("0.00"))

    def test_oversell_rejected_when_shorting_disabled(self) -> None:
        engine = PortfolioEngine(config=EngineConfig(allow_short_positions=False))
        engine.apply_events([
            DepositEvent(event_id="D1", timestamp=utc(2026, 1, 5, 9), currency="GBP", amount=Decimal("5000.00")),
            TradeEvent(
                event_id="B1",
                timestamp=utc(2026, 1, 5, 10),
                instrument_id="AZN.L",
                side=TradeSide.BUY,
                quantity=Decimal("10"),
                price=Decimal("100.00"),
                currency="GBP",
            ),
        ])
        with self.assertRaises(InsufficientPositionError):
            engine.apply_event(
                TradeEvent(
                    event_id="S1",
                    timestamp=utc(2026, 1, 5, 11),
                    instrument_id="AZN.L",
                    side=TradeSide.SELL,
                    quantity=Decimal("11"),
                    price=Decimal("105.00"),
                    currency="GBP",
                )
            )

    def test_reverse_split_with_cash_in_lieu_preserves_balance(self) -> None:
        engine = PortfolioEngine()
        engine.apply_events([
            DepositEvent(event_id="D1", timestamp=utc(2026, 1, 5, 9), currency="USD", amount=Decimal("1000.00")),
            TradeEvent(
                event_id="B1",
                timestamp=utc(2026, 1, 5, 10),
                instrument_id="XYZ",
                side=TradeSide.BUY,
                quantity=Decimal("10"),
                price=Decimal("50.00"),
                currency="USD",
            ),
            StockSplitEvent(
                event_id="RS1",
                timestamp=utc(2026, 1, 6, 8),
                instrument_id="XYZ",
                numerator=Decimal("1"),
                denominator=Decimal("2"),
                cash_in_lieu=Decimal("12.50"),
                currency="USD",
            ),
        ])
        self.assertEqual(engine.lots.quantity_held("XYZ"), Decimal("5"))
        self.assertEqual(engine.lots.open_positions()["XYZ"].total_cost, Decimal("500.00"))
        self.assertTrue(engine.ledger.is_balanced())


if __name__ == "__main__":
    unittest.main()
