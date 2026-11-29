"""Phase 3 tests: FX rate graph triangulation, fail-closed missing/stale checks, and P&L attribution."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from decimal import Decimal

from portfolio_engine.config import EngineConfig
from portfolio_engine.engine import PortfolioEngine
from portfolio_engine.errors import (
    MissingFxRateError,
    MissingPriceError,
    StaleFxRateError,
    StalePriceError,
)
from portfolio_engine.fx import FxRateGraph, FxRateQuote
from portfolio_engine.market_data import MarketPriceStore, PriceQuote
from portfolio_engine.models import DepositEvent, FxConversionEvent, TradeEvent, TradeSide


def utc(year: int, month: int, day: int, hour: int = 12) -> datetime:
    return datetime(year, month, day, hour, 0, tzinfo=timezone.utc)


class TestPhase3FxAndAttribution(unittest.TestCase):
    def test_fx_graph_direct_inverse_and_multihop_triangulation(self) -> None:
        graph = FxRateGraph(
            quotes=[
                FxRateQuote(base_ccy="GBP", quote_ccy="EUR", rate=Decimal("1.2000"), as_of=utc(2026, 1, 5, 17)),
                FxRateQuote(base_ccy="EUR", quote_ccy="CHF", rate=Decimal("0.9500"), as_of=utc(2026, 1, 5, 17)),
            ]
        )

        # Direct
        gbp_eur = graph.get_rate("GBP", "EUR", utc(2026, 1, 5, 17))
        self.assertEqual(gbp_eur.rate, Decimal("1.2000000000"))
        self.assertEqual(gbp_eur.path, ("GBP", "EUR"))

        # Inverse
        eur_gbp = graph.get_rate("EUR", "GBP", utc(2026, 1, 5, 17))
        self.assertAlmostEqual(float(eur_gbp.rate), 1.0 / 1.2, places=8)

        # 2-hop triangulation: CHF -> EUR -> GBP
        chf_gbp = graph.get_rate("CHF", "GBP", utc(2026, 1, 5, 17))
        self.assertEqual(chf_gbp.path, ("CHF", "EUR", "GBP"))
        expected = 1.0 / (1.2 * 0.95)
        self.assertAlmostEqual(float(chf_gbp.rate), expected, places=8)

    def test_missing_as_of_fx_rate_blocks_nav_no_silent_zero(self) -> None:
        # Quote exists ONLY in the future (Jan 6), NOT as-of Jan 5
        fx = FxRateGraph(
            quotes=[
                FxRateQuote(base_ccy="GBP", quote_ccy="USD", rate=Decimal("1.25"), as_of=utc(2026, 1, 6, 17))
            ]
        )
        engine = PortfolioEngine(fx_graph=fx)
        engine.apply_event(
            DepositEvent(event_id="D-USD", timestamp=utc(2026, 1, 5, 10), currency="USD", amount=Decimal("1000.00"))
        )

        with self.assertRaises(MissingFxRateError):
            engine.value_portfolio(utc(2026, 1, 5, 17))

        # As-of Jan 6 succeeds
        snap = engine.value_portfolio(utc(2026, 1, 6, 17))
        self.assertEqual(snap.nav_base, Decimal("800.00"))

    def test_stale_fx_and_stale_or_missing_price_block_nav(self) -> None:
        cfg = EngineConfig(max_fx_staleness_hours=24, max_price_staleness_hours=24)
        fx = FxRateGraph(
            quotes=[FxRateQuote(base_ccy="GBP", quote_ccy="USD", rate=Decimal("1.25"), as_of=utc(2026, 1, 1, 17))],
            max_staleness_hours=24,
        )
        prices = MarketPriceStore(max_staleness_hours=24)
        engine = PortfolioEngine(config=cfg, fx_graph=fx, price_store=prices)
        engine.apply_events([
            DepositEvent(event_id="D1", timestamp=utc(2026, 1, 5, 9), currency="USD", amount=Decimal("5000.00")),
            TradeEvent(
                event_id="B1",
                timestamp=utc(2026, 1, 5, 10),
                instrument_id="AAPL",
                side=TradeSide.BUY,
                quantity=Decimal("10"),
                price=Decimal("200.00"),
                currency="USD",
            ),
        ])

        # Stale FX blocked first
        with self.assertRaises(StaleFxRateError):
            engine.value_portfolio(utc(2026, 1, 5, 17))

        # Add fresh FX -> now missing market price blocks NAV
        fx.add_quote(FxRateQuote(base_ccy="GBP", quote_ccy="USD", rate=Decimal("1.25"), as_of=utc(2026, 1, 5, 17)))
        with self.assertRaises(MissingPriceError):
            engine.value_portfolio(utc(2026, 1, 5, 17))

        # Add stale price -> blocked by StalePriceError
        prices.add_quote(
            PriceQuote(instrument_id="AAPL", currency="USD", price=Decimal("205.00"), as_of=utc(2026, 1, 2, 17))
        )
        with self.assertRaises(StalePriceError):
            engine.value_portfolio(utc(2026, 1, 5, 17))

        # Add fresh price -> succeeds cleanly
        prices.add_quote(
            PriceQuote(instrument_id="AAPL", currency="USD", price=Decimal("210.00"), as_of=utc(2026, 1, 5, 17))
        )
        snap = engine.value_portfolio(utc(2026, 1, 5, 17))
        # Cash = $3,000 + Position = $2,100 = $5,100 / 1.25 = £4,080.00
        self.assertEqual(snap.nav_base, Decimal("4080.00"))

    def test_exact_separation_of_local_return_and_fx_translation(self) -> None:
        # Day 1: Deposit £50,000, convert to $62,500 at 0.80 GBP/USD (GBP/USD=1.25), buy 100 AAPL @ $200.
        # Day 1 EOD: AAPL = $200, USD/GBP = 0.80 -> Opening Day 2: Position $20,000 (£16,000), Cash $42,500 (£34,000), NAV = £50,000.
        # Day 2 EOD: AAPL rises to $210 (+$1,000 local), USD/GBP strengthens from 0.80 to 0.82 -> Closing NAV = $63,500 * 0.82 = £52,070.
        # Expected exact attribution on Day 2:
        # - Local unrealised return at opening FX (0.80): $1,000 * 0.80 = £800.00
        # - Opening Position FX translation: $20,000 * 0.02 = £400.00
        # - Opening Cash FX translation:     $42,500 * 0.02 = £850.00
        # - FX x Return interaction:         $1,000  * 0.02 = £20.00
        # - Total = £2,070.00, Residual = £0.00!
        fx = FxRateGraph(
            quotes=[
                FxRateQuote(base_ccy="USD", quote_ccy="GBP", rate=Decimal("0.80"), as_of=utc(2026, 1, 5, 9)),
                FxRateQuote(base_ccy="USD", quote_ccy="GBP", rate=Decimal("0.80"), as_of=utc(2026, 1, 5, 17)),
                FxRateQuote(base_ccy="USD", quote_ccy="GBP", rate=Decimal("0.82"), as_of=utc(2026, 1, 6, 17)),
            ]
        )
        prices = MarketPriceStore(
            quotes=[
                PriceQuote(instrument_id="AAPL", currency="USD", price=Decimal("200.00"), as_of=utc(2026, 1, 5, 17)),
                PriceQuote(instrument_id="AAPL", currency="USD", price=Decimal("210.00"), as_of=utc(2026, 1, 6, 17)),
            ]
        )
        engine = PortfolioEngine(fx_graph=fx, price_store=prices)
        engine.apply_events([
            DepositEvent(event_id="D1", timestamp=utc(2026, 1, 5, 9), currency="GBP", amount=Decimal("50000.00")),
            FxConversionEvent(
                event_id="FX1",
                timestamp=utc(2026, 1, 5, 10),
                sell_currency="GBP",
                sell_amount=Decimal("50000.00"),
                buy_currency="USD",
                buy_amount=Decimal("62500.00"),
            ),
            TradeEvent(
                event_id="B1",
                timestamp=utc(2026, 1, 5, 11),
                instrument_id="AAPL",
                side=TradeSide.BUY,
                quantity=Decimal("100"),
                price=Decimal("200.00"),
                currency="USD",
            ),
        ])

        attr = engine.attribute_pnl(utc(2026, 1, 5, 17), utc(2026, 1, 6, 17))
        self.assertEqual(attr.opening_nav_base, Decimal("50000.00"))
        self.assertEqual(attr.closing_nav_base, Decimal("52070.00"))
        self.assertEqual(attr.nav_change_base, Decimal("2070.00"))
        self.assertEqual(attr.local_unrealised_pnl_base, Decimal("800.00"))
        self.assertEqual(attr.fx_opening_position_translation_base, Decimal("400.00"))
        self.assertEqual(attr.fx_opening_cash_translation_base, Decimal("850.00"))
        self.assertEqual(attr.fx_return_interaction_base, Decimal("20.00"))
        self.assertEqual(attr.residual_base, Decimal("0.00"))
        self.assertTrue(attr.within_tolerance)


if __name__ == "__main__":
    unittest.main()
