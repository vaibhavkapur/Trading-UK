from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import math
from typing import Dict, List

from gbp_fx.execution.simulator import SimulationResult
from gbp_fx.models import quantize_money


@dataclass(frozen=True)
class PerformanceMetrics:
    """Quantitative performance & cost attribution metrics for an FX run."""

    strategy: str
    regime_name: str
    total_return: float
    cagr: float
    annualized_vol: float
    sharpe_ratio: float
    sortino_ratio: float
    max_drawdown: float
    calmar_ratio: float
    trade_count: int
    win_rate: float
    total_spread_cost_gbp: Decimal
    total_slippage_cost_gbp: Decimal
    total_rollover_pnl_gbp: Decimal
    total_realized_pnl_gbp: Decimal
    final_equity_gbp: Decimal
    cash_discrepancy_gbp: Decimal
    circuit_breaker_tripped: bool

    def to_dict(self) -> Dict[str, object]:
        return {
            "strategy": self.strategy,
            "regime_name": self.regime_name,
            "total_return": round(self.total_return, 6),
            "cagr": round(self.cagr, 6),
            "annualized_vol": round(self.annualized_vol, 6),
            "sharpe_ratio": round(self.sharpe_ratio, 4),
            "sortino_ratio": round(self.sortino_ratio, 4),
            "max_drawdown": round(self.max_drawdown, 6),
            "calmar_ratio": round(self.calmar_ratio, 4),
            "trade_count": self.trade_count,
            "win_rate": round(self.win_rate, 4),
            "total_spread_cost_gbp": str(self.total_spread_cost_gbp),
            "total_slippage_cost_gbp": str(self.total_slippage_cost_gbp),
            "total_rollover_pnl_gbp": str(self.total_rollover_pnl_gbp),
            "total_realized_pnl_gbp": str(self.total_realized_pnl_gbp),
            "final_equity_gbp": str(self.final_equity_gbp),
            "cash_discrepancy_gbp": str(self.cash_discrepancy_gbp),
            "circuit_breaker_tripped": self.circuit_breaker_tripped,
        }


def compute_performance_metrics(
    result: SimulationResult,
    bars_per_year: int = 1560,
) -> PerformanceMetrics:
    """Compute documented statistical & exact-Decimal cost attribution metrics."""
    snaps = result.snapshots
    if not snaps:
        raise ValueError("SimulationResult contains no snapshots")

    equities = [float(s.equity_gbp) for s in snaps]
    init_eq = float(result.initial_cash_gbp)
    final_eq = equities[-1]
    total_return = (final_eq / init_eq) - 1.0 if init_eq > 0 else 0.0

    # Elapsed years based on UTC timestamps
    elapsed_days = max(1.0, (result.end_utc - result.start_utc).total_seconds() / 86400.0)
    years = elapsed_days / 365.25
    if final_eq > 0 and init_eq > 0 and years > 0:
        cagr = (final_eq / init_eq) ** (1.0 / years) - 1.0
    else:
        cagr = -1.0

    # Bar-to-bar simple returns
    bar_rets: List[float] = []
    for i in range(1, len(equities)):
        if equities[i - 1] > 0:
            bar_rets.append((equities[i] / equities[i - 1]) - 1.0)

    if len(bar_rets) >= 2:
        mean_r = sum(bar_rets) / len(bar_rets)
        var_r = sum((r - mean_r) ** 2 for r in bar_rets) / (len(bar_rets) - 1)
        std_r = math.sqrt(max(var_r, 0.0))
        ann_vol = std_r * math.sqrt(float(bars_per_year))
        sharpe = (mean_r / std_r) * math.sqrt(float(bars_per_year)) if std_r > 1e-12 else 0.0

        downside = [min(0.0, r) for r in bar_rets]
        down_var = sum(d * d for d in downside) / len(downside)
        down_std = math.sqrt(max(down_var, 0.0))
        sortino = (mean_r / down_std) * math.sqrt(float(bars_per_year)) if down_std > 1e-12 else 0.0
    else:
        ann_vol = 0.0
        sharpe = 0.0
        sortino = 0.0

    # Peak-to-trough max drawdown (negative convention)
    peak = init_eq
    max_dd = 0.0
    for eq in equities:
        if eq > peak:
            peak = eq
        dd = (eq - peak) / peak if peak > 0 else 0.0
        if dd < max_dd:
            max_dd = dd

    calmar = (cagr / abs(max_dd)) if abs(max_dd) > 1e-9 else 0.0

    closing_fills = [f for f in result.fills if f.realized_pnl_gbp != Decimal("0.00")]
    wins = sum(1 for f in closing_fills if f.realized_pnl_gbp > Decimal("0.00"))
    win_rate = (wins / len(closing_fills)) if closing_fills else 0.0

    total_spread = quantize_money(sum((f.spread_cost_gbp for f in result.fills), Decimal("0.00")))
    total_slip = quantize_money(sum((f.slippage_cost_gbp for f in result.fills), Decimal("0.00")))
    total_rollover = quantize_money(
        sum((r.rollover_pnl_gbp for r in result.rollover_events), Decimal("0.00"))
    )
    total_realized = quantize_money(
        sum((f.realized_pnl_gbp for f in result.fills), Decimal("0.00"))
    )
    cb_tripped = any(s.circuit_breaker_active for s in snaps)

    return PerformanceMetrics(
        strategy=result.strategy,
        regime_name=result.regime_name,
        total_return=total_return,
        cagr=cagr,
        annualized_vol=ann_vol,
        sharpe_ratio=sharpe,
        sortino_ratio=sortino,
        max_drawdown=max_dd,
        calmar_ratio=calmar,
        trade_count=len(result.fills),
        win_rate=win_rate,
        total_spread_cost_gbp=total_spread,
        total_slippage_cost_gbp=total_slip,
        total_rollover_pnl_gbp=total_rollover,
        total_realized_pnl_gbp=total_realized,
        final_equity_gbp=result.final_equity_gbp,
        cash_discrepancy_gbp=result.cash_discrepancy_gbp,
        circuit_breaker_tripped=cb_tripped,
    )
