"""Spot × volatility × time-decay scenario analysis grid and dashboard rendering."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Dict, List, Sequence

from options_engine.config import EngineConfig
from options_engine.models import PortfolioPosition
from options_engine.portfolio.aggregator import aggregate_portfolio


@dataclass(frozen=True)
class ScenarioCell:
    spot_shock_pct: float
    vol_shock_abs: float
    horizon_days: int
    pnl_by_currency: Dict[str, Decimal]
    delta_notional_by_currency: Dict[str, Decimal]
    vega_per_1pct_by_currency: Dict[str, Decimal]

    def to_dict(self) -> Dict[str, object]:
        return {
            "spot_shock_pct": self.spot_shock_pct,
            "vol_shock_abs": self.vol_shock_abs,
            "horizon_days": self.horizon_days,
            "pnl_by_currency": {k: str(v) for k, v in self.pnl_by_currency.items()},
            "delta_notional_by_currency": {k: str(v) for k, v in self.delta_notional_by_currency.items()},
            "vega_per_1pct_by_currency": {k: str(v) for k, v in self.vega_per_1pct_by_currency.items()},
        }


@dataclass(frozen=True)
class ScenarioDashboard:
    correlation_id: str
    horizon_days: int
    spot_shocks_pct: List[float]
    vol_shocks_abs: List[float]
    currencies: List[str]
    base_value_by_currency: Dict[str, Decimal]
    cells: List[ScenarioCell]

    def to_dict(self) -> Dict[str, object]:
        return {
            "correlation_id": self.correlation_id,
            "horizon_days": self.horizon_days,
            "spot_shocks_pct": self.spot_shocks_pct,
            "vol_shocks_abs": self.vol_shocks_abs,
            "currencies": self.currencies,
            "base_value_by_currency": {k: str(v) for k, v in self.base_value_by_currency.items()},
            "cells": [c.to_dict() for c in self.cells],
        }


def run_scenario_grid(
    positions: Sequence[PortfolioPosition],
    valuation_time: datetime,
    config: EngineConfig,
    correlation_id: str,
    spot_shocks_pct: Sequence[float] = (-0.10, -0.05, 0.0, 0.05, 0.10),
    vol_shocks_abs: Sequence[float] = (-0.03, 0.0, 0.03),
    horizon_days: int = 0,
) -> ScenarioDashboard:
    """Evaluate portfolio P&L and Greeks across a 2D spot × volatility shock grid."""
    base_report = aggregate_portfolio(positions, valuation_time, config, correlation_id)
    base_values = {
        ccy: totals.total_market_value for ccy, totals in base_report.totals_by_currency.items()
    }
    currencies = sorted(base_values.keys())

    # Disable stale-data failure only for forward-shifted scenario horizon timestamps
    scenario_cfg = config
    if horizon_days > 0:
        scenario_cfg = replace(
            config,
            data_controls=replace(config.data_controls, enforce_stale_data_check=False),
        )
    scenario_val_time = valuation_time + timedelta(days=horizon_days)

    cells: List[ScenarioCell] = []
    for d_vol in vol_shocks_abs:
        for d_spot in spot_shocks_pct:
            shocked_positions: List[PortfolioPosition] = []
            for pos in positions:
                new_spot = max(pos.market.spot_or_forward * (1.0 + d_spot), 1e-6)
                new_vol = max(pos.market.volatility + d_vol, 0.0)
                shocked_market = replace(pos.market, spot_or_forward=new_spot, volatility=new_vol)
                shocked_positions.append(replace(pos, market=shocked_market))

            rep = aggregate_portfolio(shocked_positions, scenario_val_time, scenario_cfg, correlation_id)
            pnl = {
                ccy: rep.totals_by_currency[ccy].total_market_value - base_values[ccy]
                for ccy in currencies
            }
            delta_notional = {
                ccy: rep.totals_by_currency[ccy].net_delta_notional for ccy in currencies
            }
            vega_1pct = {
                ccy: rep.totals_by_currency[ccy].net_vega_per_1pct_cash for ccy in currencies
            }
            cells.append(
                ScenarioCell(
                    spot_shock_pct=d_spot,
                    vol_shock_abs=d_vol,
                    horizon_days=horizon_days,
                    pnl_by_currency=pnl,
                    delta_notional_by_currency=delta_notional,
                    vega_per_1pct_by_currency=vega_1pct,
                )
            )

    return ScenarioDashboard(
        correlation_id=correlation_id,
        horizon_days=horizon_days,
        spot_shocks_pct=list(spot_shocks_pct),
        vol_shocks_abs=list(vol_shocks_abs),
        currencies=currencies,
        base_value_by_currency=base_values,
        cells=cells,
    )


def render_scenario_ascii(dashboard: ScenarioDashboard, currency: str) -> str:
    """Render a compact terminal P&L scenario grid for a single currency."""
    lookup = {(c.vol_shock_abs, c.spot_shock_pct): c for c in dashboard.cells}
    col_headers = [f"{s * 100:+6.1f}%" for s in dashboard.spot_shocks_pct]
    header = f"Vol \\ Spot | " + " | ".join(f"{h:>13s}" for h in col_headers)
    sep = "-" * len(header)
    lines = [
        f"Scenario P&L Grid ({currency}, horizon=+{dashboard.horizon_days}d, base={dashboard.base_value_by_currency[currency]:,.2f} {currency})",
        sep,
        header,
        sep,
    ]
    for dv in dashboard.vol_shocks_abs:
        row_vals = []
        for ds in dashboard.spot_shocks_pct:
            cell = lookup[(dv, ds)]
            val = cell.pnl_by_currency[currency]
            row_vals.append(f"{val:+13,.2f}")
        lines.append(f"{dv * 100:+8.1f}pp | " + " | ".join(row_vals))
    lines.append(sep)
    return "\n".join(lines)
