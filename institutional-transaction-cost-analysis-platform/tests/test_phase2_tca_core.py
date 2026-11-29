"""Phase 2 tests: buy/sell sign conventions, non-lookahead quotes, Perold IS decomposition, and FX conversion."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import unittest

from tca_platform.application.service import TCAPipelineService
from tca_platform.domain.calculator import signed_slippage_bps
from tca_platform.domain.config import TCAConfig
from tca_platform.domain.fx import FxConverter
from tca_platform.domain.market_data import MarketTapeIndex
from tca_platform.domain.models import DataQualityStatus, FxRate, MarketQuote, Side

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestPhase2TCACore(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = TCAConfig()

    def test_buy_and_sell_signed_slippage_conventions(self) -> None:
        # BUY above benchmark = positive bps (cost); BUY below benchmark = negative bps (improvement)
        self.assertEqual(
            signed_slippage_bps(Side.BUY, Decimal("100.50"), Decimal("100.00"), self.cfg),
            Decimal("50.0000"),
        )
        self.assertEqual(
            signed_slippage_bps(Side.BUY, Decimal("99.50"), Decimal("100.00"), self.cfg),
            Decimal("-50.0000"),
        )
        # SELL below benchmark = positive bps (cost); SELL above benchmark = negative bps (improvement)
        self.assertEqual(
            signed_slippage_bps(Side.SELL, Decimal("99.50"), Decimal("100.00"), self.cfg),
            Decimal("50.0000"),
        )
        self.assertEqual(
            signed_slippage_bps(Side.SELL, Decimal("100.50"), Decimal("100.00"), self.cfg),
            Decimal("-50.0000"),
        )

    def test_future_quotes_cannot_be_used_as_arrival_benchmarks(self) -> None:
        arrival_ts = datetime(2026, 3, 18, 9, 0, 0, tzinfo=timezone.utc)
        future_quote = MarketQuote(
            instrument="TEST.L",
            ts=datetime(2026, 3, 18, 9, 0, 1, tzinfo=timezone.utc),  # 1s AFTER arrival
            bid=Decimal("99.90"),
            ask=Decimal("100.10"),
            bid_size=Decimal("1000"),
            ask_size=Decimal("1000"),
            currency="GBP",
        )
        tape = MarketTapeIndex(quotes=[future_quote], trades=[], config=self.cfg)
        quote, status, reasons, _ = tape.asof_quote("TEST.L", arrival_ts, currency="GBP")
        self.assertIsNone(quote)
        self.assertEqual(status, DataQualityStatus.INSUFFICIENT_DATA)
        self.assertIn("NO_PRIOR_QUOTE_LOOKAHEAD_BLOCKED", reasons)

    def test_stale_quote_rejected_beyond_max_age(self) -> None:
        arrival_ts = datetime(2026, 3, 18, 9, 5, 0, tzinfo=timezone.utc)
        stale_quote = MarketQuote(
            instrument="TEST.L",
            ts=datetime(2026, 3, 18, 9, 3, 0, tzinfo=timezone.utc),  # 120s old > 60s max
            bid=Decimal("99.90"),
            ask=Decimal("100.10"),
            bid_size=Decimal("1000"),
            ask_size=Decimal("1000"),
            currency="GBP",
        )
        tape = MarketTapeIndex(quotes=[stale_quote], trades=[], config=self.cfg)
        quote, status, reasons, age = tape.asof_quote("TEST.L", arrival_ts, currency="GBP")
        self.assertIsNone(quote)
        self.assertEqual(status, DataQualityStatus.INSUFFICIENT_DATA)
        self.assertIn("STALE_QUOTE", reasons)
        self.assertEqual(age, Decimal("120.0"))

    def test_fx_converter_strict_asof_inverse_and_staleness(self) -> None:
        t0 = datetime(2026, 3, 18, 9, 0, 0, tzinfo=timezone.utc)
        t_future = datetime(2026, 3, 18, 9, 5, 0, tzinfo=timezone.utc)
        fx = FxConverter(
            rates=[
                FxRate("GBP", "EUR", t0, Decimal("1.250000")),
                FxRate("USD", "GBP", t_future, Decimal("0.800000")),
            ],
            config=self.cfg,
        )
        # Inverse pair EUR -> GBP at t0 = 1 / 1.25 = 0.8
        rate, _, status, _ = fx.get_rate("EUR", "GBP", t0)
        self.assertEqual(status, DataQualityStatus.VALID)
        self.assertEqual(rate, Decimal("0.8"))

        # Future USD -> GBP rate MUST NOT be used at t0
        rate_u, _, status_u, reasons_u = fx.get_rate("USD", "GBP", t0)
        self.assertIsNone(rate_u)
        self.assertEqual(status_u, DataQualityStatus.INSUFFICIENT_DATA)
        self.assertIn("NO_PRIOR_FX_LOOKAHEAD_BLOCKED", reasons_u)

    def test_hand_calculated_golden_cases_match_exact_perold_decomposition(self) -> None:
        service = TCAPipelineService(config=self.cfg)
        golden_path = PROJECT_ROOT / "fixtures" / "golden_cases.json"
        verification = service.verify_golden_cases(golden_path)
        self.assertTrue(
            verification["passed"],
            msg=f"Golden-case verification failed: {verification['checks']}",
        )
        self.assertEqual(verification["checked_orders"], 4)

        # Verify Perold accounting identity: delay + execution + fees + opportunity == total_is
        for order in verification["report"].parent_results:
            is_m = order.implementation_shortfall
            if is_m.total_is_local is not None:
                recomputed = (
                    is_m.delay_cost_local
                    + is_m.execution_cost_local
                    + is_m.explicit_fees_local
                    + is_m.opportunity_cost_local
                )
                self.assertEqual(recomputed, is_m.total_is_local)


if __name__ == "__main__":
    unittest.main()
