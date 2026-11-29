"""Deterministic stress-scenario testing and baseline strategy comparison engine."""

from __future__ import annotations

from decimal import Decimal
from typing import Dict, List, Mapping, Sequence, Tuple

from portfolio_agent.baselines import (
    compute_equal_weight_allocation,
    evaluate_strategy_summary,
)
from portfolio_agent.io_loader import quantize_decimal
from portfolio_agent.models import (
    MarketDataSnapshot,
    NormalizedHolding,
    PolicyConfig,
    RebalanceProposal,
    ScenarioSpec,
    ScenarioSuiteReport,
    StrategyBaselineSummary,
    StrategyScenarioResult,
)


def _evaluate_single_scenario(
    strategy_name: str,
    weights: Mapping[str, Decimal],
    holdings: Sequence[NormalizedHolding],
    nav_gbp: Decimal,
    scenario: ScenarioSpec,
    policy: PolicyConfig,
) -> StrategyScenarioResult:
    """Apply deterministic local asset + FX shocks to compute exact GBP P&L."""
    mdp = policy.rounding.money_dp
    rmode = policy.rounding.mode

    total_pnl = Decimal("0.00")
    worst_ticker = "NONE"
    worst_pnl = Decimal("0.00")

    for h in holdings:
        w = weights.get(h.ticker, Decimal("0"))
        alloc_gbp = nav_gbp * w
        asset_shock = scenario.asset_return_shocks.get(h.ticker, 0.0)
        fx_shock = (
            0.0
            if h.currency == policy.base_currency
            else scenario.fx_shocks_to_gbp.get(h.currency, 0.0)
        )
        # Compounded GBP return = (1 + r_local) * (1 + r_fx) - 1
        gbp_ret = (1.0 + asset_shock) * (1.0 + fx_shock) - 1.0
        holding_pnl = quantize_decimal(
            alloc_gbp * Decimal(f"{gbp_ret:.8f}"), mdp, rmode
        )
        total_pnl = quantize_decimal(total_pnl + holding_pnl, mdp, rmode)
        if worst_ticker == "NONE" or holding_pnl < worst_pnl:
            worst_ticker = h.ticker
            worst_pnl = holding_pnl

    post_nav = quantize_decimal(nav_gbp + total_pnl, mdp, rmode)
    ret_pct = float(total_pnl / nav_gbp) if nav_gbp > 0 else 0.0

    return StrategyScenarioResult(
        strategy_name=strategy_name,
        scenario_id=scenario.scenario_id,
        scenario_name=scenario.name,
        return_pct=round(ret_pct, 6),
        pnl_gbp=total_pnl,
        post_shock_nav_gbp=post_nav,
        worst_contributor_ticker=worst_ticker,
        worst_contributor_gbp=worst_pnl,
    )


def run_scenario_suite(
    proposal: RebalanceProposal,
    market_data: MarketDataSnapshot,
    policy: PolicyConfig,
    scenarios: Sequence[ScenarioSpec],
) -> ScenarioSuiteReport:
    """Compare Constrained Rebalance against Buy-and-Hold, Equal-Weight, and Benchmark."""
    valuation = proposal.valuation
    if not valuation.is_valid_for_nav or valuation.nav_gbp is None:
        raise ValueError(
            "Cannot run NAV-dependent stress scenarios on a BLOCKED or invalid valuation."
        )

    nav_gbp = valuation.nav_gbp
    holdings = valuation.holdings

    rebalance_weights = (
        proposal.optimization.target_weights
        if proposal.optimization.target_weights
        else valuation.weights
    )
    buy_and_hold_weights = valuation.weights
    equal_weights = compute_equal_weight_allocation(holdings, policy)
    benchmark_weights = {
        h.ticker: market_data.benchmark.weights.get(h.ticker, Decimal("0"))
        for h in holdings
    }

    strategy_map: List[Tuple[str, Mapping[str, Decimal]]] = [
        ("Constrained Rebalance", rebalance_weights),
        ("Buy-and-Hold (Current)", buy_and_hold_weights),
        ("Equal-Weight (1/N)", equal_weights),
        ("Benchmark Target", benchmark_weights),
    ]

    summaries: List[StrategyBaselineSummary] = []
    results: List[StrategyScenarioResult] = []

    for name, w_map in strategy_map:
        summaries.append(
            evaluate_strategy_summary(name, w_map, valuation, market_data, policy)
        )
        for sc in scenarios:
            results.append(
                _evaluate_single_scenario(name, w_map, holdings, nav_gbp, sc, policy)
            )

    return ScenarioSuiteReport(
        portfolio_id=valuation.portfolio_id,
        as_of_utc=valuation.as_of_utc,
        base_nav_gbp=nav_gbp,
        strategies=tuple(summaries),
        scenario_results=tuple(results),
        scenarios=tuple(scenarios),
    )
