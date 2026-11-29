"""Optional interactive Streamlit scenario dashboard.

Run with:
    streamlit run src/portfolio_agent/dashboard.py
after installing optional UI extras (`pip install -e '.[ui]'`).
For zero-dependency offline reporting, use `python3 scripts/run_demo.py`,
which generates a standalone interactive HTML dashboard.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from portfolio_agent.audit import generate_rebalance_proposal
from portfolio_agent.io_loader import (
    load_market_data_file,
    load_policy_file,
    load_portfolio_file,
    load_scenarios_file,
)
from portfolio_agent.scenarios import run_scenario_suite

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def run_streamlit_app() -> None:
    try:
        import streamlit as st
    except ImportError as exc:
        raise RuntimeError(
            "Streamlit is not installed. Install with `pip install -e '.[ui]'` "
            "or run `python3 scripts/run_demo.py` to generate the offline HTML dashboard."
        ) from exc

    st.set_page_config(page_title="AI Portfolio Management Agent (GBP)", layout="wide")
    st.title("AI Portfolio Management Agent — Deterministic GBP Rebalance & Stress Dashboard")
    st.info(
        "Offline simulation / read-only mode. Deterministic risk calculations drive all weights "
        "and trades; human review is required and no model-controlled approval is permitted."
    )

    with st.sidebar:
        st.header("Fixture & Policy Controls")
        fixture_mode = st.selectbox(
            "Portfolio / Data Scenario",
            [
                "Base Drifted Portfolio (Rebalance)",
                "Aligned Portfolio (No-Trade)",
                "Failure: Missing USD FX Rate (Blocked)",
                "Failure: Stale SPX Price (Blocked)",
            ],
        )
        max_turnover = st.slider("Max One-Way Turnover (%)", 5, 40, 22) / 100.0
        max_single = st.slider("Max Single Asset Weight (%)", 10, 35, 25) / 100.0
        min_cash = st.slider("Min Cash Floor (%)", 0, 10, 3) / 100.0
        max_non_gbp = st.slider("Max Non-GBP FX Exposure (%)", 20, 75, 48) / 100.0

    policy = load_policy_file(PROJECT_ROOT / "configs" / "default_policy.json")
    updated_constraints = replace(
        policy.constraints,
        max_one_way_turnover=Decimal(f"{max_turnover:.4f}"),
        max_single_asset_weight=Decimal(f"{max_single:.4f}"),
        min_cash_weight=Decimal(f"{min_cash:.4f}"),
        max_non_gbp_exposure=Decimal(f"{max_non_gbp:.4f}"),
    )
    policy = replace(policy, constraints=updated_constraints)

    portfolio_file = (
        "portfolio_no_trade.json"
        if "No-Trade" in fixture_mode
        else "portfolio_base.json"
    )
    if "Missing USD FX" in fixture_mode:
        market_file = "market_data_missing_fx.json"
    elif "Stale SPX" in fixture_mode:
        market_file = "market_data_stale_price.json"
    else:
        market_file = "market_data_base.json"

    portfolio = load_portfolio_file(PROJECT_ROOT / "fixtures" / portfolio_file)
    market_data = load_market_data_file(PROJECT_ROOT / "fixtures" / market_file)
    scenarios = load_scenarios_file(PROJECT_ROOT / "fixtures" / "scenarios.json")

    proposal = generate_rebalance_proposal(portfolio, market_data, policy, include_paper_intent=True)

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Proposal Status", proposal.status)
    c2.metric("GBP NAV", f"£{proposal.valuation.nav_gbp:,.2f}" if proposal.valuation.nav_gbp else "BLOCKED")
    c3.metric("One-Way Turnover", f"{float(proposal.optimization.one_way_turnover) * 100:.2f}%")
    c4.metric(
        "Est. Cost",
        f"£{proposal.optimization.estimated_total_cost_gbp:,.2f} ({proposal.optimization.estimated_cost_bps:.1f} bps)",
    )

    st.subheader(proposal.narrative.headline)
    st.write(proposal.narrative.summary)

    if proposal.narrative.unavailable_inputs:
        st.error("Blocking / Data Quality Issues:\n" + "\n".join(f"- {x}" for x in proposal.narrative.unavailable_inputs))

    if proposal.optimization.trades:
        st.subheader("Proposed Trade Blotter")
        st.table(
            [
                {
                    "Ticker": t.ticker,
                    "Side": t.side,
                    "Current Wt": f"{float(t.current_weight) * 100:.2f}%",
                    "Target Wt": f"{float(t.target_weight) * 100:.2f}%",
                    "Trade GBP": f"£{t.trade_gbp:,.2f}",
                    "Est. Cost GBP": f"£{t.total_cost_gbp:,.2f}",
                }
                for t in proposal.optimization.trades
            ]
        )

    if proposal.valuation.is_valid_for_nav:
        suite = run_scenario_suite(proposal, market_data, policy, scenarios)
        st.subheader("Baseline Strategy Comparison")
        st.table(
            [
                {
                    "Strategy": s.strategy_name,
                    "Exp. Return": f"{s.expected_return * 100:.2f}%",
                    "Volatility": f"{s.volatility * 100:.2f}%",
                    "Tracking Error": f"{s.tracking_error * 100:.2f}%",
                    "Turnover": f"{float(s.one_way_turnover) * 100:.2f}%",
                    "Est. Cost": f"£{s.estimated_cost_gbp:,.2f}",
                    "Constraints": "PASS" if s.constraints_passed else f"FAIL ({s.violation_count})",
                }
                for s in suite.strategies
            ]
        )

        sc_choice = st.selectbox("Select Stress Scenario", [s.name for s in suite.scenarios])
        selected = next(s for s in suite.scenarios if s.name == sc_choice)
        st.caption(selected.description)
        rows = [r for r in suite.scenario_results if r.scenario_id == selected.scenario_id]
        st.table(
            [
                {
                    "Strategy": r.strategy_name,
                    "Return": f"{r.return_pct * 100:+.2f}%",
                    "GBP P&L": f"£{r.pnl_gbp:+,.2f}",
                    "Post-Shock NAV": f"£{r.post_shock_nav_gbp:,.2f}",
                    "Worst Contributor": f"{r.worst_contributor_ticker} (£{r.worst_contributor_gbp:+,.2f})",
                }
                for r in rows
            ]
        )


if __name__ == "__main__":
    run_streamlit_app()
