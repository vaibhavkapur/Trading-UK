"""Performance, drawdown, turnover, and benchmark comparison analytics.

Statistical calculations use IEEE-754 float with ``STAT_TOLERANCE = 1e-9`` to
prevent division-by-zero instabilities on flat or short series.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal
import math
from typing import Dict, List, Optional, Sequence, Tuple

from ftse_quant.models import DailyPortfolioState, Fill, STAT_TOLERANCE, quantize_money


TRADING_DAYS_PER_YEAR = 252.0


@dataclass(frozen=True)
class DrawdownEpisode:
    """Peak-to-trough drawdown interval and optional recovery date."""

    peak_date: date
    trough_date: date
    recovery_date: Optional[date]
    depth: float  # Negative fraction, e.g. -0.152
    duration_days: int  # Trading days from peak to recovery (or end of series)

    def to_dict(self) -> Dict[str, object]:
        return {
            "peak_date": self.peak_date.isoformat(),
            "trough_date": self.trough_date.isoformat(),
            "recovery_date": self.recovery_date.isoformat() if self.recovery_date else None,
            "depth": round(self.depth, 6),
            "duration_days": self.duration_days,
        }


@dataclass(frozen=True)
class PerformanceMetrics:
    """Comprehensive performance, risk, turnover, and cost summary."""

    start_date: Optional[date]
    end_date: Optional[date]
    trading_days: int
    total_return: float
    cagr: float
    annualized_volatility: float
    sharpe_ratio: float
    sortino_ratio: float
    calmar_ratio: float
    max_drawdown: float
    max_drawdown_duration_days: int
    annualized_turnover_two_way: float
    annualized_turnover_one_way: float
    total_fills: int
    total_explicit_costs_gbp: Decimal
    total_spread_costs_gbp: Decimal
    total_all_in_costs_gbp: Decimal
    cost_drag_bps_annualized: float
    total_dividends_gbp: Decimal
    win_day_ratio: float
    avg_gross_exposure: float
    avg_positions: float

    def to_dict(self) -> Dict[str, object]:
        return {
            "start_date": self.start_date.isoformat() if self.start_date else None,
            "end_date": self.end_date.isoformat() if self.end_date else None,
            "trading_days": self.trading_days,
            "total_return": round(self.total_return, 6),
            "cagr": round(self.cagr, 6),
            "annualized_volatility": round(self.annualized_volatility, 6),
            "sharpe_ratio": round(self.sharpe_ratio, 4),
            "sortino_ratio": round(self.sortino_ratio, 4),
            "calmar_ratio": round(self.calmar_ratio, 4),
            "max_drawdown": round(self.max_drawdown, 6),
            "max_drawdown_duration_days": self.max_drawdown_duration_days,
            "annualized_turnover_two_way": round(self.annualized_turnover_two_way, 4),
            "annualized_turnover_one_way": round(self.annualized_turnover_one_way, 4),
            "total_fills": self.total_fills,
            "total_explicit_costs_gbp": str(self.total_explicit_costs_gbp),
            "total_spread_costs_gbp": str(self.total_spread_costs_gbp),
            "total_all_in_costs_gbp": str(self.total_all_in_costs_gbp),
            "cost_drag_bps_annualized": round(self.cost_drag_bps_annualized, 2),
            "total_dividends_gbp": str(self.total_dividends_gbp),
            "win_day_ratio": round(self.win_day_ratio, 4),
            "avg_gross_exposure": round(self.avg_gross_exposure, 4),
            "avg_positions": round(self.avg_positions, 2),
        }


@dataclass(frozen=True)
class BenchmarkComparison:
    """Relative performance diagnostics versus an equal-weight point-in-time benchmark."""

    benchmark_name: str
    excess_total_return: float
    excess_cagr: float
    tracking_error: float
    information_ratio: float
    beta: float
    alpha_annualized: float

    def to_dict(self) -> Dict[str, object]:
        return {
            "benchmark_name": self.benchmark_name,
            "excess_total_return": round(self.excess_total_return, 6),
            "excess_cagr": round(self.excess_cagr, 6),
            "tracking_error": round(self.tracking_error, 6),
            "information_ratio": round(self.information_ratio, 4),
            "beta": round(self.beta, 4),
            "alpha_annualized": round(self.alpha_annualized, 6),
        }


def compute_drawdown_episodes(
    daily_states: Sequence[DailyPortfolioState],
    top_k: int = 5,
) -> List[DrawdownEpisode]:
    """Identify the deepest peak-to-trough drawdown episodes."""
    if not daily_states:
        return []

    episodes: List[DrawdownEpisode] = []
    peak_nav = daily_states[0].nav
    peak_idx = 0
    in_drawdown = False
    trough_depth = 0.0
    trough_idx = 0

    for i, state in enumerate(daily_states):
        if state.nav >= peak_nav:
            if in_drawdown and trough_depth < -STAT_TOLERANCE:
                episodes.append(
                    DrawdownEpisode(
                        peak_date=daily_states[peak_idx].trading_date,
                        trough_date=daily_states[trough_idx].trading_date,
                        recovery_date=state.trading_date,
                        depth=trough_depth,
                        duration_days=i - peak_idx,
                    )
                )
            peak_nav = state.nav
            peak_idx = i
            in_drawdown = False
            trough_depth = 0.0
            trough_idx = i
        else:
            depth = float((state.nav - peak_nav) / peak_nav) if peak_nav > Decimal("0") else 0.0
            in_drawdown = True
            if depth < trough_depth:
                trough_depth = depth
                trough_idx = i

    if in_drawdown and trough_depth < -STAT_TOLERANCE:
        episodes.append(
            DrawdownEpisode(
                peak_date=daily_states[peak_idx].trading_date,
                trough_date=daily_states[trough_idx].trading_date,
                recovery_date=None,
                depth=trough_depth,
                duration_days=len(daily_states) - 1 - peak_idx,
            )
        )

    episodes.sort(key=lambda ep: ep.depth)
    return episodes[:top_k]


def compute_performance_metrics(
    daily_states: Sequence[DailyPortfolioState],
    fills: Sequence[Fill],
    initial_capital: Decimal,
    risk_free_rate_annual: float = 0.0,
) -> PerformanceMetrics:
    """Compute full performance, risk, drawdown, turnover, and cost metrics."""
    n = len(daily_states)
    if n == 0:
        return PerformanceMetrics(
            start_date=None,
            end_date=None,
            trading_days=0,
            total_return=0.0,
            cagr=0.0,
            annualized_volatility=0.0,
            sharpe_ratio=0.0,
            sortino_ratio=0.0,
            calmar_ratio=0.0,
            max_drawdown=0.0,
            max_drawdown_duration_days=0,
            annualized_turnover_two_way=0.0,
            annualized_turnover_one_way=0.0,
            total_fills=len(fills),
            total_explicit_costs_gbp=Decimal("0.00"),
            total_spread_costs_gbp=Decimal("0.00"),
            total_all_in_costs_gbp=Decimal("0.00"),
            cost_drag_bps_annualized=0.0,
            total_dividends_gbp=Decimal("0.00"),
            win_day_ratio=0.0,
            avg_gross_exposure=0.0,
            avg_positions=0.0,
        )

    returns = [s.daily_return for s in daily_states]
    total_return = (
        float((daily_states[-1].nav / initial_capital) - Decimal("1"))
        if initial_capital > Decimal("0")
        else 0.0
    )

    years = n / TRADING_DAYS_PER_YEAR
    if years > STAT_TOLERANCE and (1.0 + total_return) > STAT_TOLERANCE:
        cagr = (1.0 + total_return) ** (1.0 / years) - 1.0
    else:
        cagr = 0.0

    mean_daily = sum(returns) / float(n)
    if n > 1:
        var_daily = sum((r - mean_daily) ** 2 for r in returns) / float(n - 1)
    else:
        var_daily = 0.0
    ann_vol = math.sqrt(max(0.0, var_daily)) * math.sqrt(TRADING_DAYS_PER_YEAR)

    rf_daily = risk_free_rate_annual / TRADING_DAYS_PER_YEAR
    excess_mean = mean_daily - rf_daily
    sharpe = (
        (excess_mean * TRADING_DAYS_PER_YEAR) / ann_vol
        if ann_vol > STAT_TOLERANCE
        else 0.0
    )

    downside_sq = [min(0.0, r - rf_daily) ** 2 for r in returns]
    downside_dev = math.sqrt(sum(downside_sq) / float(n)) * math.sqrt(TRADING_DAYS_PER_YEAR)
    sortino = (
        (excess_mean * TRADING_DAYS_PER_YEAR) / downside_dev
        if downside_dev > STAT_TOLERANCE
        else 0.0
    )

    max_dd = min(s.drawdown for s in daily_states)
    episodes = compute_drawdown_episodes(daily_states, top_k=50)
    max_dd_dur = max((ep.duration_days for ep in episodes), default=0)
    calmar = cagr / abs(max_dd) if abs(max_dd) > STAT_TOLERANCE else 0.0

    total_turnover = sum(s.turnover for s in daily_states)
    ann_two_way = (total_turnover / years) if years > STAT_TOLERANCE else 0.0
    ann_one_way = ann_two_way / 2.0

    explicit_costs = quantize_money(sum((s.explicit_costs_today for s in daily_states), Decimal("0.00")))
    spread_costs = quantize_money(sum((s.spread_costs_today for s in daily_states), Decimal("0.00")))
    all_in_costs = quantize_money(explicit_costs + spread_costs)
    total_divs = quantize_money(sum((s.dividends_today for s in daily_states), Decimal("0.00")))

    avg_nav = sum(float(s.nav) for s in daily_states) / float(n)
    cost_drag_bps = (
        (float(all_in_costs) / avg_nav) / years * 10000.0
        if avg_nav > STAT_TOLERANCE and years > STAT_TOLERANCE
        else 0.0
    )

    active_days = [r for r in returns if abs(r) > STAT_TOLERANCE]
    win_ratio = (
        sum(1 for r in active_days if r > 0.0) / float(len(active_days))
        if active_days
        else 0.0
    )
    avg_exposure = sum(s.gross_exposure for s in daily_states) / float(n)
    avg_pos = sum(s.num_positions for s in daily_states) / float(n)

    return PerformanceMetrics(
        start_date=daily_states[0].trading_date,
        end_date=daily_states[-1].trading_date,
        trading_days=n,
        total_return=total_return,
        cagr=cagr,
        annualized_volatility=ann_vol,
        sharpe_ratio=sharpe,
        sortino_ratio=sortino,
        calmar_ratio=calmar,
        max_drawdown=max_dd,
        max_drawdown_duration_days=max_dd_dur,
        annualized_turnover_two_way=ann_two_way,
        annualized_turnover_one_way=ann_one_way,
        total_fills=len(fills),
        total_explicit_costs_gbp=explicit_costs,
        total_spread_costs_gbp=spread_costs,
        total_all_in_costs_gbp=all_in_costs,
        cost_drag_bps_annualized=cost_drag_bps,
        total_dividends_gbp=total_divs,
        win_day_ratio=win_ratio,
        avg_gross_exposure=avg_exposure,
        avg_positions=avg_pos,
    )


def compare_to_benchmark(
    strategy_states: Sequence[DailyPortfolioState],
    benchmark_states: Sequence[DailyPortfolioState],
    strategy_metrics: PerformanceMetrics,
    benchmark_metrics: PerformanceMetrics,
    benchmark_name: str = "equal_weight_pit",
) -> BenchmarkComparison:
    """Align daily returns by date and compute tracking error, IR, beta, and alpha."""
    bench_map = {s.trading_date: s.daily_return for s in benchmark_states}
    paired: List[Tuple[float, float]] = [
        (s.daily_return, bench_map[s.trading_date])
        for s in strategy_states
        if s.trading_date in bench_map
    ]

    if len(paired) < 2:
        return BenchmarkComparison(
            benchmark_name=benchmark_name,
            excess_total_return=strategy_metrics.total_return - benchmark_metrics.total_return,
            excess_cagr=strategy_metrics.cagr - benchmark_metrics.cagr,
            tracking_error=0.0,
            information_ratio=0.0,
            beta=0.0,
            alpha_annualized=0.0,
        )

    n = len(paired)
    active_returns = [sr - br for sr, br in paired]
    mean_active = sum(active_returns) / float(n)
    var_active = sum((a - mean_active) ** 2 for a in active_returns) / float(n - 1)
    te = math.sqrt(max(0.0, var_active)) * math.sqrt(TRADING_DAYS_PER_YEAR)
    ir = (mean_active * TRADING_DAYS_PER_YEAR) / te if te > STAT_TOLERANCE else 0.0

    mean_s = sum(sr for sr, _ in paired) / float(n)
    mean_b = sum(br for _, br in paired) / float(n)
    cov = sum((sr - mean_s) * (br - mean_b) for sr, br in paired) / float(n - 1)
    var_b = sum((br - mean_b) ** 2 for _, br in paired) / float(n - 1)
    beta = cov / var_b if var_b > STAT_TOLERANCE else 0.0
    alpha_ann = (mean_s - beta * mean_b) * TRADING_DAYS_PER_YEAR

    return BenchmarkComparison(
        benchmark_name=benchmark_name,
        excess_total_return=strategy_metrics.total_return - benchmark_metrics.total_return,
        excess_cagr=strategy_metrics.cagr - benchmark_metrics.cagr,
        tracking_error=te,
        information_ratio=ir,
        beta=beta,
        alpha_annualized=alpha_ann,
    )
