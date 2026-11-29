"""Baseline portfolio strategies for side-by-side rebalance evaluation."""

from __future__ import annotations

from decimal import Decimal
from typing import Dict, Mapping, Sequence

from portfolio_agent.io_loader import quantize_decimal
from portfolio_agent.models import (
    MarketDataSnapshot,
    NormalizedHolding,
    PolicyConfig,
    StrategyBaselineSummary,
    ValuationResult,
)
from portfolio_agent.optimizer import build_trade_orders
from portfolio_agent.risk import (
    compute_one_way_turnover,
    compute_risk_metrics,
    evaluate_constraints,
)


def compute_equal_weight_allocation(
    holdings: Sequence[NormalizedHolding],
    policy: PolicyConfig,
) -> Dict[str, Decimal]:
    """Build deterministic equal-weight allocation summing exactly to 1.0000."""
    wdp = policy.rounding.weight_dp
    rmode = policy.rounding.mode
    n = len(holdings)
    if n == 0:
        return {}
    base = quantize_decimal(Decimal("1") / Decimal(str(n)), wdp, rmode)
    weights = {h.ticker: base for h in holdings}
    target_one = quantize_decimal(Decimal("1"), wdp, rmode)
    residual = target_one - sum(weights.values(), Decimal("0"))
    if residual != Decimal("0"):
        step = Decimal("10") ** (-wdp)
        direction = step if residual > 0 else -step
        steps = int(abs(residual) / step)
        ordered = sorted(weights.keys())
        for idx in range(steps):
            t = ordered[idx % len(ordered)]
            weights[t] = quantize_decimal(weights[t] + direction, wdp, rmode)
    return weights


def evaluate_strategy_summary(
    strategy_name: str,
    target_weights: Mapping[str, Decimal],
    valuation: ValuationResult,
    market_data: MarketDataSnapshot,
    policy: PolicyConfig,
) -> StrategyBaselineSummary:
    """Evaluate risk, turnover, estimated costs, and constraint compliance for a strategy."""
    assert valuation.nav_gbp is not None
    holdings = valuation.holdings
    current_weights = valuation.weights
    risk = compute_risk_metrics(target_weights, holdings, market_data, policy, valuation.nav_gbp)
    constraints = evaluate_constraints(target_weights, holdings, policy, current_weights)
    turnover = compute_one_way_turnover(
        current_weights, target_weights, policy.rounding.weight_dp, policy.rounding.mode
    )
    _, cost_gbp, cost_bps = build_trade_orders(
        current_weights, target_weights, holdings, valuation.nav_gbp, policy
    )
    return StrategyBaselineSummary(
        strategy_name=strategy_name,
        weights=dict(target_weights),
        expected_return=risk.expected_return,
        volatility=risk.volatility,
        tracking_error=risk.tracking_error,
        sharpe_proxy=risk.sharpe_proxy,
        one_way_turnover=turnover,
        estimated_cost_gbp=cost_gbp,
        estimated_cost_bps=cost_bps,
        max_single_weight=risk.max_single_weight,
        cash_weight=risk.cash_weight,
        non_gbp_exposure=risk.non_gbp_exposure,
        constraints_passed=constraints.all_passed,
        violation_count=len(constraints.violations),
    )
