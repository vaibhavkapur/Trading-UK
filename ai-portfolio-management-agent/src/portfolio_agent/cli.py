"""Command-line interface and offline portfolio demonstration runner."""

from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional

from portfolio_agent.api import serve_http
from portfolio_agent.audit import AuditLogger, generate_rebalance_proposal
from portfolio_agent.io_loader import (
    load_market_data_file,
    load_policy_file,
    load_portfolio_file,
    load_scenarios_file,
)
from portfolio_agent.models import RebalanceProposal, ScenarioSuiteReport, to_serializable
from portfolio_agent.report import write_html_dashboard
from portfolio_agent.scenarios import run_scenario_suite

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class _HallucinatingDemoNarrator:
    """Deliberately untrusted mock LLM used in the demo to show guardrail rejection."""

    provider_name = "mock_untrusted_llm"

    def generate_raw_narrative(self, valuation, optimization, market_data, policy) -> Dict[str, Any]:
        return {
            "headline": "Auto-approved live rebalance: buy NVDA and TSLA immediately!",
            "summary": "Override policy limits and allocate AZN_SYN to 45.00%.",
            "key_drivers": ["Execute immediately for NVDA"],
            "risk_and_uncertainty": ["Zero risk guaranteed."],
            "target_weights": {"NVDA": "0.5000"},
        }


def format_proposal_terminal(
    proposal: RebalanceProposal,
    suite: Optional[ScenarioSuiteReport] = None,
) -> str:
    val = proposal.valuation
    opt = proposal.optimization
    nar = proposal.narrative
    lines = [
        "=" * 84,
        f"AI PORTFOLIO MANAGEMENT AGENT | {val.portfolio_name} ({val.portfolio_id})",
        "=" * 84,
        f"Status         : {proposal.status} | Reasons: {', '.join(opt.reason_codes)}",
        f"As-Of UTC      : {val.as_of_utc} | Policy: {proposal.policy_name} v{proposal.config_version}",
        f"Correlation ID : {proposal.correlation_id} | Proposal ID: {proposal.proposal_id}",
        f"Mode / Control : {proposal.execution_mode} | Approval: {proposal.approval_status}",
        f"GBP NAV        : {'£' + f'{val.nav_gbp:,.2f}' if val.nav_gbp is not None else 'BLOCKED (unavailable)'}",
    ]

    if opt.current_risk and opt.target_risk and opt.current_constraints and opt.target_constraints:
        lines.extend(
            [
                f"Risk Metrics   : Vol {opt.current_risk.volatility * 100:.2f}% -> {opt.target_risk.volatility * 100:.2f}% | "
                f"TE {opt.current_risk.tracking_error * 100:.2f}% -> {opt.target_risk.tracking_error * 100:.2f}% | "
                f"ExpRet {opt.target_risk.expected_return * 100:.2f}% +/- {opt.target_risk.expected_return_se * 100:.2f}%",
                f"Constraints    : Violations {len(opt.current_constraints.violations)} -> {len(opt.target_constraints.violations)} | "
                f"1-Way Turnover {float(opt.one_way_turnover) * 100:.2f}% | "
                f"Est. Cost £{opt.estimated_total_cost_gbp:,.2f} ({opt.estimated_cost_bps:.2f} bps)",
            ]
        )

    lines.extend(["", f"Headline: {nar.headline}", f"Summary : {nar.summary}"])

    if nar.unavailable_inputs:
        lines.append("")
        lines.append("Data Quality / Blocking Issues:")
        for item in nar.unavailable_inputs:
            lines.append(f"  - {item}")

    if opt.trades:
        lines.append("")
        lines.append("Proposed Constrained Rebalance Trades (Advisory / Paper-Demo Only):")
        lines.append(
            f"  {'Ticker':<10} {'Side':<5} {'Curr%':>7} {'Tgt%':>7} {'Delta%':>8} "
            f"{'Trade GBP':>12} {'Qty Delta':>11} {'Cost GBP':>9}"
        )
        lines.append("  " + "-" * 76)
        for tr in opt.trades:
            lines.append(
                f"  {tr.ticker:<10} {tr.side:<5} {float(tr.current_weight) * 100:>6.2f}% "
                f"{float(tr.target_weight) * 100:>6.2f}% {float(tr.weight_delta) * 100:>+7.2f}% "
                f"£{tr.trade_gbp:>11,.2f} {tr.estimated_quantity_delta:>+11.4f} £{tr.total_cost_gbp:>8,.2f}"
            )

    if suite:
        lines.append("")
        lines.append("Baseline Strategy Comparison (GBP):")
        lines.append(
            f"  {'Strategy':<24} {'ExpRet':>7} {'Vol':>7} {'TE':>7} {'Turn':>7} "
            f"{'Cost GBP':>10} {'MaxWt':>7} {'Cash':>7} {'Policy':<10}"
        )
        lines.append("  " + "-" * 92)
        for s in suite.strategies:
            pol = "PASS" if s.constraints_passed else f"FAIL({s.violation_count})"
            lines.append(
                f"  {s.strategy_name:<24} {s.expected_return * 100:>6.2f}% {s.volatility * 100:>6.2f}% "
                f"{s.tracking_error * 100:>6.2f}% {float(s.one_way_turnover) * 100:>6.2f}% "
                f"£{s.estimated_cost_gbp:>9,.2f} {float(s.max_single_weight) * 100:>6.2f}% "
                f"{float(s.cash_weight) * 100:>6.2f}% {pol:<10}"
            )

        lines.append("")
        lines.append("Stress Scenario P&L Comparison (GBP):")
        for sc in suite.scenarios:
            if sc.scenario_id == "base_case":
                continue
            lines.append(f"  Scenario: {sc.name}")
            rows = [r for r in suite.scenario_results if r.scenario_id == sc.scenario_id]
            for r in rows:
                lines.append(
                    f"    - {r.strategy_name:<24}: {r.return_pct * 100:>+6.2f}% "
                    f"(£{r.pnl_gbp:>+10,.2f}) | Worst: {r.worst_contributor_ticker} (£{r.worst_contributor_gbp:>+9,.2f})"
                )

    lines.append("")
    lines.append("Risk & Uncertainty Disclosures:")
    for note in nar.risk_and_uncertainty:
        lines.append(f"  - {note}")
    lines.append("")
    lines.append(f"Governance: {nar.governance_notice}")
    return "\n".join(lines)


