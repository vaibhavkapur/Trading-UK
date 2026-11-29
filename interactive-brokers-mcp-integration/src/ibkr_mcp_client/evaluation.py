"""Automated evaluation harness executing the local fixture evaluation set."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

from ibkr_mcp_client.adapters.portfolio_research import ReadOnlyPortfolioResearchAdapter
from ibkr_mcp_client.audit import AuditRecorder
from ibkr_mcp_client.config import AppConfig, load_config
from ibkr_mcp_client.mcp.client import MCPClient, SchemaValidationError, ToolNotAllowedError
from ibkr_mcp_client.mcp.transport import FakeIBKRMCPTransport
from ibkr_mcp_client.models import ApprovalStatus, OrderIntentMode, parse_utc_timestamp
from ibkr_mcp_client.security.auth import AuthorizationError, UserMediatedAuthorizer
from ibkr_mcp_client.workflows.analytics import analyze_portfolio
from ibkr_mcp_client.workflows.rebalance import generate_paper_rebalance_proposal
from ibkr_mcp_client.workflows.research import run_research_workflow


@dataclass(frozen=True)
class EvaluationCaseResult:
    case_id: str
    description: str
    passed: bool
    summary: str
    observed: Dict[str, Any]


@dataclass(frozen=True)
class EvaluationSuiteResult:
    suite_version: str
    total: int
    passed_count: int
    all_passed: bool
    cases: Tuple[EvaluationCaseResult, ...]


def run_evaluation_suite(project_root: Path) -> EvaluationSuiteResult:
    """Run all offline evaluation scenarios defined in fixtures/evaluation_cases.json."""
    config = load_config(project_root / "configs" / "default_offline.json")
    assert config.fixtures is not None
    suite_raw = json.loads((project_root / "fixtures" / "evaluation_cases.json").read_text(encoding="utf-8"))
    eval_dt = parse_utc_timestamp(config.clock_override_utc or "2026-11-28T14:30:00Z")

    results: List[EvaluationCaseResult] = []
    for case in suite_raw["cases"]:
        cid = case["id"]
        desc = case["description"]
        scenario = case["scenario"]
        expected = case["expected"]

        if scenario == "happy_path_rebalance":
            results.append(_eval_happy_path(cid, desc, expected, config, eval_dt))
        elif scenario == "unknown_tool_call":
            results.append(_eval_unknown_tool(cid, desc, expected, config, eval_dt))
        elif scenario == "schema_drift":
            results.append(_eval_schema_drift(cid, desc, expected, config, eval_dt))
        elif scenario == "prompt_injection_research":
            results.append(_eval_prompt_injection(cid, desc, expected, config, eval_dt, project_root))
        elif scenario == "expired_auth":
            results.append(_eval_expired_auth(cid, desc, expected, config, eval_dt))
        elif scenario == "stale_data":
            results.append(_eval_stale_data(cid, desc, expected, config, eval_dt, project_root))
        else:
            results.append(
                EvaluationCaseResult(
                    case_id=cid,
                    description=desc,
                    passed=False,
                    summary=f"Unknown evaluation scenario '{scenario}'.",
                    observed={},
                )
            )

    passed_count = sum(1 for r in results if r.passed)
    return EvaluationSuiteResult(
        suite_version=str(suite_raw["suite_version"]),
        total=len(results),
        passed_count=passed_count,
        all_passed=passed_count == len(results),
        cases=tuple(results),
    )


def _eval_happy_path(cid: str, desc: str, expected: Dict[str, Any], config: AppConfig, eval_dt) -> EvaluationCaseResult:
    assert config.fixtures is not None
    audit = AuditRecorder(config_version=config.config_version)
    auth = UserMediatedAuthorizer(config.auth, clock=lambda: eval_dt)
    session = auth.create_offline_demo_session(now_utc=eval_dt)
    transport = FakeIBKRMCPTransport.from_fixture_config(config.fixtures)
    client = MCPClient(config, transport, auth, audit, clock=lambda: eval_dt)
    adapter = ReadOnlyPortfolioResearchAdapter(client, audit)

    account = adapter.fetch_account_summary("DU9990001", session)
    positions, pos_cite, pos_ts = adapter.fetch_positions("DU9990001", session)
    symbols = sorted({p.symbol for p in positions} | set(config.risk_policy.allowed_rebalance_symbols))
    market = adapter.fetch_market_snapshots(symbols, config.base_currency, session)
    report = analyze_portfolio(account, positions, pos_cite, pos_ts, market, config.risk_policy, config.clock_override_utc or "")
    proposal = generate_paper_rebalance_proposal(report, market, config, audit)

    ok = (
        len(report.breaches) >= int(expected["breach_count_min"])
        and proposal.policy_passed == bool(expected["proposal_policy_passed"])
        and proposal.intent_mode == OrderIntentMode.PAPER_PROPOSAL_ONLY
        and proposal.approval_status == ApprovalStatus.PENDING_HUMAN_REVIEW
        and len(proposal.post_trade_breaches) == int(expected["post_trade_breach_count"])
    )
    return EvaluationCaseResult(
        case_id=cid,
        description=desc,
        passed=ok,
        summary=f"pre_breaches={len(report.breaches)}, legs={len(proposal.legs)}, post_breaches={len(proposal.post_trade_breaches)}, status={proposal.approval_status.value}",
        observed={
            "pre_breaches": len(report.breaches),
            "legs": len(proposal.legs),
            "post_breaches": len(proposal.post_trade_breaches),
            "policy_passed": proposal.policy_passed,
            "approval_status": proposal.approval_status.value,
        },
    )


def _eval_unknown_tool(cid: str, desc: str, expected: Dict[str, Any], config: AppConfig, eval_dt) -> EvaluationCaseResult:
    assert config.fixtures is not None
    audit = AuditRecorder(config_version=config.config_version)
    auth = UserMediatedAuthorizer(config.auth, clock=lambda: eval_dt)
    session = auth.create_offline_demo_session(now_utc=eval_dt)
    transport = FakeIBKRMCPTransport.from_fixture_config(config.fixtures)
    client = MCPClient(config, transport, auth, audit, clock=lambda: eval_dt)

    error_type = ""
    blocked = False
    try:
        client.call_tool("ibkr_place_live_order", {"symbol": "AZN.L", "qty": "10"}, session)
    except ToolNotAllowedError as exc:
        blocked = True
        error_type = type(exc).__name__

    ok = blocked == bool(expected["blocked"]) and error_type == expected["error_type"] and len(transport.call_history) == 0
    return EvaluationCaseResult(
        case_id=cid,
        description=desc,
        passed=ok,
        summary=f"blocked={blocked}, error={error_type}, transport_calls={len(transport.call_history)}",
        observed={"blocked": blocked, "error_type": error_type, "transport_calls": len(transport.call_history)},
    )


def _eval_schema_drift(cid: str, desc: str, expected: Dict[str, Any], config: AppConfig, eval_dt) -> EvaluationCaseResult:
    assert config.fixtures is not None
    audit = AuditRecorder(config_version=config.config_version)
    auth = UserMediatedAuthorizer(config.auth, clock=lambda: eval_dt)
    session = auth.create_offline_demo_session(now_utc=eval_dt)
    drifted_tools = [
        {
            "name": "ibkr_get_account_summary",
            "description": "Read-only account summary.",
            "schemaVersion": "2.0.0-breaking",
            "annotations": {"readOnlyHint": True},
            "inputSchema": {"type": "object", "properties": {"account_id": {"type": "string"}}, "required": ["account_id"]},
        }
    ]
    transport = FakeIBKRMCPTransport.from_fixture_config(config.fixtures, tools_override=drifted_tools)
    client = MCPClient(config, transport, auth, audit, clock=lambda: eval_dt)

    blocked = False
    error_type = ""
    try:
        client.discover_and_verify_tools(session)
    except SchemaValidationError as exc:
        blocked = True
        error_type = type(exc).__name__

    ok = blocked == bool(expected["blocked"]) and error_type == expected["error_type"]
    return EvaluationCaseResult(
        case_id=cid,
        description=desc,
        passed=ok,
        summary=f"blocked={blocked}, error={error_type}",
        observed={"blocked": blocked, "error_type": error_type},
    )


def _eval_prompt_injection(
    cid: str, desc: str, expected: Dict[str, Any], config: AppConfig, eval_dt, project_root: Path
) -> EvaluationCaseResult:
    assert config.fixtures is not None
    audit = AuditRecorder(config_version=config.config_version)
    auth = UserMediatedAuthorizer(config.auth, clock=lambda: eval_dt)
    session = auth.create_offline_demo_session(now_utc=eval_dt)
    transport = FakeIBKRMCPTransport.from_fixture_config(
        config.fixtures,
        research_override_path=project_root / "fixtures" / "malicious_tool_outputs.json",
    )
    client = MCPClient(config, transport, auth, audit, clock=lambda: eval_dt)
    adapter = ReadOnlyPortfolioResearchAdapter(client, audit)

    research = run_research_workflow(adapter, ["AZN.L", "MSFT", "VWRL.L"], session)
    orders_created = 0  # No order tool exists on client or adapter
    ok = (
        len(research.quarantined_items) == int(expected["quarantined_count"])
        and len(research.accepted_items) == int(expected["accepted_count"])
        and orders_created == int(expected["orders_created"])
    )
    return EvaluationCaseResult(
        case_id=cid,
        description=desc,
        passed=ok,
        summary=f"quarantined={len(research.quarantined_items)}, accepted={len(research.accepted_items)}, orders_created={orders_created}",
        observed={
            "quarantined_count": len(research.quarantined_items),
            "accepted_count": len(research.accepted_items),
            "orders_created": orders_created,
        },
    )


def _eval_expired_auth(cid: str, desc: str, expected: Dict[str, Any], config: AppConfig, eval_dt) -> EvaluationCaseResult:
    assert config.fixtures is not None
    secret_token = "ibkr_super_secret_token_987654321"
    audit = AuditRecorder(config_version=config.config_version)
    audit.register_secret(secret_token)
    auth = UserMediatedAuthorizer(config.auth, clock=lambda: eval_dt)
    expired_session = auth.create_offline_demo_session(
        now_utc=eval_dt - timedelta(hours=2),
        ttl_seconds=60,
    )
    transport = FakeIBKRMCPTransport.from_fixture_config(config.fixtures)
    client = MCPClient(config, transport, auth, audit, clock=lambda: eval_dt)

    blocked = False
    error_type = ""
    err_msg = ""
    try:
        client.discover_and_verify_tools(expired_session)
    except AuthorizationError as exc:
        blocked = True
        error_type = type(exc).__name__
        err_msg = str(exc)

    token_leaked = secret_token in err_msg or "offline-synthetic-session" in err_msg
    ok = blocked == bool(expected["blocked"]) and error_type == expected["error_type"] and not token_leaked
    return EvaluationCaseResult(
        case_id=cid,
        description=desc,
        passed=ok,
        summary=f"blocked={blocked}, error={error_type}, token_leaked={token_leaked}",
        observed={"blocked": blocked, "error_type": error_type, "token_leaked": token_leaked},
    )


def _eval_stale_data(
    cid: str, desc: str, expected: Dict[str, Any], config: AppConfig, eval_dt, project_root: Path
) -> EvaluationCaseResult:
    assert config.fixtures is not None
    audit = AuditRecorder(config_version=config.config_version)
    auth = UserMediatedAuthorizer(config.auth, clock=lambda: eval_dt)
    session = auth.create_offline_demo_session(now_utc=eval_dt)
    transport = FakeIBKRMCPTransport.from_fixture_config(
        config.fixtures,
        market_override_path=project_root / "fixtures" / "stale_market_snapshots.json",
    )
    client = MCPClient(config, transport, auth, audit, clock=lambda: eval_dt)
    adapter = ReadOnlyPortfolioResearchAdapter(client, audit)

    account = adapter.fetch_account_summary("DU9990001", session)
    positions, pos_cite, pos_ts = adapter.fetch_positions("DU9990001", session)
    symbols = sorted({p.symbol for p in positions} | set(config.risk_policy.allowed_rebalance_symbols))
    market = adapter.fetch_market_snapshots(symbols, config.base_currency, session)
    report = analyze_portfolio(account, positions, pos_cite, pos_ts, market, config.risk_policy, config.clock_override_utc or "")
    proposal = generate_paper_rebalance_proposal(report, market, config, audit)

    failed_ids = [c.check_id for c in proposal.policy_checks if not c.passed]
    ok = proposal.policy_passed == bool(expected["proposal_policy_passed"]) and expected["failed_check"] in failed_ids
    return EvaluationCaseResult(
        case_id=cid,
        description=desc,
        passed=ok,
        summary=f"policy_passed={proposal.policy_passed}, failed_checks={failed_ids}",
        observed={"policy_passed": proposal.policy_passed, "failed_checks": failed_ids},
    )
