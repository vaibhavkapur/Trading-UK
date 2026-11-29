"""Phase 4 tests: portfolio Greek aggregation, currency separation, risk limits, and scenario dashboard."""

from __future__ import annotations

import unittest
from dataclasses import replace
from decimal import Decimal

from options_engine.config import PortfolioLimitsConfig, load_config
from options_engine.portfolio.scenarios import render_scenario_ascii
from options_engine.service import PricingService


class TestPortfolioAndScenarios(unittest.TestCase):
    def setUp(self) -> None:
        self.service = PricingService()
        self.val_time, self.positions = self.service.load_portfolio_fixture()

    def test_portfolio_aggregates_separately_by_currency(self) -> None:
        report = self.service.evaluate_portfolio(self.positions, self.val_time)
        self.assertEqual(len(report.positions), 6)
        self.assertEqual(set(report.totals_by_currency.keys()), {"GBP", "EUR"})
        self.assertEqual(report.totals_by_currency["GBP"].position_count, 4)
        self.assertEqual(report.totals_by_currency["EUR"].position_count, 2)
        self.assertEqual(report.limit_breaches, [])

        # Sum of individual GBP market values equals GBP total exactly (Decimal arithmetic)
        gbp_sum = sum(p.market_value for p in report.positions if p.currency.value == "GBP")
        self.assertEqual(gbp_sum, report.totals_by_currency["GBP"].total_market_value)

    def test_portfolio_detects_risk_limit_breaches(self) -> None:
        tight_cfg = replace(
            load_config(),
            portfolio_limits=PortfolioLimitsConfig(
                max_abs_net_delta_notional=Decimal("1000.00"),
                max_abs_net_vega_per_1pct=Decimal("50.00"),
                max_gross_notional=Decimal("5000.00"),
            ),
        )
        tight_service = PricingService(tight_cfg)
        report = tight_service.evaluate_portfolio(self.positions, self.val_time)
        self.assertGreater(len(report.limit_breaches), 0)
        self.assertEqual(tight_service.audit_log[-1].status, "LIMIT_BREACH")

    def test_scenario_grid_base_cell_zero_pnl_and_ascii_render(self) -> None:
        dash = self.service.run_scenarios(
            self.positions,
            self.val_time,
            spot_shocks_pct=(-0.05, 0.0, 0.05),
            vol_shocks_abs=(-0.02, 0.0, 0.02),
            horizon_days=0,
        )
        self.assertEqual(len(dash.cells), 9)
        base_cell = [c for c in dash.cells if c.spot_shock_pct == 0.0 and c.vol_shock_abs == 0.0][0]
        for ccy in dash.currencies:
            self.assertEqual(base_cell.pnl_by_currency[ccy], Decimal("0.00"))
            ascii_table = render_scenario_ascii(dash, ccy)
            self.assertIn(ccy, ascii_table)
            self.assertIn("+0.0%", ascii_table)

    def test_scenario_grid_with_forward_time_horizon(self) -> None:
        dash = self.service.run_scenarios(
            self.positions,
            self.val_time,
            spot_shocks_pct=(0.0,),
            vol_shocks_abs=(0.0,),
            horizon_days=7,
        )
        # Over 7 days with zero spot/vol move, time decay shifts market value away from 0
        cell = dash.cells[0]
        self.assertNotEqual(cell.pnl_by_currency["GBP"], Decimal("0.00"))


if __name__ == "__main__":
    unittest.main()
