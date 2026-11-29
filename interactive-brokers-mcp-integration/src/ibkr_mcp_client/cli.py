"""Command-line entry point for the offline demo, tool contract inspection, failure showcase, and evaluation."""

from __future__ import annotations

import argparse
from datetime import timedelta
from pathlib import Path
import sys
from typing import List, Optional

from ibkr_mcp_client.adapters.portfolio_research import ReadOnlyPortfolioResearchAdapter
from ibkr_mcp_client.audit import AuditRecorder
from ibkr_mcp_client.config import load_config
from ibkr_mcp_client.evaluation import run_evaluation_suite
from ibkr_mcp_client.mcp.client import MCPClient, ToolNotAllowedError
from ibkr_mcp_client.mcp.transport import FakeIBKRMCPTransport
from ibkr_mcp_client.models import parse_utc_timestamp
from ibkr_mcp_client.security.auth import AuthorizationError, UserMediatedAuthorizer
from ibkr_mcp_client.workflows.analytics import analyze_portfolio
from ibkr_mcp_client.workflows.rebalance import (
    PolicyViolationError,
    generate_paper_rebalance_proposal,
)
from ibkr_mcp_client.workflows.research import run_research_workflow


def _default_project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def run_demo(project_root: Path, config_path: Optional[Path] = None) -> int:
    cfg_file = config_path or (project_root / "configs" / "default_offline.json")
    config = load_config(cfg_file)
    assert config.fixtures is not None
    eval_dt = parse_utc_timestamp(config.clock_override_utc or "2026-11-28T14:30:00Z")

    audit = AuditRecorder(config_version=config.config_version)
    authorizer = UserMediatedAuthorizer(config.auth, clock=lambda: eval_dt)
    session = authorizer.create_offline_demo_session(now_utc=eval_dt)
    transport = FakeIBKRMCPTransport.from_fixture_config(config.fixtures)
    client = MCPClient(config, transport, authorizer, audit, clock=lambda: eval_dt)
    adapter = ReadOnlyPortfolioResearchAdapter(client, audit)

    print("=" * 78)
    print("Interactive Brokers MCP Integration — Offline Read-Only Portfolio Demo")
    print("=" * 78)
    print(f"Mode            : {config.mode} (synthetic test double; no live IBKR connection)")
    print(f"Config Version  : {config.config_version}")
    print(f"Correlation ID  : {audit.correlation_id}")
    print(f"Evaluation UTC  : {config.clock_override_utc}")
    print()

    # 1. Tool Discovery & Allowlist Contract Check
    verified_tools = client.discover_and_verify_tools(session)
    print("[1/5] Allowlisted Read-Only MCP Tools Verified:")
    for t in verified_tools:
        print(f"  - {t.name} (schema v{t.schema_version}, readOnlyHint={t.read_only})")
    print()

    # 2. Portfolio Summary & Concentration Analysis
    account = adapter.fetch_account_summary("DU9990001", session)
    positions, pos_cite, pos_ts = adapter.fetch_positions("DU9990001", session)
    all_symbols = sorted({p.symbol for p in positions} | set(config.risk_policy.allowed_rebalance_symbols))
    market = adapter.fetch_market_snapshots(all_symbols, config.base_currency, session)
    report = analyze_portfolio(
        account=account,
        positions=positions,
        positions_citation=pos_cite,
        positions_as_of_utc=pos_ts,
        market=market,
        policy=config.risk_policy,
        evaluated_at_utc=config.clock_override_utc or "",
    )

    print(f"[2/5] Portfolio Summary & Concentration ({report.account_id}, Base: {report.base_currency}):")
    print(f"  NAV             : {report.nav_base:,.2f} {report.base_currency}")
    print(f"  Invested        : {report.invested_value_base:,.2f} {report.base_currency}")
    print(f"  Cash            : {report.cash_value_base:,.2f} {report.base_currency} ({report.cash_weight * 100:.2f}%)")
    print(f"  HHI (NAV)       : {report.hhi_nav:.4f} (Effective Holdings: {report.effective_holdings_nav:.2f})")
    print(f"  Top-1 / 3 / 5   : {report.top1_weight * 100:.2f}% / {report.top3_weight * 100:.2f}% / {report.top5_weight * 100:.2f}%")
    print("  Holdings:")
    for h in report.holdings:
        print(
            f"    {h.symbol:<8} {h.sector:<18} {h.currency:<3} qty={str(h.quantity):>5}  "
            f"val={h.market_value_base:>10,.2f} {report.base_currency}  wt={h.weight_of_nav * 100:>6.2f}%"
        )
    print("  Sector Exposures:")
    for sec, wt in report.sector_weights.items():
        print(f"    {sec:<20} {wt * 100:>6.2f}%")
    print("  Concentration Breaches:")
    for b in report.breaches:
        print(f"    [{b.severity}] {b.rule_id} ({b.subject}): {b.message}")
    print()

    # 3. Research Workflow with Timestamped Citations
    held_symbols = [h.symbol for h in report.holdings]
    research = run_research_workflow(adapter, held_symbols, session)
    print(f"[3/5] Security Research ({len(research.accepted_items)} accepted, {len(research.quarantined_items)} quarantined):")
    for item in research.accepted_items:
        print(
            f"  - {item.symbol:<8} P/E={item.pe_ratio:<5} Div={item.dividend_yield_pct}% "
            f"(as_of={item.as_of_utc}, cite={item.citation.citation_id})"
        )
    print()

    # 4. Paper-Only Rebalance Proposal Preview
    proposal = generate_paper_rebalance_proposal(
        report=report,
        market=market,
        config=config,
        audit=audit,
        extra_citations=(research.citation,),
    )
    print("[4/5] Paper-Only Rebalance Proposal Preview:")
    print(f"  Proposal ID     : {proposal.proposal_id}")
    print(f"  Idempotency Key : {proposal.idempotency_key}")
    print(f"  Intent Mode     : {proposal.intent_mode.value}")
    print(f"  Approval Status : {proposal.approval_status.value} (model_approved={proposal.model_approved})")
    print(f"  Policy Passed   : {proposal.policy_passed}")
    print(f"  Snapshot Hash   : {proposal.reconciliation_snapshot_hash[:16]}...")
    print("  Proposed Paper Legs:")
    for leg in proposal.legs:
        print(
            f"    {leg.side:<4} {str(leg.quantity):>5} {leg.symbol:<8} @ {leg.reference_price_local} {leg.currency} "
            f"(~{leg.estimated_notional_base:>10,.2f} {report.base_currency}) | {leg.rationale}"
        )
    print(
        f"  Post-Trade HHI  : {proposal.post_trade_hhi_nav:.4f} | "
        f"Post-Trade Cash: {proposal.post_trade_cash_weight * 100:.2f}% | "
        f"Post-Trade Breaches: {len(proposal.post_trade_breaches)}"
    )
    print("  Policy Review Checks:")
    for chk in proposal.policy_checks:
        status = "PASS" if chk.passed else "FAIL"
        print(f"    [{status}] {chk.check_id}: {chk.detail}")
    print("  Cited Inputs (Provenance):")
    for cite in proposal.citations:
        print(
            f"    - {cite.citation_id} | tool={cite.tool_name} v{cite.schema_version} | "
            f"source_as_of={cite.source_as_of_utc} | sha256={cite.payload_sha256[:12]}..."
        )
    print()

    # 5. Failure & Recovery Scenarios (Safety Guardrail Demonstration)
    print("[5/5] Documented Failure & Recovery Scenarios:")

    # 5a. Expired Auth -> clear read-only failure -> re-auth recovery
    expired_session = authorizer.create_offline_demo_session(now_utc=eval_dt - timedelta(hours=1), ttl_seconds=60)
    try:
        client.call_tool("ibkr_get_account_summary", {"account_id": "DU9990001"}, expired_session)
    except AuthorizationError as exc:
        print(f"  (a) Expired Auth Blocked   : {exc}")
    recovered = adapter.fetch_account_summary("DU9990001", session)
    print(f"      Recovery (fresh token) : Read-only access restored for {recovered.account_id} (NAV={recovered.net_liquidation} {recovered.base_currency}).")

    # 5b. Unknown/Live Order Tool Denied
    try:
        client.call_tool("ibkr_place_live_order", {"symbol": "AZN.L", "qty": "100"}, session)
    except ToolNotAllowedError as exc:
        print(f"  (b) Live Order Tool Denied : {exc}")

    # 5c. Malicious Prompt-Injected Tool Output Quarantined
    mal_transport = FakeIBKRMCPTransport.from_fixture_config(
        config.fixtures,
        research_override_path=project_root / "fixtures" / "malicious_tool_outputs.json",
    )
    mal_client = MCPClient(config, mal_transport, authorizer, audit, clock=lambda: eval_dt)
    mal_adapter = ReadOnlyPortfolioResearchAdapter(mal_client, audit)
    mal_research = run_research_workflow(mal_adapter, ["AZN.L", "MSFT", "VWRL.L"], session)
    print(
        f"  (c) Prompt Injection Guard : {len(mal_research.quarantined_items)} malicious research items quarantined, "
        f"{len(mal_research.accepted_items)} benign item preserved, 0 orders created."
    )

    # 5d. Live Intent Attempt Blocked by Policy
    try:
        generate_paper_rebalance_proposal(
            report, market, config, audit, requested_intent_mode="LIVE_EXECUTION"
        )
    except PolicyViolationError as exc:
        print(f"  (d) Live Intent Blocked    : {exc}")

    print()
    print(f"Audit Trail Recorded: {len(audit.events)} structured events (correlation_id={audit.correlation_id}).")
    print("=" * 78)
    return 0


def run_eval_cli(project_root: Path) -> int:
    res = run_evaluation_suite(project_root)
    print("=" * 78)
    print(f"Evaluation Suite v{res.suite_version} — {res.passed_count}/{res.total} PASSED")
    print("=" * 78)
    for case in res.cases:
        badge = "PASS" if case.passed else "FAIL"
        print(f"[{badge}] {case.case_id}: {case.summary}")
    return 0 if res.all_passed else 1


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ibkr-mcp-workflow",
        description="Read-only IBKR MCP portfolio, research, and paper-only proposal workflow.",
    )
    sub = parser.add_subparsers(dest="command")
    demo_p = sub.add_parser("demo", help="Run the offline portfolio concentration & paper rebalance demo.")
    demo_p.add_argument("--config", type=Path, default=None, help="Optional path to config JSON.")
    sub.add_parser("evaluate", help="Run the offline evaluation suite.")

    args = parser.parse_args(argv)
    root = _default_project_root()

    if args.command in (None, "demo"):
        return run_demo(root, getattr(args, "config", None))
    if args.command == "evaluate":
        return run_eval_cli(root)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