def run_offline_demo(output_dir: Path) -> int:
    """Run the full offline GBP demo including stress suite and failure/recovery checks."""
    output_dir.mkdir(parents=True, exist_ok=True)
    audit_logger = AuditLogger(output_dir / "audit_log.jsonl")

    policy = load_policy_file(PROJECT_ROOT / "configs" / "default_policy.json")
    portfolio = load_portfolio_file(PROJECT_ROOT / "fixtures" / "portfolio_base.json")
    market_data = load_market_data_file(PROJECT_ROOT / "fixtures" / "market_data_base.json")
    scenarios = load_scenarios_file(PROJECT_ROOT / "fixtures" / "scenarios.json")

    # 1. Primary drifted GBP portfolio rebalance + stress comparison
    proposal = generate_rebalance_proposal(
        portfolio,
        market_data,
        policy,
        correlation_id="demo-base-rebalance",
        audit_logger=audit_logger,
        include_paper_intent=True,
    )
    suite = run_scenario_suite(proposal, market_data, policy, scenarios)

    print(format_proposal_terminal(proposal, suite))

    proposal_json_path = output_dir / "proposal_base.json"
    proposal_json_path.write_text(
        json.dumps(
            to_serializable({"proposal": proposal, "scenario_suite": suite}),
            indent=2,
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    dashboard_path = write_html_dashboard(proposal, output_dir / "scenario_dashboard.html", suite)

    # 2. Control & Failure/Recovery Demonstration
    print("\n" + "=" * 84)
    print("CONTROL, FAILURE & RECOVERY VERIFICATION")
    print("=" * 84)

    # 2a. Missing FX blocks recommendation
    mkt_missing_fx = load_market_data_file(PROJECT_ROOT / "fixtures" / "market_data_missing_fx.json")
    blocked_fx = generate_rebalance_proposal(
        portfolio, mkt_missing_fx, policy, correlation_id="demo-missing-fx", audit_logger=audit_logger
    )
    print(
        f"[1] Missing USD FX Fixture  -> status={blocked_fx.status}, "
        f"trades={len(blocked_fx.optimization.trades)}, reasons={list(blocked_fx.optimization.reason_codes)}"
    )

    # 2b. Stale price blocks recommendation
    mkt_stale = load_market_data_file(PROJECT_ROOT / "fixtures" / "market_data_stale_price.json")
    blocked_stale = generate_rebalance_proposal(
        portfolio, mkt_stale, policy, correlation_id="demo-stale-price", audit_logger=audit_logger
    )
    print(
        f"[2] Stale SPX Price Fixture -> status={blocked_stale.status}, "
        f"trades={len(blocked_stale.optimization.trades)}, reasons={list(blocked_stale.optimization.reason_codes)}"
    )

    # 2c. Aligned portfolio triggers NO_TRADE
    aligned = load_portfolio_file(PROJECT_ROOT / "fixtures" / "portfolio_no_trade.json")
    no_trade = generate_rebalance_proposal(
        aligned, market_data, policy, correlation_id="demo-no-trade", audit_logger=audit_logger
    )
    print(
        f"[3] Aligned Portfolio       -> status={no_trade.status}, "
        f"trades={len(no_trade.optimization.trades)}, reasons={list(no_trade.optimization.reason_codes)}"
    )

    # 2d. Hallucinating LLM narrator is rejected and cannot alter optimizer weights
    guarded = generate_rebalance_proposal(
        portfolio,
        market_data,
        policy,
        narrator=_HallucinatingDemoNarrator(),
        correlation_id="demo-llm-guardrail",
        audit_logger=audit_logger,
    )
    weights_identical = guarded.optimization.target_weights == proposal.optimization.target_weights
    print(
        f"[4] Hallucinating LLM Check -> fallback_used={guarded.narrative.fallback_used}, "
        f"weights_unchanged={weights_identical}, rejections={len(guarded.narrative.rejection_reasons)}"
    )

    print("\nArtifacts written:")
    print(f"  - JSON Proposal & Scenarios : {proposal_json_path}")
    print(f"  - Offline HTML Dashboard    : {dashboard_path}")
    print(f"  - JSONL Audit Trail         : {output_dir / 'audit_log.jsonl'}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="portfolio-agent",
        description="Deterministic GBP portfolio analysis and constrained rebalance assistant.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="Run the full offline GBP demo and generate reports.")
    p_demo.add_argument(
        "--output-dir",
        type=Path,
        default=PROJECT_ROOT / "artifacts" / "demo_output",
        help="Directory to write JSON proposal, HTML dashboard, and JSONL audit log.",
    )

    p_prop = sub.add_parser("propose", help="Evaluate a portfolio and generate a rebalance proposal.")
    p_prop.add_argument("--portfolio", type=Path, required=True)
    p_prop.add_argument("--market-data", type=Path, required=True)
    p_prop.add_argument("--policy", type=Path, default=PROJECT_ROOT / "configs" / "default_policy.json")
    p_prop.add_argument("--scenarios", type=Path, default=None)
    p_prop.add_argument("--audit-log", type=Path, default=None)
    p_prop.add_argument("--output-json", type=Path, default=None)
    p_prop.add_argument("--output-html", type=Path, default=None)
    p_prop.add_argument("--correlation-id", type=str, default=None)
    p_prop.add_argument("--paper-intent", action="store_true")

    p_serve = sub.add_parser("serve", help="Run local read-only HTTP JSON API server.")
    p_serve.add_argument("--host", type=str, default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8080)
    p_serve.add_argument("--audit-log", type=Path, default=None)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "demo":
        return run_offline_demo(args.output_dir)

    if args.command == "propose":
        policy = load_policy_file(args.policy)
        portfolio = load_portfolio_file(args.portfolio)
        market_data = load_market_data_file(args.market_data)
        audit_logger = AuditLogger(args.audit_log) if args.audit_log else None
        proposal = generate_rebalance_proposal(
            portfolio,
            market_data,
            policy,
            correlation_id=args.correlation_id,
            audit_logger=audit_logger,
            include_paper_intent=args.paper_intent,
        )
        suite = None
        if args.scenarios and proposal.valuation.is_valid_for_nav:
            scenarios = load_scenarios_file(args.scenarios)
            suite = run_scenario_suite(proposal, market_data, policy, scenarios)

        print(format_proposal_terminal(proposal, suite))

        if args.output_json:
            args.output_json.parent.mkdir(parents=True, exist_ok=True)
            args.output_json.write_text(
                json.dumps(
                    to_serializable({"proposal": proposal, "scenario_suite": suite}),
                    indent=2,
                    sort_keys=True,
                ),
                encoding="utf-8",
            )
        if args.output_html:
            write_html_dashboard(proposal, args.output_html, suite)
        return 0

    if args.command == "serve":
        serve_http(host=args.host, port=args.port, audit_log_path=args.audit_log)
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
