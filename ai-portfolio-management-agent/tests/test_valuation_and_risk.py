"""Unit tests for Phase 1: exact Decimal NAV, FX conversion, staleness, and risk engine."""

from __future__ import annotations

import copy
import sys
import unittest
from decimal import Decimal
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from portfolio_agent.io_loader import (
    load_json,
    load_market_data_file,
    load_policy_file,
    load_portfolio_file,
    parse_market_data,
    parse_portfolio,
)
from portfolio_agent.risk import compute_risk_metrics, evaluate_constraints
from portfolio_agent.valuation import evaluate_portfolio_valuation


class TestValuationAndRisk(unittest.TestCase):
    def setUp(self) -> None:
        self.policy = load_policy_file(PROJECT_ROOT / "configs" / "default_policy.json")
        self.portfolio = load_portfolio_file(PROJECT_ROOT / "fixtures" / "portfolio_base.json")
        self.market = load_market_data_file(PROJECT_ROOT / "fixtures" / "market_data_base.json")

    def test_base_nav_and_exact_weights_sum_to_one(self) -> None:
        val = evaluate_portfolio_valuation(self.portfolio, self.market, self.policy)
        self.assertTrue(val.is_valid_for_nav)
        self.assertEqual(len(val.issues), 0)
        self.assertIsNotNone(val.nav_gbp)
        assert val.nav_gbp is not None
        # Manual check: 34650 + 58000 + 78048.62 + 13677.45 + 9633 + 33480 + 17748.85 + 3750 = 248987.92
        self.assertEqual(val.nav_gbp, Decimal("248987.92"))
        weight_sum = sum(val.weights.values(), Decimal("0"))
        self.assertEqual(weight_sum, Decimal("1.0000"))

    def test_risk_and_initial_constraint_breaches_detected(self) -> None:
        val = evaluate_portfolio_valuation(self.portfolio, self.market, self.policy)
        assert val.nav_gbp is not None
        risk = compute_risk_metrics(val.weights, val.holdings, self.market, self.policy, val.nav_gbp)
        self.assertGreater(risk.volatility, 0.05)
        self.assertGreater(risk.tracking_error, 0.02)
        self.assertGreater(risk.effective_n, 1.0)
        self.assertIsNotNone(risk.parametric_var_95_gbp)

        report = evaluate_constraints(val.weights, val.holdings, self.policy, val.weights)
        self.assertFalse(report.all_passed)
        viol_names = {v.name for v in report.violations}
        self.assertIn("sector_cap:healthcare", viol_names)
        self.assertIn("max_weight:SPX_ETF", viol_names)
        self.assertIn("min_total_cash", viol_names)
        self.assertIn("asset_class_cap:equity", viol_names)

    def test_missing_fx_blocks_nav_valuation(self) -> None:
        mkt_missing_fx = load_market_data_file(PROJECT_ROOT / "fixtures" / "market_data_missing_fx.json")
        val = evaluate_portfolio_valuation(self.portfolio, mkt_missing_fx, self.policy)
        self.assertFalse(val.is_valid_for_nav)
        self.assertIsNone(val.nav_gbp)
        codes = {iss.code for iss in val.issues if iss.blocking}
        self.assertIn("MISSING_FX_RATE", codes)

    def test_stale_price_blocks_nav_valuation(self) -> None:
        mkt_stale = load_market_data_file(PROJECT_ROOT / "fixtures" / "market_data_stale_price.json")
        val = evaluate_portfolio_valuation(self.portfolio, mkt_stale, self.policy)
        self.assertFalse(val.is_valid_for_nav)
        self.assertIsNone(val.nav_gbp)
        codes = {iss.code for iss in val.issues if iss.blocking}
        self.assertIn("STALE_PRICE", codes)

    def test_missing_price_blocks_valuation(self) -> None:
        raw_mkt = load_json(PROJECT_ROOT / "fixtures" / "market_data_base.json")
        del raw_mkt["prices"]["UKX_ETF"]
        mkt = parse_market_data(raw_mkt)
        val = evaluate_portfolio_valuation(self.portfolio, mkt, self.policy)
        self.assertFalse(val.is_valid_for_nav)
        self.assertIsNone(val.nav_gbp)
        self.assertIn("MISSING_PRICE", {i.code for i in val.issues})

    def test_stale_fx_rate_blocks_valuation(self) -> None:
        raw_mkt = load_json(PROJECT_ROOT / "fixtures" / "market_data_base.json")
        raw_mkt["fx_rates_to_gbp"]["EUR"]["timestamp_utc"] = "2026-11-20T16:00:00Z"
        mkt = parse_market_data(raw_mkt)
        val = evaluate_portfolio_valuation(self.portfolio, mkt, self.policy)
        self.assertFalse(val.is_valid_for_nav)
        self.assertIn("STALE_FX_RATE", {i.code for i in val.issues})

    def test_price_currency_mismatch_blocks_valuation(self) -> None:
        raw_mkt = load_json(PROJECT_ROOT / "fixtures" / "market_data_base.json")
        raw_mkt["prices"]["SPX_ETF"]["currency"] = "EUR"
        mkt = parse_market_data(raw_mkt)
        val = evaluate_portfolio_valuation(self.portfolio, mkt, self.policy)
        self.assertFalse(val.is_valid_for_nav)
        self.assertIn("PRICE_CURRENCY_MISMATCH", {i.code for i in val.issues})

    def test_negative_quantity_blocked_under_long_only(self) -> None:
        raw_port = load_json(PROJECT_ROOT / "fixtures" / "portfolio_base.json")
        raw_port["positions"][0]["quantity"] = "-10.0000"
        port = parse_portfolio(raw_port)
        val = evaluate_portfolio_valuation(port, self.market, self.policy)
        self.assertFalse(val.is_valid_for_nav)
        self.assertIn("NEGATIVE_POSITION_QUANTITY", {i.code for i in val.issues})

    def test_invalid_benchmark_sum_blocks_valuation(self) -> None:
        raw_mkt = load_json(PROJECT_ROOT / "fixtures" / "market_data_base.json")
        raw_mkt["benchmark"]["weights"]["UKX_ETF"] = "0.5000"
        mkt = parse_market_data(raw_mkt)
        val = evaluate_portfolio_valuation(self.portfolio, mkt, self.policy)
        self.assertFalse(val.is_valid_for_nav)
        self.assertIn("BENCHMARK_WEIGHTS_INVALID", {i.code for i in val.issues})

    def test_naive_timestamp_rejected_on_parse(self) -> None:
        raw_port = copy.deepcopy(load_json(PROJECT_ROOT / "fixtures" / "portfolio_base.json"))
        raw_port["as_of_utc"] = "2026-11-28T16:30:00"
        with self.assertRaises(ValueError):
            parse_portfolio(raw_port)


if __name__ == "__main__":
    unittest.main()
