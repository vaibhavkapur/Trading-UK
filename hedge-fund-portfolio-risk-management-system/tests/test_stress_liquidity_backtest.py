"""Tests for stress testing, liquidity proxies, and VaR backtesting (Kupiec POF)."""

from __future__ import annotations

import unittest
from decimal import Decimal
from pathlib import Path

from hedge_fund_risk.backtest import (
    chi2_df1_survival,
    classify_basel_zone,
    kupiec_pof_test,
    run_var_backtest,
)
from hedge_fund_risk.config import load_config
from hedge_fund_risk.models import StressScenario
from hedge_fund_risk.snapshot import build_valuation_snapshot
from hedge_fund_risk.stress import (
    compute_liquidity_summary,
    load_stress_scenarios,
    run_stress_scenarios,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestStressLiquidityBacktest(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_config(REPO_ROOT / "configs" / "default_risk_config.json")

    def test_hand_calculated_multi_asset_stress_with_option_convexity_and_fx(self) -> None:
        """Verify equity shock, USD FX shock, rate +100bp shock, and long put delta-gamma payoff."""
        pos = {
            "fund_id": "STRESS_TEST",
            "as_of_date": "2026-06-15",
            "as_of_timestamp": "2026-06-15T16:30:00+01:00",
            "base_currency": "GBP",
            "cash_balances": [
                {"currency": "GBP", "amount": "500000.00"},
                {"currency": "USD", "amount": "100000.00"},  # £80,000 at 0.80
            ],
            "positions": [
                {
                    "instrument_id": "EQ_US",
                    "name": "US Equity",
                    "asset_class": "equity",
                    "sector": "Tech",
                    "region": "US",
                    "currency": "USD",
                    "quantity": "1000",
                    "contract_multiplier": "1",
                },
                {
                    "instrument_id": "GILT",
                    "name": "UK Gilt",
                    "asset_class": "rates",
                    "sector": "Sovereign",
                    "region": "UK",
                    "currency": "GBP",
                    "quantity": "200000",
                    "contract_multiplier": "0.01",
                },
                {
                    "instrument_id": "PUT_OPT",
                    "name": "Index Put",
                    "asset_class": "equity_option",
                    "sector": "Hedge",
                    "region": "UK",
                    "currency": "GBP",
                    "quantity": "10",
                    "contract_multiplier": "10",
                    "is_nonlinear": True,
                },
            ],
        }
        mkt = {
            "fx_rates_to_gbp": {
                "GBP": {"rate": "1.0", "timestamp": "2026-06-15T16:30:00+01:00", "source": "T"},
                "USD": {"rate": "0.80", "timestamp": "2026-06-15T16:30:00+01:00", "source": "T"},
            },
            "quotes": {
                "EQ_US": {
                    "price": "125.00",  # $125k * 0.80 = £100,000
                    "currency": "USD",
                    "timestamp": "2026-06-15T16:30:00+01:00",
                    "adv_units": "50000",
                    "bid_ask_bps": 4.0,
                    "factor_betas": {"US_EQUITY": 1.0},
                },
                "GILT": {
                    "price": "100.00",  # £200,000
                    "currency": "GBP",
                    "timestamp": "2026-06-15T16:30:00+01:00",
                    "adv_units": "5000000",
                    "bid_ask_bps": 4.0,
                    "modified_duration": 8.0,
                    "factor_betas": {"UK_RATES_BP": -0.0008},
                },
                "PUT_OPT": {
                    "price": "100.00",  # 10 * 10 * 100 = £10,000
                    "currency": "GBP",
                    "timestamp": "2026-06-15T16:30:00+01:00",
                    "adv_units": "20",  # 20% ADV = 4/day -> 10/4 = 2.5d DTL
                    "bid_ask_bps": 20.0,
                    "delta": -0.30,
                    "gamma": 0.0005,
                    "underlying_price": "8000.00",
                    "factor_betas": {"UK_EQUITY": -1.0},
                },
            },
        }
        snap = build_valuation_snapshot(pos, mkt, self.config)
        liq = compute_liquidity_summary(snap, self.config)

        # Verify PUT_OPT DTL = 10 / (20 * 0.20) = 2.5 days
        put_liq = next(p for p in liq.positions if p.instrument_id == "PUT_OPT")
        self.assertAlmostEqual(put_liq.days_to_liquidate, 2.5, places=4)

        scen = StressScenario(
            scenario_id="HAND_SHOCK",
            name="Combined Shock",
            category="synthetic",
            description="Test combined equity, GBP/USD, and UK rates shock",
            factor_shocks={"US_EQUITY": -0.10, "UK_EQUITY": -0.10, "UK_RATES_BP": 100.0},
            fx_shocks={"USD": 0.10},  # USD strengthens +10% vs GBP
            liquidity_spread_multiplier=2.0,
        )
        res = run_stress_scenarios(snap, [scen], liq, self.config)[0]

        # Hand calculations:
        # 1) EQ_US (£100,000): (1 - 0.10)*(1 + 0.10) - 1 = -0.01 => -£1,000.00
        # 2) GILT (£200,000): 100bp * -0.0008 = -8% => -£16,000.00
        # 3) PUT_OPT (Q=10, M=10, S0=8000, r=-10% => dS=-800):
        #    unit pnl = -0.30*(-800) + 0.5*0.0005*(-800)^2 = 240 + 160 = +400
        #    total option pnl = 10 * 10 * 400 = +£40,000.00
        # 4) CASH_USD (£80,000): +10% FX => +£8,000.00
        # Total Market P&L = -1,000 - 16,000 + 40,000 + 8,000 = +£31,000.00
        self.assertEqual(res.by_asset_class_pnl_gbp["equity"], Decimal("-1000.00"))
        self.assertEqual(res.by_asset_class_pnl_gbp["rates"], Decimal("-16000.00"))
        self.assertEqual(res.by_asset_class_pnl_gbp["equity_option"], Decimal("40000.00"))
        self.assertEqual(res.by_asset_class_pnl_gbp["cash_fx"], Decimal("8000.00"))
        self.assertEqual(res.pnl_gbp, Decimal("31000.00"))
        self.assertEqual(
            res.liquidity_cost_gbp,
            liq.total_normal_liquidation_cost_gbp * Decimal("2"),
        )

    def test_kupiec_pof_and_basel_zones(self) -> None:
        # Chi2(1) survival at 3.841459 should be ~0.05
        self.assertAlmostEqual(chi2_df1_survival(3.841459), 0.05, places=4)

        # At 99% over 250 days, 2 or 3 exceptions should NOT reject and be GREEN
        lr_ok, p_ok, rej_ok = kupiec_pof_test(250, 3, 0.99, 0.05)
        self.assertFalse(rej_ok)
        self.assertGreater(p_ok, 0.05)
        self.assertEqual(classify_basel_zone(250, 3), "GREEN")

        # 7 exceptions over 250 days -> AMBER
        self.assertEqual(classify_basel_zone(250, 7), "AMBER")

        # 15 exceptions over 250 days -> RED and Kupiec rejects at 5%
        lr_bad, p_bad, rej_bad = kupiec_pof_test(250, 15, 0.99, 0.05)
        self.assertTrue(rej_bad)
        self.assertLess(p_bad, 0.001)
        self.assertGreater(lr_bad, 10.0)
        self.assertEqual(classify_basel_zone(250, 15), "RED")

    def test_rolling_backtest_detects_injected_tail_exceptions(self) -> None:
        # 150 days: mostly small moves (-3..+3), with 5 escalating tail shocks after window=100
        dates = [f"2026-01-{i:03d}" for i in range(150)]
        pnls = [float((i % 7) - 3) for i in range(150)]
        for shock_idx, shock_pnl in (
            (105, -500.0),
            (106, -600.0),
            (120, -700.0),
            (135, -800.0),
            (149, -900.0),
        ):
            pnls[shock_idx] = shock_pnl  # exceeds rolling 99% VaR

        bt = run_var_backtest(dates, pnls, confidence_level=0.99, rolling_window_days=100)
        self.assertEqual(bt.observations_tested, 50)
        self.assertEqual(bt.exception_count, 5)
        self.assertEqual(bt.consecutive_exceptions_max, 2)
        self.assertTrue(bt.kupiec_rejected)
        self.assertEqual(bt.basel_zone, "RED")

    def test_fixture_stress_scenarios_load(self) -> None:
        scenarios, digest = load_stress_scenarios(REPO_ROOT / "fixtures" / "stress_scenarios.json")
        self.assertGreaterEqual(len(scenarios), 5)
        self.assertEqual(len(digest), 16)


if __name__ == "__main__":
    unittest.main()
