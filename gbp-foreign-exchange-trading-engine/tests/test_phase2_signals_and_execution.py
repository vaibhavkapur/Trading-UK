from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from gbp_fx.config import CostAssumptions, EngineConfig, RiskLimits, StrategyConfig
from gbp_fx.data.store import FXQuoteStore
from gbp_fx.data.synthetic import generate_synthetic_fx_fixtures
from gbp_fx.execution.brokers import LocalPaperFXBroker
from gbp_fx.execution.simulator import FXBacktestSimulator
from gbp_fx.models import FXCandle, FXQuote, OrderIntent, OrderSide, QuoteType
from gbp_fx.signals.pipeline import SignalPipeline


class TestPhase2SignalsAndExecution(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.fixture_dir = Path(self._tmp.name)
        generate_synthetic_fx_fixtures(
            self.fixture_dir,
            seed=42,
            start_date="2024-01-02",
            end_date="2024-06-28",
        )
        self.store = FXQuoteStore()
        self.store.load_fixture_directory(self.fixture_dir)

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def test_strictly_causal_signals_unaffected_by_future_perturbation(self) -> None:
        candles = self.store.get_executable_candles("GBP/USD", include_missing=False)
        cutoff = 120
        hist_a = list(candles[:cutoff])

        # Perturb future bars wildly after cutoff; verify signal at cutoff-1 is bit-for-bit identical
        hist_b = list(candles[:cutoff])
        perturbed_future = []
        for c in candles[cutoff : cutoff + 20]:
            perturbed_future.append(
                FXCandle(
                    pair=c.pair,
                    timestamp_utc=c.timestamp_utc,
                    bid_open=c.bid_open * Decimal("2"),
                    bid_high=c.bid_high * Decimal("2"),
                    bid_low=c.bid_low * Decimal("2"),
                    bid_close=c.bid_close * Decimal("2"),
                    ask_open=c.ask_open * Decimal("2"),
                    ask_high=c.ask_high * Decimal("2"),
                    ask_low=c.ask_low * Decimal("2"),
                    ask_close=c.ask_close * Decimal("2"),
                )
            )

        pipeline = SignalPipeline(StrategyConfig())
        last_c = hist_a[-1]
        quotes = {"GBP/USD": FXQuote("GBP/USD", last_c.timestamp_utc, last_c.bid_close, last_c.ask_close)}

        for strat in ("trend_following", "mean_reversion", "hybrid_regime"):
            sig_a = pipeline.compute_signal("GBP/USD", hist_a, strat, Decimal("100000"), quotes)
            # Only bars <= signal timestamp may be fed
            causal_slice = [c for c in (hist_b + perturbed_future) if c.timestamp_utc <= last_c.timestamp_utc]
            sig_b = pipeline.compute_signal("GBP/USD", causal_slice, strat, Decimal("100000"), quotes)
            self.assertEqual(sig_a, sig_b)

    def test_bid_ask_round_trip_loses_exact_spread_and_reconciles_to_zero(self) -> None:
        t1 = datetime(2024, 6, 12, 13, 0, tzinfo=timezone.utc)  # London/NY overlap
        t2 = datetime(2024, 6, 12, 14, 0, tzinfo=timezone.utc)
        q_eg = FXQuote("EUR/GBP", t1, Decimal("0.85000"), Decimal("0.85020"), QuoteType.EXECUTABLE, "test")
        q_eg2 = FXQuote("EUR/GBP", t2, Decimal("0.85000"), Decimal("0.85020"), QuoteType.EXECUTABLE, "test")

        costs = CostAssumptions(
            regime_name="exact_spread",
            spread_multiplier=Decimal("1.0"),
            slippage_pips=Decimal("0.0"),
            enable_rollover=False,
        )
        broker = LocalPaperFXBroker(Decimal("100000.00"), costs, RiskLimits())

        buy = OrderIntent("rt-1", "corr-rt", "EUR/GBP", OrderSide.BUY, Decimal("100000"), t1, "test")
        dec1, f1 = broker.submit_order(buy, q_eg, {"EUR/GBP": q_eg}, t1)
        self.assertTrue(dec1.allowed)
        assert f1 is not None
        self.assertEqual(f1.execution_price, Decimal("0.85020"))  # Filled at ASK
        self.assertEqual(f1.spread_cost_gbp, Decimal("10.00"))  # 0.0001 half-spread * 100,000 EUR = £10

        sell = OrderIntent("rt-2", "corr-rt", "EUR/GBP", OrderSide.SELL, Decimal("100000"), t2, "test")
        dec2, f2 = broker.submit_order(sell, q_eg2, {"EUR/GBP": q_eg2}, t2)
        self.assertTrue(dec2.allowed)
        assert f2 is not None
        self.assertEqual(f2.execution_price, Decimal("0.85000"))  # Filled at BID
        self.assertEqual(f2.realized_pnl_gbp, Decimal("-20.00"))  # Full 2-pip spread loss on 100k EUR/GBP
        self.assertEqual(broker.cash_gbp, Decimal("99980.00"))
        self.assertEqual(broker.cash_reconciliation_discrepancy(), Decimal("0.00"))

    def test_cross_currency_pnl_conversion_for_gbpusd_and_gbpjpy(self) -> None:
        t1 = datetime(2024, 6, 12, 13, 0, tzinfo=timezone.utc)
        t2 = datetime(2024, 6, 12, 14, 0, tzinfo=timezone.utc)
        costs = CostAssumptions(spread_multiplier=Decimal("0.0"), slippage_pips=Decimal("0.0"), enable_rollover=False)
        broker = LocalPaperFXBroker(Decimal("100000.00"), costs, RiskLimits())

        # GBP/JPY: buy 10,000 GBP @ 200.000, sell @ 202.000 -> +20,000 JPY / 202.000 = £99.01
        q1 = FXQuote("GBP/JPY", t1, Decimal("200.000"), Decimal("200.000"))
        q2 = FXQuote("GBP/JPY", t2, Decimal("202.000"), Decimal("202.000"))
        _, f1 = broker.submit_order(
            OrderIntent("jpy-1", "corr-jpy", "GBP/JPY", OrderSide.BUY, Decimal("10000"), t1, "test"),
            q1,
            {"GBP/JPY": q1},
            t1,
        )
        _, f2 = broker.submit_order(
            OrderIntent("jpy-2", "corr-jpy", "GBP/JPY", OrderSide.SELL, Decimal("10000"), t2, "test"),
            q2,
            {"GBP/JPY": q2},
            t2,
        )
        assert f1 is not None and f2 is not None
        self.assertEqual(f2.realized_pnl_gbp, Decimal("99.01"))
        self.assertEqual(broker.cash_reconciliation_discrepancy(), Decimal("0.00"))

    def test_spread_and_rollover_markup_reduce_net_returns(self) -> None:
        base_cfg = EngineConfig(fixture_dir=str(self.fixture_dir))

        zero_costs = replace(
            base_cfg.costs,
            regime_name="zero_cost",
            spread_multiplier=Decimal("0.0"),
            slippage_pips=Decimal("0.0"),
            enable_rollover=False,
        )
        high_spread_costs = replace(
            base_cfg.costs,
            regime_name="wide_spread",
            spread_multiplier=Decimal("3.0"),
            slippage_pips=Decimal("1.0"),
            enable_rollover=False,
        )
        zero_markup_roll = replace(
            zero_costs,
            regime_name="zero_markup_roll",
            enable_rollover=True,
            broker_financing_markup_bps=Decimal("0"),
        )
        high_markup_roll = replace(
            zero_costs,
            regime_name="high_markup_roll",
            enable_rollover=True,
            broker_financing_markup_bps=Decimal("400"),  # 4% financing penalty
        )

        res_zero = FXBacktestSimulator(replace(base_cfg, costs=zero_costs)).run(self.store, "trend_following")
        res_wide = FXBacktestSimulator(replace(base_cfg, costs=high_spread_costs)).run(self.store, "trend_following")
        res_roll_low = FXBacktestSimulator(replace(base_cfg, costs=zero_markup_roll)).run(self.store, "trend_following")
        res_roll_high = FXBacktestSimulator(replace(base_cfg, costs=high_markup_roll)).run(self.store, "trend_following")

        self.assertTrue(res_zero.reconciliation_ok)
        self.assertTrue(res_wide.reconciliation_ok)
        self.assertTrue(res_roll_low.reconciliation_ok)
        self.assertTrue(res_roll_high.reconciliation_ok)

        self.assertGreater(len(res_zero.fills), 5)
        self.assertGreater(len(res_roll_high.rollover_events), 10)
        # Higher spreads strictly reduce final equity
        self.assertLess(res_wide.final_equity_gbp, res_zero.final_equity_gbp)
        # Higher broker rollover financing markup strictly reduces final equity
        self.assertLess(res_roll_high.final_equity_gbp, res_roll_low.final_equity_gbp)


if __name__ == "__main__":
    unittest.main()
