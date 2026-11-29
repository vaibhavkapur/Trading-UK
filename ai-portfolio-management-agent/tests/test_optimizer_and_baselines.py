"""Unit tests for Phase 2: constrained optimizer, transaction costs, rounding, no-trade, and baselines."""

from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from portfolio_agent.baselines import compute_equal_weight_allocation, evaluate_strategy_summary
from portfolio_agent.io_loader import (
    load_market_data_file,
    load_policy_file,
    load_portfolio_file,
)
from portfolio_agent.optimizer import optimize_rebalance
from portfolio_agent.risk import evaluate_constraints
from portfolio_agent.valuation import evaluate_portfolio_valuation


class TestOptimizerAndBaselines(unittest.TestCase):
    def setUp(self) -> None:
        self.policy = load_policy_file(PROJECT_ROOT / "configs" / "default_policy.json")
        self.portfolio = load_portfolio_file(PROJECT_ROOT / "fixtures" / "portfolio_base.json")
        self.aligned = load_portfolio_file(PROJECT_ROOT / "fixtures" / "portfolio_no_trade.json")
        self.market = load_market_data_file(PROJECT_ROOT / "fixtures" / "market_data_base.json")

    def test_constrained_rebalance_satisfies_all_constraints_after_rounding(self) -> None:
        val = evaluate_portfolio_valuation(self.portfolio, self.market, self.policy)
        opt = optimize_rebalance(val, self.market, self.policy)

        self.assertEqual(opt.status, "PROPOSED")
        self.assertGreater(len(opt.trades), 0)

        # Weights sum exactly to 1.0000 after Decimal rounding
        total_w = sum(opt.target_weights.values(), Decimal("0"))
        self.assertEqual(total_w, Decimal("1.0000"))

        # Re-verify constraints independently on rounded Decimal target weights
        check = evaluate_constraints(opt.target_weights, val.holdings, self.policy, val.weights)
        self.assertTrue(check.all_passed, msg=f"Violations remain: {check.violations}")
        self.assertLessEqual(opt.one_way_turnover, self.policy.constraints.max_one_way_turnover)

        # Tracking error and volatility should improve versus drifted initial portfolio
        assert opt.current_risk is not None and opt.target_risk is not None
        self.assertLess(opt.target_risk.tracking_error, opt.current_risk.tracking_error)
        self.assertLess(opt.target_risk.volatility, opt.current_risk.volatility)

        # Healthcare single-name position must be trimmed to <= 14.00%
        self.assertLessEqual(opt.target_weights["AZN_SYN"], Decimal("0.1400"))
        # Cash floor restored to >= 3.00%
        self.assertGreaterEqual(opt.target_weights["GBP_CASH"], Decimal("0.0300"))
        # Cost must be positive and sensible
        self.assertGreater(opt.estimated_total_cost_gbp, Decimal("0.00"))

    def test_uk_sdrt_applied_only_to_uk_stamp_duty_buys(self) -> None:
        # Make AZN_SYN underweight so the optimizer buys it (triggers 0.50% UK SDRT)
        positions = list(self.aligned.positions)
        for idx, p in enumerate(positions):
            if p.ticker == "AZN_SYN":
                positions[idx] = replace(p, quantity=Decimal("20.0000"))
            elif p.ticker == "GBP_CASH":
                positions[idx] = replace(p, quantity=Decimal("30000.0000"))
        custom_port = replace(self.aligned, positions=tuple(positions))
        val = evaluate_portfolio_valuation(custom_port, self.market, self.policy)
        opt = optimize_rebalance(val, self.market, self.policy)

        self.assertEqual(opt.status, "PROPOSED")
        azn_trade = next((t for t in opt.trades if t.ticker == "AZN_SYN"), None)
        self.assertIsNotNone(azn_trade)
        assert azn_trade is not None
        self.assertEqual(azn_trade.side, "BUY")
        self.assertGreater(azn_trade.stamp_duty_gbp, Decimal("0.00"))

        # Exempt ETFs must have 0.00 SDRT even on buys
        for tr in opt.trades:
            if tr.ticker != "AZN_SYN":
                self.assertEqual(tr.stamp_duty_gbp, Decimal("0.00"))

    def test_aligned_portfolio_triggers_no_trade(self) -> None:
        val = evaluate_portfolio_valuation(self.aligned, self.market, self.policy)
        opt = optimize_rebalance(val, self.market, self.policy)
        self.assertEqual(opt.status, "NO_TRADE")
        self.assertEqual(len(opt.trades), 0)
        self.assertEqual(opt.one_way_turnover, Decimal("0.0000"))
        self.assertEqual(opt.estimated_total_cost_gbp, Decimal("0.00"))
        self.assertIn("WITHIN_DRIFT_BAND", opt.reason_codes)

    def test_cost_hurdle_triggers_no_trade_when_compliant(self) -> None:
        # Slightly nudge aligned portfolio outside drift band (still compliant),
        # then set a very high utility gain hurdle so transaction costs outweigh gain.
        positions = list(self.aligned.positions)
        for idx, p in enumerate(positions):
            if p.ticker == "UKX_ETF":
                positions[idx] = replace(p, quantity=Decimal("620.0000"))
            elif p.ticker == "IGLT_ETF":
                positions[idx] = replace(p, quantity=Decimal("6370.0000"))
        tweaked = replace(self.aligned, positions=tuple(positions))
        strict_policy = replace(
            self.policy,
            optimizer=replace(
                self.policy.optimizer,
                no_trade_drift_band=Decimal("0.0050"),
                min_net_utility_gain_bps=500.0,
            ),
        )
        val = evaluate_portfolio_valuation(tweaked, self.market, strict_policy)
        opt = optimize_rebalance(val, self.market, strict_policy)
        self.assertEqual(opt.status, "NO_TRADE")
        self.assertIn("BELOW_COST_HURDLE", opt.reason_codes)
        self.assertEqual(len(opt.trades), 0)

    def test_infeasible_turnover_cap_blocks_proposal(self) -> None:
        # Portfolio has ~9.3% healthcare breach and ~6.3% US breach, so a 2% turnover cap is infeasible.
        impossible_policy = replace(
            self.policy,
            constraints=replace(self.policy.constraints, max_one_way_turnover=Decimal("0.0200")),
        )
        val = evaluate_portfolio_valuation(self.portfolio, self.market, impossible_policy)
        opt = optimize_rebalance(val, self.market, impossible_policy)
        self.assertEqual(opt.status, "BLOCKED")
        self.assertIn("INFEASIBLE_CONSTRAINTS", opt.reason_codes)
        self.assertEqual(len(opt.trades), 0)

    def test_equal_weight_and_buy_and_hold_baselines(self) -> None:
        val = evaluate_portfolio_valuation(self.portfolio, self.market, self.policy)
        eq_w = compute_equal_weight_allocation(val.holdings, self.policy)
        self.assertEqual(sum(eq_w.values(), Decimal("0")), Decimal("1.0000"))

        bh_summary = evaluate_strategy_summary(
            "Buy-and-Hold", val.weights, val, self.market, self.policy
        )
        self.assertEqual(bh_summary.one_way_turnover, Decimal("0.0000"))
        self.assertEqual(bh_summary.estimated_cost_gbp, Decimal("0.00"))
        self.assertFalse(bh_summary.constraints_passed)


if __name__ == "__main__":
    unittest.main()
