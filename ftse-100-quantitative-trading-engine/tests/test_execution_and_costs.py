"""Tests for UK equity transaction costs, delisting settlement, and P&L/turnover reconciliation."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal
import unittest

from ftse_quant.config import BacktestConfig, CostConfig
from ftse_quant.data.store import PointInTimeStore
from ftse_quant.data.synthetic import generate_synthetic_ftse_dataset
from ftse_quant.engine import QuantitativeEngine
from ftse_quant.execution.costs import calculate_execution_costs
from ftse_quant.execution.simulator import EventFillSimulator
from ftse_quant.models import Order, OrderReason, Side


class TestExecutionAndCosts(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.dataset = generate_synthetic_ftse_dataset(seed=42)
        cls.store = PointInTimeStore.from_dataset(cls.dataset)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.store.close()

    def test_uk_cost_model_sdrt_ptm_commission_and_exemptions(self) -> None:
        base_cfg = CostConfig()

        # 1. Qualifying UK equity BUY > GBP 10,000 -> spread + comm + 50bps SDRT + GBP 1 PTM
        fill_px, gross, costs = calculate_execution_costs(
            side=Side.BUY,
            quantity=1000,
            reference_open_price=Decimal("20.0000"),
            sdrt_eligible=True,
            config=base_cfg,
        )
        self.assertEqual(fill_px, Decimal("20.0100"))  # +5 bps half-spread
        self.assertEqual(gross, Decimal("20010.00"))
        self.assertEqual(costs.spread_cost, Decimal("10.00"))
        self.assertEqual(costs.commission, Decimal("10.00"))  # 5 bps of 20010.00 = 10.005 -> 10.00 (ROUND_HALF_EVEN)
        self.assertEqual(costs.sdrt_tax, Decimal("100.05"))  # 50 bps of 20010.00
        self.assertEqual(costs.ptm_levy, Decimal("1.00"))

        # 2. SELL on UK equity -> NO SDRT
        _px_s, _g_s, costs_sell = calculate_execution_costs(
            side=Side.SELL,
            quantity=1000,
            reference_open_price=Decimal("20.0000"),
            sdrt_eligible=True,
            config=base_cfg,
        )
        self.assertEqual(costs_sell.sdrt_tax, Decimal("0.00"))
        self.assertEqual(costs_sell.ptm_levy, Decimal("1.00"))

        # 3. BUY on SDRT-exempt non-UK equity below PTM threshold -> NO SDRT, NO PTM, min comm £5
        _px_e, _g_e, costs_exempt = calculate_execution_costs(
            side=Side.BUY,
            quantity=100,
            reference_open_price=Decimal("10.0000"),
            sdrt_eligible=False,
            config=base_cfg,
        )
        self.assertEqual(costs_exempt.sdrt_tax, Decimal("0.00"))
        self.assertEqual(costs_exempt.ptm_levy, Decimal("0.00"))
        self.assertEqual(costs_exempt.commission, Decimal("5.00"))

        # 4. Failure cases: non-positive qty or price
        with self.assertRaises(ValueError):
            calculate_execution_costs(Side.BUY, 0, Decimal("10.00"), True, base_cfg)
        with self.assertRaises(ValueError):
            calculate_execution_costs(Side.BUY, 10, Decimal("-1.00"), True, base_cfg)

    def test_zero_cost_base_cost_and_high_cost_reconcile_pnl_and_turnover(self) -> None:
        engine = QuantitativeEngine(self.store)

        zero_cfg = BacktestConfig(costs=CostConfig.zero_cost())
        base_cfg = BacktestConfig(costs=CostConfig())
        high_cfg = BacktestConfig(costs=CostConfig.high_cost())

        res_zero = engine.run_backtest(zero_cfg)
        res_base = engine.run_backtest(base_cfg)
        res_high = engine.run_backtest(high_cfg)

        for label, res in (("zero", res_zero), ("base", res_base), ("high", res_high)):
            recon = res.simulation.reconciliation
            self.assertTrue(
                recon.reconciled,
                msg=f"{label} run failed accounting reconciliation: discrepancy={recon.discrepancy_gbp}",
            )
            self.assertEqual(
                recon.discrepancy_gbp,
                Decimal("0.00"),
                msg=f"{label} run had non-zero reconciliation discrepancy: {recon.discrepancy_gbp}",
            )
            # Cash must never go negative on any trading day
            for state in res.simulation.daily_states:
                self.assertGreaterEqual(
                    state.cash,
                    Decimal("0.00"),
                    msg=f"Negative cash on {state.trading_date} in {label} run: {state.cash}",
                )

        # Zero cost has literally 0.00 explicit and spread costs
        self.assertEqual(res_zero.metrics.total_explicit_costs_gbp, Decimal("0.00"))
        self.assertEqual(res_zero.metrics.total_spread_costs_gbp, Decimal("0.00"))
        self.assertEqual(res_zero.metrics.total_all_in_costs_gbp, Decimal("0.00"))

        # Monotonic cost impact across regimes
        self.assertGreater(res_base.metrics.total_all_in_costs_gbp, Decimal("0.00"))
        self.assertGreater(
            res_high.metrics.total_all_in_costs_gbp, res_base.metrics.total_all_in_costs_gbp
        )
        self.assertGreater(
            res_zero.simulation.reconciliation.ending_nav,
            res_base.simulation.reconciliation.ending_nav,
        )
        self.assertGreater(
            res_base.simulation.reconciliation.ending_nav,
            res_high.simulation.reconciliation.ending_nav,
        )

        # Turnover is positive and consistent across regimes
        self.assertGreater(res_zero.metrics.annualized_turnover_two_way, 0.1)
        self.assertGreater(res_high.metrics.annualized_turnover_two_way, 0.1)

    def test_delisting_triggers_automatic_cash_liquidation(self) -> None:
        # SYN_DEBN delists on 2023-07-17 in the synthetic dataset
        delist_date = date(2023, 7, 17)
        pre_dates = self.store.get_trading_dates(date(2023, 7, 10), delist_date)
        buy_date = pre_dates[0]
        buy_bar = self.store.get_raw_bar("SYN_DEBN", buy_date)
        assert buy_bar is not None

        cfg = BacktestConfig(initial_capital_gbp=Decimal("100000.00"), costs=CostConfig.zero_cost())
        sim = EventFillSimulator(self.store, cfg)

        buy_order = Order(
            client_order_id="buy-debn-1",
            correlation_id="delist-test",
            ticker="SYN_DEBN",
            side=Side.BUY,
            quantity=1000,
            signal_date=date(2023, 7, 7),
            execution_date=buy_date,
            reference_price=buy_bar.open,
            reason=OrderReason.REBALANCE,
            estimated_notional=buy_bar.open * Decimal("1000"),
        )

        for idx, d in enumerate(pre_dates):
            sim.process_trading_day(d, [buy_order] if idx == 0 else [])

        # Position must be fully liquidated on delisting day
        self.assertNotIn("SYN_DEBN", sim.positions)
        out = sim.finalize()
        self.assertTrue(out.reconciliation.reconciled)
        delist_fills = [f for f in out.fills if f.reason == OrderReason.DELISTING_LIQUIDATION]
        self.assertEqual(len(delist_fills), 1)
        self.assertEqual(delist_fills[0].ticker, "SYN_DEBN")
        self.assertEqual(delist_fills[0].execution_date, delist_date)


if __name__ == "__main__":
    unittest.main()
