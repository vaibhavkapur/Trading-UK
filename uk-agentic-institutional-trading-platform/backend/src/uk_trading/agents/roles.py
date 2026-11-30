"""The ten bounded agent roles and their read-only tools.

Roles are deterministic modules by default (model-free mode). Each role:

* may only call the tools on its allowlist, within a call budget and deadline;
* reads sibling capabilities through adapters -- never the ledger, policy,
  approval or execution services' write paths (no such tool exists);
* returns a typed output that separates observed facts (with evidence ids)
  from assumptions and interpretations, and abstains when inputs are missing.

An optional model provider can *suggest* a role's output; the suggestion is
validated and otherwise discarded (see ``agents/provider.py``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_FLOOR, Decimal
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional

from pydantic import Field

from uk_trading.agents.outputs import (
    AgentOutput,
    AgentRole,
    CandidateTrade,
    Citation,
    ComplianceExplanation,
    DerivativesAnalysis,
    ExecutionPlan,
    FixedIncomeAnalysis,
    MarketBrief,
    PlanStep,
    RebalanceProposal,
    ResearchBrief,
    ResearchPlan,
    RiskExplanation,
    StrategyComparison,
    StrategyResult,
    WorkflowSummary,
)
from uk_trading.agents.provider import AgentRunner, ModelProvider, ValidationContext
from uk_trading.agents.tools import NoArgs, ToolArgs, ToolBudget, ToolContext, ToolRegistry, ToolSpec
from uk_trading.domain.errors import PlatformError
from uk_trading.domain.hashing import canonical_hash, to_canonical, utc_iso
from uk_trading.domain.models import (
    OrderProposal,
    OrderType,
    PolicyDecision,
    ResearchEvidence,
    Side,
)
from uk_trading.services.security import Principal

if TYPE_CHECKING:
    from uk_trading.platform import Platform

ZERO = Decimal("0")
AGENT_USER = "agent.copilot"
ROLE_BUDGETS = {role.value: (10, 180.0) for role in AgentRole}
QUANT_KINDS = ("ftse100_backtest", "ftse250_pairs", "gbp_fx_strategy", "eu_arbitrage_sensitivity")
DERIVATIVE_KINDS = ("option_analytics", "metals_carry")
INDEX_LINKED_ISIN = "GB00SYNIL019"

KEYWORDS = {
    "equity": ("equity", "equities", "stock", "share", "ftse", "healthcare", "holding"),
    "gilt": ("gilt", "bond", "fixed income", "rates", "duration"),
    "fx": ("fx", "currency", "foreign exchange", "sterling", "dollar", "euro"),
    "derivatives": ("derivative", "option", "metal", "copper", "forward", "hedge"),
    "rebalance": ("rebalance", "allocation", "propose", "paper order", "order"),
    "research": ("research", "analyse", "analyze", "summarise", "summarize", "compare", "strategy", "strategies"),
}


# -- bounded tool arguments -------------------------------------------------------


class InstrumentArgs(ToolArgs):
    instrument_id: str = Field(max_length=40)


class SymbolsArgs(ToolArgs):
    symbols: List[str] = Field(min_length=1, max_length=6)


class QueryArgs(ToolArgs):
    query: str = Field(min_length=1, max_length=40)


class EpicArgs(ToolArgs):
    epic: str = Field(min_length=3, max_length=40)


class SaxoQuoteArgs(ToolArgs):
    uic: int = Field(ge=1, le=10_000_000)
    asset_type: str = Field(max_length=20)


class FxPairsArgs(ToolArgs):
    instruments: List[str] = Field(min_length=1, max_length=6)


class KindArgs(ToolArgs):
    kind: str = Field(max_length=40)


class IsinArgs(ToolArgs):
    isin: str = Field(min_length=6, max_length=20)


class RouteArgs(ToolArgs):
    instrument_id: str = Field(max_length=40)
    side: Side
    quantity: Decimal = Field(gt=0, le=Decimal("10000000"))
    limit_price: Optional[Decimal] = Field(default=None, gt=0)


@dataclass
class RunContext(ToolContext):
    """Tool context plus the evidence gathered during one agent run."""

    as_of: Optional[datetime] = None
    scenario: Dict[str, Any] = field(default_factory=dict)
    evidence: Dict[str, ResearchEvidence] = field(default_factory=dict)
    excluded_evidence: List[Dict[str, Any]] = field(default_factory=list)

    def add_evidence(self, item: ResearchEvidence) -> Optional[str]:
        """Register evidence; anything not yet available at ``as_of`` is excluded (no look-ahead)."""
        assert self.as_of is not None
        if item.availability_time > self.as_of:
            self.excluded_evidence.append({"evidence_id": item.evidence_id, "source_ref": item.source_ref,
                                           "availability_time": utc_iso(item.availability_time),
                                           "reason": "LOOK_AHEAD: not available at the scenario clock"})
            return None
        self.evidence[item.evidence_id] = item
        return item.evidence_id

    def record(self, source_ref: str, claims: List[str], payload: Dict[str, Any], *,
               effective: Optional[datetime] = None, available: Optional[datetime] = None,
               limitations: Optional[List[str]] = None, kind: str = "observed") -> Optional[str]:
        assert self.as_of is not None
        safe = to_canonical(payload)
        item = ResearchEvidence(
            evidence_id="ev-" + canonical_hash({"source_ref": source_ref, "payload": safe})[:16],
            source_ref=source_ref,
            effective_time=effective or self.as_of,
            availability_time=available or effective or self.as_of,
            retrieval_time=self.as_of,
            checksum=canonical_hash(safe),
            claims=claims,
            limitations=list(limitations or []),
            kind=kind,
            payload=safe,
        )
        return self.add_evidence(item)


@dataclass
class AgentRun:
    request: str
    account_id: str
    portfolio_id: str
    correlation_id: str
    as_of: datetime
    plan: Optional[ResearchPlan] = None
    outputs: Dict[str, AgentOutput] = field(default_factory=dict)
    evidence: Dict[str, ResearchEvidence] = field(default_factory=dict)
    excluded_evidence: List[Dict[str, Any]] = field(default_factory=list)
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    records: List[Dict[str, Any]] = field(default_factory=list)
    errors: List[Dict[str, Any]] = field(default_factory=list)

    def output(self, name: str) -> Optional[AgentOutput]:
        return self.outputs.get(name)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "request": self.request,
            "account_id": self.account_id,
            "portfolio_id": self.portfolio_id,
            "correlation_id": self.correlation_id,
            "as_of": utc_iso(self.as_of),
            "plan": self.plan.model_dump(mode="json") if self.plan else None,
            "outputs": {name: out.model_dump(mode="json") for name, out in self.outputs.items()},
            "evidence_ids": sorted(self.evidence),
            "excluded_evidence": self.excluded_evidence,
            "tool_calls": self.tool_calls,
            "agent_records": self.records,
            "errors": self.errors,
        }


def _pick(data: Any, *path: str, default: Any = None) -> Any:
    for key in path:
        if not isinstance(data, dict) or key not in data:
            return default
        data = data[key]
    return data


def _parse_time(value: Any, fallback: datetime) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return fallback
    return fallback


class AgentTeam:
    def __init__(self, platform: "Platform") -> None:
        self.platform = platform
        self.registry = ToolRegistry()
        self._register_tools()
        self._allowlists()

    # -- tools ------------------------------------------------------------------------

    def _adapter(self, capability: str) -> Any:
        return self.platform.registry.by_capability(capability)

    def _register_tools(self) -> None:
        p = self.platform
        reg = self.registry

        def market_snapshot(_: NoArgs, ctx: RunContext) -> Dict[str, Any]:
            snapshot = p.market.snapshot
            held = {pos["instrument_id"] for pos in p.portfolio_fixture(ctx.portfolio_id)["positions"]}
            quotes = []
            for quote in snapshot.quotes:
                if quote.instrument_id not in held and not quote.executable:
                    continue
                quotes.append({"instrument_id": quote.instrument_id, "bid": quote.bid, "ask": quote.ask,
                               "quote_unit": quote.quote_unit, "as_of": utc_iso(quote.as_of),
                               "age_seconds": (ctx.as_of - quote.as_of).total_seconds() if ctx.as_of else None,
                               "quality": quote.quality.value, "executable": quote.executable})
            ev = ctx.record(f"market-data://{snapshot.snapshot_id}",
                            [f"snapshot {snapshot.snapshot_id} holds {len(snapshot.quotes)} synthetic quotes"],
                            {"snapshot_id": snapshot.snapshot_id, "snapshot_hash": snapshot.snapshot_hash,
                             "quotes": len(snapshot.quotes), "fx_rates": len(snapshot.fx_rates)},
                            effective=snapshot.as_of, limitations=["synthetic prices; not market observations"])
            return {"snapshot_id": snapshot.snapshot_id, "snapshot_hash": snapshot.snapshot_hash,
                    "as_of": utc_iso(snapshot.as_of), "quotes": quotes, "evidence_id": ev,
                    "fx_rates": [{"pair": f"{r.base}/{r.quote}", "mid": r.mid} for r in snapshot.fx_rates]}

        def equity_scan(_: NoArgs, ctx: RunContext) -> Dict[str, Any]:
            record = p.research.run_sync("equity_scan")
            result = record["result"]
            clock = _parse_time(result.get("as_of"), ctx.as_of)  # type: ignore[arg-type]
            alerts = result.get("alerts", [])
            summary = {
                "run_id": record["run_id"], "screen_as_of": result.get("as_of"), "counts": result.get("counts"),
                "top_candidates": [c.get("ticker") for c in result.get("candidates", [])[:8]],
                "excluded": [{"ticker": e.get("ticker"), "reason": e.get("reason")}
                             for e in result.get("excluded", [])],
                "stale_quote_handling": result.get("stale_quote_handling"), "alerts": len(alerts),
            }
            ev = ctx.record(f"sibling://uk-equity-market-scanner/scan?run={record['run_id']}",
                            [f"screen matched {len(result.get('candidates', []))} synthetic names at its own clock"],
                            summary, effective=clock,
                            limitations=["screen runs on the scanner's own fixture clock, which is older than the "
                                         "scenario clock: historical context only, not current signals"])
            return dict(summary, evidence_id=ev, alert_sample=alerts[:5])

        def broker_capabilities(_: NoArgs, ctx: RunContext) -> Dict[str, Any]:
            capabilities = [c.model_dump(mode="json") for c in self._adapter("BrokerGateway").list_capabilities()]
            ev = ctx.record("sibling://unified-uk-broker-gateway/capabilities",
                            [f"{len(capabilities)} simulated broker families discovered"],
                            {"brokers": [{"broker_id": c["broker_id"], "asset_classes": c["asset_classes"],
                                          "order_types": c["order_types"], "unsupported": c["unsupported"]}
                                         for c in capabilities]},
                            limitations=["fixture-verified simulators; no broker connectivity"])
            return {"brokers": capabilities, "evidence_id": ev}

        def _evidence_tool(source: str, fetch: Callable[[Any, RunContext], List[ResearchEvidence]],
                           ) -> Callable[[Any, RunContext], Dict[str, Any]]:
            def handler(args: Any, ctx: RunContext) -> Dict[str, Any]:
                items = fetch(args, ctx)
                accepted = []
                for item in items:
                    if ctx.add_evidence(item):
                        accepted.append({"evidence_id": item.evidence_id, "source_ref": item.source_ref,
                                         "claims": item.claims[:4], "limitations": item.limitations[:4],
                                         "effective_time": utc_iso(item.effective_time),
                                         "availability_time": utc_iso(item.availability_time)})
                return {"source": source, "evidence": accepted, "returned": len(items),
                        "excluded_look_ahead": len(items) - len(accepted)}
            return handler

        def research_brief(args: InstrumentArgs, ctx: RunContext) -> Dict[str, Any]:
            instrument = p.market.instrument(args.instrument_id)
            documents = list(_pick(ctx.scenario, "research", "documents", default=[]))
            documents += list(ctx.scenario.get("extra_documents", []))
            documents = [dict(d, published_at=_parse_time(d.get("published_at"), ctx.as_of))  # type: ignore[arg-type]
                         for d in documents]
            brief = self._adapter("ResearchService").research_brief(
                instrument.venue_ids.get("XLON", instrument.symbol), ctx.as_of, documents=documents or None,
                correlation_id=ctx.correlation_id)
            accepted = [e for e in brief["evidence"] if ctx.add_evidence(e)]
            return {
                "ticker": brief["ticker"], "coverage": brief["coverage"], "point_in_time": brief["point_in_time"],
                "injection": brief["injection"],
                "citations": brief["citations"][:12],
                "evidence": [{"evidence_id": e.evidence_id, "source_ref": e.source_ref, "claims": e.claims[:3],
                              "availability_time": utc_iso(e.availability_time)} for e in accepted],
                "summary": _pick(brief, "brief", "executive_summary", default=""),
                "limitations": brief.get("limitations", [])[:6],
            }

        def quant_research(args: KindArgs, ctx: RunContext) -> Dict[str, Any]:
            if args.kind not in QUANT_KINDS:
                from uk_trading.domain.errors import ToolDenied
                raise ToolDenied(f"research kind {args.kind!r} is not allowlisted for this tool",
                                 details={"allowed": list(QUANT_KINDS)})
            record = p.research.run_sync(args.kind)
            result = record["result"]
            summary = self._strategy_summary(args.kind, record)
            ev = ctx.record(f"sibling://{record['capability']}/{args.kind}?run={record['run_id']}",
                            [f"{args.kind} completed with fingerprint {summary['fingerprint'][:16]}"], summary,
                            effective=_parse_time(_pick(result, "results", "fixture", "as_of")
                                                  or result.get("fixture_clock"), ctx.as_of),  # type: ignore[arg-type]
                            limitations=list(result.get("limitations", []))[:4]
                            + ["backtest on the sibling's synthetic fixture and its own clock"])
            return dict(summary, evidence_id=ev)

        def analytics(kind: str) -> Callable[[NoArgs, RunContext], Dict[str, Any]]:
            def handler(_: NoArgs, ctx: RunContext) -> Dict[str, Any]:
                record = p.research.run_sync(kind)
                ev = ctx.record(f"sibling://{record['capability']}/{kind}?run={record['run_id']}",
                                [f"{kind} computed by the sibling engine"],
                                {"run_id": record["run_id"], "result_hash": record["result_hash"]},
                                limitations=[str(record["result"].get("source_note", ""))])
                return {"run_id": record["run_id"], "result": record["result"], "evidence_id": ev}
            return handler

        def gilt_price(args: IsinArgs, ctx: RunContext) -> Dict[str, Any]:
            return self._adapter("GiltAnalyticsAdapter").price_gilt(args.isin)

        def portfolio_snapshot(_: NoArgs, ctx: RunContext) -> Dict[str, Any]:
            with p.db.transaction() as conn:
                snapshot = p.ledger.snapshot(conn, portfolio_id=ctx.portfolio_id, account_id=ctx.account_id,
                                             market=p.market)
            body = snapshot.model_dump(mode="json")
            ev = ctx.record(f"ledger://{ctx.portfolio_id}/snapshot?entries={snapshot.journal_entries}",
                            [f"ledger NAV {snapshot.nav_base} {snapshot.base_currency} from "
                             f"{snapshot.journal_entries} journal entries"],
                            {"nav_base": snapshot.nav_base, "complete": snapshot.complete,
                             "journal_entries": snapshot.journal_entries,
                             "market_snapshot_id": snapshot.market_snapshot_id,
                             "missing_inputs": snapshot.missing_inputs})
            return dict(body, evidence_id=ev)

        def rebalance_candidates(_: NoArgs, ctx: RunContext) -> Dict[str, Any]:
            return self._rebalance(ctx)

        def risk_report(_: NoArgs, ctx: RunContext) -> Dict[str, Any]:
            with p.db.transaction() as conn:
                report = p.risk.report(conn, portfolio_id=ctx.portfolio_id, account_id=ctx.account_id,
                                       market=p.market, persist=False)
            body = report.model_dump(mode="json")
            ev = ctx.record(f"sibling://hedge-fund-portfolio-risk-management-system/risk_report?{report.model_version}",
                            [f"1-day {report.confidence:.0%} historical VaR {report.var_base} GBP"
                             if report.var_base is not None else "VaR unavailable: risk-model coverage incomplete"],
                            {"var_base": report.var_base, "complete": report.complete, "model": report.model,
                             "model_version": report.model_version, "missing_inputs": report.missing_inputs,
                             "scenarios": [{"scenario_id": s.get("scenario_id"), "pnl_base": s.get("pnl_base")}
                                           for s in report.scenarios]},
                            limitations=report.assumptions[:3])
            return dict(body, evidence_id=ev)

        def policy_limits(_: NoArgs, ctx: RunContext) -> Dict[str, Any]:
            with p.db.transaction() as conn:
                active = p.policy_store.active(conn)
                reservations = p.reservations.summary(conn)
                kill = p.kill_switch.state(conn)
            policy = active["policy"]
            return {"policy_version": active["policy_version"], "portfolio_limits": policy["portfolio_limits"],
                    "pretrade": {k: policy["pretrade_controls"][k] for k in (
                        "max_order_notional_gbp", "max_order_quantity", "price_collar_pct",
                        "max_gross_notional_gbp", "max_quote_age_seconds")},
                    "execution": policy["execution"], "reservations": reservations,
                    "kill_switch_active": kill["active"],
                    "note": "illustrative limits; not regulatory thresholds"}

        def route_estimate(args: RouteArgs, ctx: RunContext) -> Dict[str, Any]:
            from uk_trading.domain.models import OrderLeg, RoutingEnvelope

            instrument = p.market.instrument(args.instrument_id)
            limit = args.limit_price or p.builder.default_limit(instrument, args.side)
            leg = OrderLeg(leg_id="estimate", instrument_id=instrument.instrument_id, side=args.side,
                           quantity=args.quantity, order_type=OrderType.LIMIT, limit_price=limit,
                           quote_unit=instrument.quote_unit, settlement_currency=instrument.settlement_currency)
            venues = p.builder.eligible_venues(instrument)
            brokers = p.builder.eligible_brokers(instrument, OrderType.LIMIT)
            from datetime import timedelta

            from uk_trading.domain.money import notional_in_settlement, round_money

            notional = round_money(notional_in_settlement(args.quantity, limit, instrument.quote_unit,
                                                          instrument.multiplier))
            envelope = RoutingEnvelope(eligible_venues=venues or ["NONE"], eligible_brokers=brokers or ["none"],
                                       max_quantity=args.quantity, max_notional_base=notional,
                                       max_cost_base=notional, limit_price_bound=limit,
                                       expires_at=ctx.as_of + timedelta(minutes=30))  # type: ignore[operator]
            estimate = p.builder.estimate_costs(leg, instrument, brokers, venues, envelope)
            ev = ctx.record(f"sibling://multi-asset-smart-order-router/plan_route?{instrument.instrument_id}",
                            [f"router estimate: venue {estimate.get('venue_id')}, venue fees "
                             f"{estimate.get('venue_fees')} GBP; broker fees {estimate.get('broker_fees')} GBP"],
                            {"instrument_id": instrument.instrument_id, "limit_price": limit, "notional": notional,
                             "venue_id": estimate.get("venue_id"), "venue_fees": estimate.get("venue_fees"),
                             "broker_id": estimate.get("broker_id"), "broker_fees": estimate.get("broker_fees")},
                            limitations=["top of book replicated across venues; synthetic fee schedules"])
            return {"instrument_id": instrument.instrument_id, "limit_price": limit, "notional_gbp": notional,
                    "eligible_venues": venues, "eligible_brokers": brokers, "estimate": estimate, "evidence_id": ev}

        def surveillance_cases(_: NoArgs, ctx: RunContext) -> Dict[str, Any]:
            with p.db.transaction() as conn:
                cases = p.surveillance.list_cases(conn, account_ids=[ctx.account_id])
            return {"cases": [{"case_id": c["case_id"], "rule_id": c["rule_id"], "indicator": c["indicator"],
                               "status": c["status"]} for c in cases]}

        specs = [
            ToolSpec("market_snapshot", "Synthetic quotes and FX with freshness", NoArgs, market_snapshot,
                     "flagship market data"),
            ToolSpec("equity_scan", "UK equity screen with stale-quote exclusion", NoArgs, equity_scan,
                     "project 18"),
            ToolSpec("broker_capabilities", "Simulated broker capability discovery", NoArgs, broker_capabilities,
                     "project 6"),
            ToolSpec("ibkr_security_research", "Fixture-backed IBKR research notes", SymbolsArgs, _evidence_tool(
                "project 7", lambda a, c: self._adapter("IBKRResearchTools").security_research(
                    a.symbols, as_of=c.as_of)), "project 7"),
            ToolSpec("t212_instrument_research", "Trading 212 MCP instrument lookup (read-only)", QueryArgs,
                     _evidence_tool("project 8", lambda a, c: [self._adapter("Trading212MCPClient")
                                                               .instrument_research(a.query, as_of=c.as_of)]),
                     "project 8"),
            ToolSpec("ig_market_research", "IG MCP market details (read-only)", EpicArgs, _evidence_tool(
                "project 9", lambda a, c: [self._adapter("IGMCPClient").market_research(a.epic, as_of=c.as_of)]),
                     "project 9"),
            ToolSpec("saxo_quote", "Saxo MCP capability-aware quote (read-only)", SaxoQuoteArgs, _evidence_tool(
                "project 10", lambda a, c: [self._adapter("SaxoMCPClient").quote(a.uic, a.asset_type,
                                                                                as_of=c.as_of)]), "project 10"),
            ToolSpec("oanda_fx_prices", "OANDA MCP fixture FX prices (read-only)", FxPairsArgs, _evidence_tool(
                "project 11", lambda a, c: [self._adapter("OandaMCPClient").fx_prices(a.instruments,
                                                                                    as_of=c.as_of)]), "project 11"),
            ToolSpec("research_brief", "Point-in-time cited brief with injection screening", InstrumentArgs,
                     research_brief, "project 14"),
            ToolSpec("quant_research", "Allowlisted backtests and simulations", KindArgs, quant_research,
                     "projects 16, 17, 19, 21"),
            ToolSpec("gilt_analytics", "Gilt ladder value, DV01 and curve shocks", NoArgs,
                     analytics("gilt_analytics"), "project 20"),
            ToolSpec("gilt_price", "Price one conventional gilt", IsinArgs, gilt_price, "project 20"),
            ToolSpec("option_analytics", "European option price, Greeks and parity", NoArgs,
                     analytics("option_analytics"), "project 22"),
            ToolSpec("metals_carry", "Synthetic metal forward mark, carry and margin", NoArgs,
                     analytics("metals_carry"), "project 23"),
            ToolSpec("portfolio_snapshot", "Ledger positions, cash and GBP valuation", NoArgs, portfolio_snapshot,
                     "project 24"),
            ToolSpec("rebalance_candidates", "Constrained allocation candidates (non-executing)", NoArgs,
                     rebalance_candidates, "project 13"),
            ToolSpec("risk_report", "Concentration, VaR and stress on the current portfolio", NoArgs, risk_report,
                     "project 28"),
            ToolSpec("policy_limits", "Active illustrative limits and headroom", NoArgs, policy_limits,
                     "flagship policy store"),
            ToolSpec("route_estimate", "Simulated route comparison and cost estimate", RouteArgs, route_estimate,
                     "projects 29 and 1-5"),
            ToolSpec("surveillance_cases", "Open surveillance review cases", NoArgs, surveillance_cases,
                     "project 30"),
        ]
        for spec in specs:
            reg.register(spec)

    def _allowlists(self) -> None:
        allow = self.registry.allow
        allow(AgentRole.SUPERVISOR.value, ["broker_capabilities"])
        allow(AgentRole.MARKET_INTELLIGENCE.value, [
            "market_snapshot", "equity_scan", "broker_capabilities", "ibkr_security_research",
            "t212_instrument_research", "ig_market_research", "saxo_quote", "oanda_fx_prices"])
        allow(AgentRole.INVESTMENT_RESEARCH.value, ["research_brief"])
        allow(AgentRole.QUANT_RESEARCH.value, ["quant_research"])
        allow(AgentRole.DERIVATIVES.value, ["option_analytics", "metals_carry", "ig_market_research"])
        allow(AgentRole.FIXED_INCOME.value, ["gilt_analytics", "gilt_price"])
        allow(AgentRole.PORTFOLIO_MANAGER.value, ["portfolio_snapshot", "rebalance_candidates"])
        allow(AgentRole.RISK.value, ["risk_report", "policy_limits"])
        allow(AgentRole.COMPLIANCE.value, ["policy_limits", "surveillance_cases"])
        allow(AgentRole.EXECUTION.value, ["route_estimate", "broker_capabilities"])

    # -- helpers used by tools -----------------------------------------------------------

    @staticmethod
    def _strategy_summary(kind: str, record: Dict[str, Any]) -> Dict[str, Any]:
        result = record["result"]
        results = result.get("results", {})
        if kind == "ftse100_backtest":
            net = _pick(results, "out_of_sample", "net", "metrics", default={})
            metrics = {"out_of_sample_net_return": net.get("total_return"), "sharpe": net.get("sharpe_ratio",
                                                                                             net.get("sharpe")),
                       "max_drawdown": net.get("max_drawdown"),
                       "benchmark_return": _pick(results, "out_of_sample", "benchmark", "metrics", "total_return"),
                       "out_of_sample_costs_gbp": _pick(results, "out_of_sample", "net", "costs_gbp")}
            period = f"{result.get('test_start')}..{result.get('test_end')}"
        elif kind == "ftse250_pairs":
            oos = results.get("out_of_sample", {})
            metrics = {"net_pnl_gbp": oos.get("net_pnl_gbp"), "gross_pnl_gbp": oos.get("gross_pnl_gbp"),
                       "transaction_costs_gbp": oos.get("transaction_costs_gbp"),
                       "borrow_costs_gbp": oos.get("borrow_costs_gbp"), "sharpe": oos.get("sharpe"),
                       "trades": oos.get("trades") if not isinstance(oos.get("trades"), list) else None,
                       "selected_pairs": _pick(results, "selection", "selected_pairs")}
            period = f"{result.get('test_start')}..{result.get('test_end')}"
        elif kind == "gbp_fx_strategy":
            perf = results.get("performance", {})
            metrics = {"total_return": perf.get("total_return"), "sharpe": perf.get("sharpe_ratio",
                                                                                   perf.get("sharpe")),
                       "max_drawdown": perf.get("max_drawdown"), "costs_gbp": results.get("costs_gbp"),
                       "walk_forward_oos_return": _pick(results, "walk_forward", "stitched", "total_return")}
            period = f"{result.get('test_start')}..{result.get('test_end')}"
        else:
            comparisons = _pick(result, "results", "comparisons", default=[])
            metrics = {"comparisons": comparisons[:6] if isinstance(comparisons, list) else comparisons,
                       "disclaimer": result.get("disclaimer")}
            period = str(result.get("fixture_clock"))
        return {
            "run_id": record["run_id"], "kind": kind, "strategy": result.get("strategy", kind),
            "project": str(record["project"]), "fingerprint": result.get("fingerprint", record["result_hash"]),
            "test_period": period, "net_metrics": metrics, "cost_model": result.get("cost_model", {}),
            "limitations": list(result.get("limitations", []))[:4],
        }

    def _rebalance(self, ctx: RunContext) -> Dict[str, Any]:
        """Constrained allocation from the sibling portfolio agent on the ledger snapshot."""
        p = self.platform
        mandate = ctx.scenario.get("mandate", {})
        risk_model = ctx.scenario.get("risk_model")
        if not mandate or not risk_model:
            return {"status": "ABSTAINED", "reason": "no mandate constraints or risk-model assumptions supplied"}
        with p.db.transaction() as conn:
            snapshot = p.ledger.snapshot(conn, portfolio_id=ctx.portfolio_id, account_id=ctx.account_id,
                                         market=p.market)
        if not snapshot.complete or snapshot.nav_base is None:
            return {"status": "ABSTAINED", "reason": "portfolio valuation incomplete",
                    "missing_inputs": snapshot.missing_inputs}
        nav = snapshot.nav_base
        holdings: List[Dict[str, Any]] = []
        weights: Dict[str, Decimal] = {}
        for position in snapshot.positions:
            instrument = p.market.instrument(position.instrument_id)
            quote = p.market.quote(position.instrument_id)
            holdings.append({"instrument_id": position.instrument_id, "asset_class": instrument.asset_class.value,
                             "quantity": position.quantity, "price": quote.mid, "quote_unit": instrument.quote_unit,
                             "price_time": quote.as_of, "multiplier": instrument.multiplier,
                             "uk_stamp_duty": instrument.settlement_currency == "GBP"
                             and instrument.asset_class.value == "EQUITY"})
            weights[position.instrument_id] = ((position.market_value_base or ZERO) / nav).quantize(Decimal("0.0001"))
        cash_gbp = ZERO
        for balance in snapshot.cash:
            if balance.currency == "GBP":
                cash_gbp = balance.amount
                continue
            line = f"{balance.currency}_CASH"
            holdings.append({"instrument_id": line, "asset_class": "CASH", "quantity": balance.amount,
                             "price": Decimal("1"), "quote_unit": balance.currency,
                             "price_time": p.market.snapshot.as_of})
            weights[line] = ((balance.amount_base or ZERO) / nav).quantize(Decimal("0.0001"))
        for instrument_id, weight in mandate.get("target_weight_overrides", {}).items():
            weights[instrument_id] = Decimal(str(weight))
        weights["GBP_CASH"] = Decimal("1") - sum(weights.values(), ZERO)
        result = self._adapter("PortfolioProposalService").propose_rebalance(
            holdings, cash_gbp, dict(mandate["constraints"]), ctx.as_of,
            risk_model={"model_id": risk_model["model_id"], "volatilities": dict(risk_model["volatilities"])},
            fx_rates=p.market.fx_rates(), target_weights=weights, portfolio_id=ctx.portfolio_id,
            correlation_id=ctx.correlation_id)
        ev = ctx.record(
            f"sibling://ai-portfolio-management-agent/propose_rebalance?{result['provenance']['inputs_hash'][:16]}",
            [f"allocation status {result['status']} with {len(result['proposed_trades'])} proposed trades"],
            {"status": result["status"], "reason_codes": result["reason_codes"], "nav_gbp": result["nav_gbp"],
             "proposed_trades": [{k: t[k] for k in ("instrument_id", "side", "quantity", "notional_gbp")}
                                 for t in result["proposed_trades"]],
             "inputs_hash": result["provenance"]["inputs_hash"],
             "estimated_costs": result["estimated_costs"]},
            limitations=["target weights and volatilities are scenario assumptions",
                         "the optimiser proposes; it never executes"], kind="interpretation")
        return {"status": result["status"], "reason_codes": result["reason_codes"], "nav_gbp": result["nav_gbp"],
                "portfolio_snapshot_id": snapshot.snapshot_id,
                "baseline_allocation": result["baseline_allocation"],
                "proposed_allocation": result["proposed_allocation"], "proposed_trades": result["proposed_trades"],
                "constraint_checks": result["constraint_checks"], "estimated_costs": result["estimated_costs"],
                "risk": result["risk"], "notes": result["notes"], "provenance": result["provenance"],
                "missing_data": result["missing_data"], "evidence_id": ev,
                "round_lot": mandate.get("execution_round_lot", "1")}

    # -- running the team ----------------------------------------------------------------

    def context(self, role: AgentRole, run: AgentRun, scenario: Dict[str, Any]) -> RunContext:
        principal: Principal = self.platform.principal(AGENT_USER)
        max_calls, deadline = ROLE_BUDGETS[role.value]
        return RunContext(principal=principal, account_id=run.account_id, portfolio_id=run.portfolio_id,
                          role=role.value, budget=ToolBudget(max_calls=max_calls, deadline_seconds=deadline),
                          correlation_id=run.correlation_id, as_of=run.as_of, scenario=scenario,
                          evidence=run.evidence, excluded_evidence=run.excluded_evidence)

    def _call(self, ctx: RunContext, run: AgentRun, tool: str, arguments: Optional[Dict[str, Any]] = None,
              missing: Optional[List[str]] = None) -> Optional[Any]:
        """Call a tool; a failure is recorded and returned as ``None`` (bounded failure, no fabrication)."""
        try:
            return self.registry.call(ctx, tool, arguments)
        except PlatformError as exc:
            run.errors.append({"role": ctx.role, "tool": tool, "code": exc.code, "message": exc.message[:300]})
            if missing is not None:
                missing.append(f"{tool}: {exc.code}")
            return None
        except Exception as exc:  # a sibling crash is a bounded tool failure, never an unhandled agent error
            run.errors.append({"role": ctx.role, "tool": tool, "code": "INTEGRATION_ERROR",
                               "message": exc.__class__.__name__})
            if ctx.calls:
                ctx.calls[-1].update(outcome="ERROR", error_code="INTEGRATION_ERROR")
            if missing is not None:
                missing.append(f"{tool}: INTEGRATION_ERROR")
            return None
        finally:
            if ctx.calls:
                run.tool_calls.append(dict(ctx.calls[-1]))

    def plan(self, request: str) -> ResearchPlan:
        text = request.lower()
        hits = {topic for topic, words in KEYWORDS.items() if any(word in text for word in words)}
        asset_classes = sorted(hits & {"equity", "gilt", "fx", "derivatives"})
        if not hits:
            return ResearchPlan(role=AgentRole.SUPERVISOR, request_summary=request[:600], steps=[],
                                asset_classes=[], max_tool_calls=1, abstained=True,
                                abstain_reason="the request does not name a research, portfolio or order task "
                                               "this platform supports; human clarification is needed")
        steps = [PlanStep(role=AgentRole.MARKET_INTELLIGENCE, objective="establish the dated market context",
                          tools=self.registry.allowed(AgentRole.MARKET_INTELLIGENCE.value))]
        if "equity" in hits or "research" in hits:
            steps.append(PlanStep(role=AgentRole.INVESTMENT_RESEARCH,
                                  objective="point-in-time cited research on the subject holding",
                                  tools=["research_brief"]))
        if "research" in hits or "equity" in hits or "fx" in hits:
            steps.append(PlanStep(role=AgentRole.QUANT_RESEARCH,
                                  objective="compare cost-aware candidate strategies on held-out data",
                                  tools=["quant_research"]))
        if "derivatives" in hits:
            steps.append(PlanStep(role=AgentRole.DERIVATIVES, objective="option and metals exposure analytics",
                                  tools=["option_analytics", "metals_carry"]))
        if "gilt" in hits:
            steps.append(PlanStep(role=AgentRole.FIXED_INCOME, objective="gilt value, DV01 and curve stress",
                                  tools=["gilt_analytics", "gilt_price"]))
        if "rebalance" in hits:
            steps.append(PlanStep(role=AgentRole.PORTFOLIO_MANAGER,
                                  objective="constrained allocation candidates from the ledger snapshot",
                                  tools=["portfolio_snapshot", "rebalance_candidates"]))
            steps.append(PlanStep(role=AgentRole.RISK, objective="risk and limit headroom on the current book",
                                  tools=["risk_report", "policy_limits"]))
            steps.append(PlanStep(role=AgentRole.EXECUTION,
                                  objective="prepare order terms and a bounded routing envelope (proposal only)",
                                  tools=["route_estimate"]))
            steps.append(PlanStep(role=AgentRole.COMPLIANCE,
                                  objective="explain the deterministic policy decision (advisory)",
                                  tools=["policy_limits"]))
        return ResearchPlan(
            role=AgentRole.SUPERVISOR, request_summary=request[:600], steps=steps, asset_classes=asset_classes,
            max_tool_calls=sum(ROLE_BUDGETS[s.role.value][0] for s in steps),
            assumptions=["deterministic keyword planner; no model was used to interpret the request"])

    def run(self, *, request: str, account_id: str, portfolio_id: str, scenario: Dict[str, Any],
            correlation_id: str, as_of: datetime, provider: Optional[ModelProvider] = None) -> AgentRun:
        run = AgentRun(request=request, account_id=account_id, portfolio_id=portfolio_id,
                       correlation_id=correlation_id, as_of=as_of)
        runner = AgentRunner(provider or self.platform.provider)
        known = frozenset(self.platform.market.instruments)

        def validation() -> ValidationContext:
            capabilities = self.platform.registry.by_capability("BrokerGateway").list_capabilities()
            venues = set(self.platform.registry.by_capability("SmartRouterAdapter").venue_reference()["venues"])
            return ValidationContext(known_instruments=known, evidence_ids=frozenset(run.evidence),
                                     allowed_brokers=frozenset(c.broker_id for c in capabilities),
                                     allowed_venues=frozenset(venues))

        def step(role: AgentRole, output_type: str, builder: Callable[[RunContext], AgentOutput]) -> AgentOutput:
            ctx = self.context(role, run, scenario)
            holder: Dict[str, AgentOutput] = {}

            def deterministic() -> AgentOutput:
                if "out" not in holder:
                    holder["out"] = builder(ctx)
                return holder["out"]

            # Tools always run deterministically first so evidence exists before any model suggestion is checked.
            deterministic()
            output = runner.run(role=role, output_type=output_type, deterministic=deterministic,
                                model_context={"request": request, "role": role.value,
                                               "evidence_ids": sorted(run.evidence)},
                                validation=validation())
            run.outputs[output_type] = output
            return output

        plan = step(AgentRole.SUPERVISOR, "ResearchPlan", lambda ctx: self.plan(request))
        assert isinstance(plan, ResearchPlan)
        run.plan = plan
        planned = {s.role for s in plan.steps}
        if not plan.abstained:
            builders = [
                (AgentRole.MARKET_INTELLIGENCE, "MarketBrief", lambda ctx: self._market_brief(ctx, run)),
                (AgentRole.INVESTMENT_RESEARCH, "ResearchBrief", lambda ctx: self._research_brief(ctx, run)),
                (AgentRole.QUANT_RESEARCH, "StrategyComparison", lambda ctx: self._strategies(ctx, run)),
                (AgentRole.DERIVATIVES, "DerivativesAnalysis", lambda ctx: self._derivatives(ctx, run)),
                (AgentRole.FIXED_INCOME, "FixedIncomeAnalysis", lambda ctx: self._fixed_income(ctx, run)),
                (AgentRole.PORTFOLIO_MANAGER, "RebalanceProposal", lambda ctx: self._rebalance_proposal(ctx, run)),
                (AgentRole.RISK, "RiskExplanation", lambda ctx: self._risk(ctx, run)),
                (AgentRole.EXECUTION, "ExecutionPlan", lambda ctx: self._execution_plan(ctx, run)),
            ]
            for role, output_type, builder in builders:
                if role in planned:
                    step(role, output_type, builder)
        run.records = [record.to_dict() for record in runner.records]
        return run

    # -- role implementations ---------------------------------------------------------------

    def _market_brief(self, ctx: RunContext, run: AgentRun) -> MarketBrief:
        missing: List[str] = []
        snapshot = self._call(ctx, run, "market_snapshot", None, missing) or {}
        scan = self._call(ctx, run, "equity_scan", None, missing) or {}
        capabilities = self._call(ctx, run, "broker_capabilities", None, missing) or {}
        mcp = ctx.scenario.get("mcp_research", {})
        broker_research: List[Dict[str, Any]] = []
        calls = [
            ("ibkr_security_research", {"symbols": mcp.get("ibkr_symbols")} if mcp.get("ibkr_symbols") else None),
            ("t212_instrument_research", {"query": mcp.get("t212_query")} if mcp.get("t212_query") else None),
            ("ig_market_research", {"epic": mcp.get("ig_epic")} if mcp.get("ig_epic") else None),
            ("saxo_quote", mcp.get("saxo")),
            ("oanda_fx_prices", {"instruments": mcp.get("oanda_instruments")}
             if mcp.get("oanda_instruments") else None),
        ]
        for tool, arguments in calls:
            if arguments is None:
                continue
            result = self._call(ctx, run, tool, arguments, missing)
            if result is not None:
                broker_research.append({"tool": tool, **result})
        evidence_ids = [e for e in [snapshot.get("evidence_id"), scan.get("evidence_id"),
                                    capabilities.get("evidence_id")] if e]
        for item in broker_research:
            evidence_ids.extend(e["evidence_id"] for e in item.get("evidence", []))
        quotes = snapshot.get("quotes", [])
        stale = [q["instrument_id"] for q in quotes if q.get("quality") not in ("OK", "INDICATIVE")]
        return MarketBrief(
            role=AgentRole.MARKET_INTELLIGENCE, snapshot_id=str(snapshot.get("snapshot_id", "unavailable")),
            as_of=str(snapshot.get("as_of", utc_iso(run.as_of))), quotes=quotes,
            scanner_alerts=scan.get("alert_sample", []), stale_or_missing=stale, broker_research=broker_research,
            evidence_ids=sorted(set(evidence_ids)),
            observed=[f"{len(quotes)} portfolio/executable quotes in snapshot {snapshot.get('snapshot_id')}",
                      f"scanner screen dated {scan.get('screen_as_of')} with counts {scan.get('counts')}",
                      f"{len(capabilities.get('brokers', []))} simulated broker families available"],
            interpretations=["scanner and broker research are dated context from sibling fixtures, not live signals"],
            assumptions=["all prices are synthetic simulation inputs"],
            missing_inputs=missing, abstained=not quotes,
            abstain_reason=None if quotes else "no market snapshot was available")

    def _research_brief(self, ctx: RunContext, run: AgentRun) -> ResearchBrief:
        subject = _pick(ctx.scenario, "research", "subject_instrument_id")
        missing: List[str] = []
        if not subject:
            return ResearchBrief(role=AgentRole.INVESTMENT_RESEARCH, subject="unspecified", as_of=utc_iso(run.as_of),
                                 summary="", citations=[], abstained=True,
                                 abstain_reason="no research subject was specified")
        result = self._call(ctx, run, "research_brief", {"instrument_id": subject}, missing)
        if result is None:
            return ResearchBrief(role=AgentRole.INVESTMENT_RESEARCH, subject=subject, as_of=utc_iso(run.as_of),
                                 summary="", citations=[], missing_inputs=missing, abstained=True,
                                 abstain_reason="research service unavailable; no brief was fabricated")
        citations = []
        for item in result["evidence"]:
            for claim in item["claims"] or [f"source {item['source_ref']} was retrieved"]:
                citations.append(Citation(evidence_id=item["evidence_id"], source_ref=item["source_ref"],
                                          claim=str(claim)[:400], available_at=item["availability_time"]))
        injection = result.get("injection", {})
        quarantined = [{"document_id": d} for d in injection.get("quarantined_document_ids", [])]
        if not citations:
            return ResearchBrief(
                role=AgentRole.INVESTMENT_RESEARCH, subject=subject, as_of=utc_iso(run.as_of), summary="",
                citations=[], quarantined_sources=quarantined, missing_inputs=missing + ["no usable evidence"],
                abstained=True,
                abstain_reason="no point-in-time evidence survived screening; nothing is asserted about the subject")
        pit = result.get("point_in_time", {})
        return ResearchBrief(
            role=AgentRole.INVESTMENT_RESEARCH, subject=subject, as_of=utc_iso(run.as_of),
            summary=str(result.get("summary") or "Evidence retrieved; see citations.")[:1500],
            citations=citations[:20], quarantined_sources=quarantined,
            evidence_ids=sorted({c.evidence_id for c in citations}),
            observed=[f"{len(result['evidence'])} evidence items available at the scenario clock",
                      f"{pit.get('excluded_future_documents', 0)} later-dated document(s) excluded"],
            interpretations=["the brief summarises supplied synthetic documents; it is not investment research"],
            assumptions=["documents are synthetic text supplied by the scenario fixture"],
            missing_inputs=missing + list(result.get("limitations", []))[:3])

    def _strategies(self, ctx: RunContext, run: AgentRun) -> StrategyComparison:
        missing: List[str] = []
        results: List[StrategyResult] = []
        evidence_ids: List[str] = []
        execution_research = None
        for kind in QUANT_KINDS:
            summary = self._call(ctx, run, "quant_research", {"kind": kind}, missing)
            if summary is None:
                continue
            if summary.get("evidence_id"):
                evidence_ids.append(summary["evidence_id"])
            if kind == "eu_arbitrage_sensitivity":
                execution_research = {"run_id": summary["run_id"], "net_metrics": summary["net_metrics"],
                                      "note": "execution research comparison; simulated spreads are not "
                                              "executable profit"}
                continue
            results.append(StrategyResult(
                run_id=summary["run_id"], strategy=str(summary["strategy"]), project=summary["project"],
                fingerprint=str(summary["fingerprint"]), test_period=summary["test_period"],
                net_metrics=summary["net_metrics"], cost_model=summary["cost_model"],
                limitations=summary["limitations"]))
        if not results:
            return StrategyComparison(role=AgentRole.QUANT_RESEARCH, results=[], comparison_note="",
                                      missing_inputs=missing, abstained=True,
                                      abstain_reason="no research run completed")
        return StrategyComparison(
            role=AgentRole.QUANT_RESEARCH, results=results, execution_research=execution_research,
            comparison_note="Net-of-cost, held-out results on each sibling's own synthetic fixture and date range. "
                            "The runs use different universes and periods, so they are reported side by side, "
                            "not ranked.",
            evidence_ids=evidence_ids,
            observed=[f"{r.strategy}: {r.net_metrics}"[:300] for r in results],
            interpretations=["no strategy is recommended; synthetic backtests are not evidence of future returns"],
            assumptions=["cost models are the sibling engines' illustrative UK cost assumptions"],
            missing_inputs=missing)

    def _derivatives(self, ctx: RunContext, run: AgentRun) -> DerivativesAnalysis:
        missing: List[str] = []
        options, metals, evidence_ids = [], [], []
        option = self._call(ctx, run, "option_analytics", None, missing)
        if option:
            price = option["result"]["model_price"]
            options.append({"instrument_id": option["result"]["instrument_id"],
                            "model_unit_price": price.get("unit_price_rounded"),
                            "contract_value_gbp": price.get("contract_value"), "model": price.get("model"),
                            "greeks": price.get("greeks"),
                            "tradable": price.get("tradable"),
                            "parity_holds": _pick(option, "result", "parity", "parity_holds"),
                            "fixture_quote_mid": option["result"]["fixture_quote_mid"]})
            evidence_ids.append(option["evidence_id"])
        metal = self._call(ctx, run, "metals_carry", None, missing)
        if metal:
            forward = metal["result"]["forward"]
            metals.append({"instrument_id": "MTL.CU-3M", "forward_mark_usd_per_tonne": forward.get("forward_mark"),
                           "net_lots": forward.get("net_lots"), "notional_usd": forward.get("notional_usd"),
                           "unrealised_pnl_usd": forward.get("unrealised_pnl_usd"),
                           "carry": forward.get("carry"), "margin": forward.get("margin"),
                           "contract_multiplier": forward.get("contract_multiplier"),
                           "valuation_date": forward.get("valuation_date"),
                           "prompt_date": forward.get("prompt_date")})
            evidence_ids.append(metal["evidence_id"])
        if not options and not metals:
            return DerivativesAnalysis(role=AgentRole.DERIVATIVES, missing_inputs=missing, abstained=True,
                                       abstain_reason="no derivatives analytics completed")
        return DerivativesAnalysis(
            role=AgentRole.DERIVATIVES, options=options, metals=metals, evidence_ids=[e for e in evidence_ids if e],
            model_constraints=["European exercise, flat volatility and rate; model prices are not tradable quotes",
                               "metals use the sibling's synthetic contract, curve and flat margin model",
                               "derivatives are analytics-only overlays: not in the ledger, not in allocation "
                               "percentages, not executable in this release"],
            observed=[f"{len(options)} option and {len(metals)} metal exposure(s) analysed"],
            assumptions=["volatility, rate and dividend inputs are illustrative"], missing_inputs=missing)

    def _fixed_income(self, ctx: RunContext, run: AgentRun) -> FixedIncomeAnalysis:
        missing: List[str] = []
        analytics = self._call(ctx, run, "gilt_analytics", None, missing)
        unsupported: List[Dict[str, Any]] = []
        try:
            self.registry.call(ctx, "gilt_price", {"isin": INDEX_LINKED_ISIN})
        except PlatformError as exc:
            unsupported.append({"isin": INDEX_LINKED_ISIN, "code": exc.code, "message": exc.message[:200]})
        finally:
            run.tool_calls.append(dict(ctx.calls[-1]))
        if analytics is None:
            return FixedIncomeAnalysis(role=AgentRole.FIXED_INCOME, unsupported=unsupported, missing_inputs=missing,
                                       abstained=True, abstain_reason="gilt analytics unavailable")
        portfolio = analytics["result"]["portfolio"]
        positions = portfolio.get("positions", [])
        return FixedIncomeAnalysis(
            role=AgentRole.FIXED_INCOME,
            gilts=[{k: row.get(k) for k in ("position_id", "isin", "short_name", "nominal", "clean_price",
                                            "dirty_price", "accrued_interest", "dirty_value", "dv01",
                                            "yield_to_maturity", "modified_duration", "settlement_date")
                    if k in row} for row in positions],
            portfolio_dv01_gbp=str(portfolio.get("total_dv01", "")),
            curve_shocks=[{k: shock.get(k) for k in ("scenario", "shift_bp", "pnl", "base_dirty_value",
                                                     "stressed_dirty_value", "method") if k in shock}
                          for shock in analytics["result"]["curve_shocks"]],
            unsupported=unsupported, evidence_ids=[analytics["evidence_id"]] if analytics.get("evidence_id") else [],
            observed=[f"gilt ladder overlay of {len(positions)} conventional gilts priced by the sibling engine"],
            interpretations=["the ladder is an analysed overlay, not a ledger holding"],
            assumptions=["Act/Act ICMA, T+1 settlement and the sibling's synthetic curve"],
            missing_inputs=missing)

    def _rebalance_proposal(self, ctx: RunContext, run: AgentRun) -> RebalanceProposal:
        missing: List[str] = []
        snapshot = self._call(ctx, run, "portfolio_snapshot", None, missing)
        candidates = self._call(ctx, run, "rebalance_candidates", None, missing)
        if snapshot is None or candidates is None or candidates.get("status") in (None, "ABSTAINED", "BLOCKED"):
            reason = (candidates or {}).get("reason") or (candidates or {}).get("reason_codes") or missing
            return RebalanceProposal(
                role=AgentRole.PORTFOLIO_MANAGER, portfolio_id=run.portfolio_id,
                portfolio_snapshot_id=str((snapshot or {}).get("snapshot_id", "unavailable")), baseline={},
                proposed={}, candidate_trades=[], missing_inputs=missing, abstained=True,
                abstain_reason=f"no allocation could be proposed: {reason}")
        round_lot = Decimal(str(candidates.get("round_lot", "1")))
        trades: List[CandidateTrade] = []
        skipped: List[str] = []
        for trade in candidates["proposed_trades"]:
            instrument_id = trade["instrument_id"]
            if instrument_id not in self.platform.market.instruments:
                skipped.append(f"{instrument_id}: not an instrument (cash line)")
                continue
            quantity = (Decimal(str(trade["quantity"])) / round_lot).to_integral_value(rounding=ROUND_FLOOR) * round_lot
            if quantity <= 0:
                skipped.append(f"{instrument_id}: below one round lot of {round_lot}")
                continue
            trades.append(CandidateTrade(
                instrument_id=instrument_id, side=Side(trade["side"]), quantity=quantity,
                rationale=f"optimiser target weight {trade.get('target_weight')} vs current "
                          f"{trade.get('current_weight')}; rounded down to lots of {round_lot}"))
        return RebalanceProposal(
            role=AgentRole.PORTFOLIO_MANAGER, portfolio_id=run.portfolio_id,
            portfolio_snapshot_id=str(snapshot["snapshot_id"]),
            baseline={"allocation": candidates["baseline_allocation"], "risk": candidates["risk"].get("before")},
            proposed={"allocation": candidates["proposed_allocation"], "risk": candidates["risk"].get("after"),
                      "status": candidates["status"], "reason_codes": candidates["reason_codes"]},
            candidate_trades=trades,
            constraints_checked=candidates["constraint_checks"]["after"].get("checks", [])[:40],
            estimated_costs_gbp=str(candidates["estimated_costs"].get("total_gbp")),
            provenance=candidates["provenance"],
            evidence_ids=[e for e in [snapshot.get("evidence_id"), candidates.get("evidence_id")] if e],
            observed=[f"ledger NAV {snapshot.get('nav_base')} GBP; optimiser status {candidates['status']}",
                      f"constraints violated before: {candidates['constraint_checks']['before'].get('violations')}"],
            interpretations=["candidates come from the sibling optimiser under the scenario mandate; "
                             "they are proposals, not recommendations"],
            assumptions=["target weights and volatilities are scenario assumptions"] + skipped,
            missing_inputs=missing + list(candidates.get("missing_data", []))[:5],
            abstained=not trades,
            abstain_reason=None if trades else "the optimiser proposed no trade of at least one round lot")

    def _risk(self, ctx: RunContext, run: AgentRun) -> RiskExplanation:
        missing: List[str] = []
        report = self._call(ctx, run, "risk_report", None, missing)
        limits = self._call(ctx, run, "policy_limits", None, missing) or {}
        if report is None:
            return RiskExplanation(role=AgentRole.RISK, missing_inputs=missing, abstained=True,
                                   abstain_reason="risk engine could not evaluate the portfolio; missing inputs "
                                                  "block dependent orders")
        single = report["concentration"].get("single_name", [])
        cap = Decimal(str(_pick(limits, "portfolio_limits", "max_single_name_weight_pct", default="0")))
        headroom = [{"instrument_id": row["instrument_id"], "weight_pct": round(float(row["pct_nav"]) * 100, 4),
                     "limit_pct": str(cap)} for row in single[:5]]
        return RiskExplanation(
            role=AgentRole.RISK, risk_report_id=report.get("report_id"), complete=bool(report.get("complete")),
            headline={"nav_base": _pick(report, "exposures", "nav_base"), "var_base": report.get("var_base"),
                      "confidence": report.get("confidence"), "horizon_days": report.get("horizon_days"),
                      "gross_leverage": _pick(report, "exposures", "gross_leverage"),
                      "non_base_net_pct_nav": _pick(report, "exposures", "non_base_net_pct_nav")},
            scenario_notes=[f"{s.get('name')}: {s.get('pnl_base')} GBP" for s in report.get("scenarios", [])],
            limit_headroom=headroom, evidence_ids=[report["evidence_id"]] if report.get("evidence_id") else [],
            observed=[f"risk report complete={report.get('complete')}; VaR {report.get('var_base')} GBP"],
            interpretations=["historical-simulation VaR on the sibling's synthetic return history; "
                             "it understates risk outside that history"],
            assumptions=list(report.get("assumptions", []))[:3],
            missing_inputs=missing + list(report.get("missing_inputs", [])))

    def _execution_plan(self, ctx: RunContext, run: AgentRun) -> ExecutionPlan:
        proposal = run.outputs.get("RebalanceProposal")
        if not isinstance(proposal, RebalanceProposal) or proposal.abstained or not proposal.candidate_trades:
            return ExecutionPlan(role=AgentRole.EXECUTION, abstained=True,
                                 abstain_reason="no candidate trade to prepare")
        with self.platform.db.transaction() as conn:
            policy = self.platform.policy_store.active(conn)["policy"]
        executable: List[CandidateTrade] = []
        deferred: List[CandidateTrade] = []
        for trade in proposal.candidate_trades:
            instrument = self.platform.market.instrument(trade.instrument_id)
            ok = (instrument.asset_class.value in policy["execution"]["allowed_asset_classes"]
                  and instrument.settlement_currency in policy["execution"]["allowed_settlement_currencies"])
            (executable if ok else deferred).append(trade)
        if not executable:
            return ExecutionPlan(role=AgentRole.EXECUTION, abstained=True,
                                 abstain_reason="no candidate is executable under the execution policy",
                                 assumptions=[f"deferred: {t.instrument_id}" for t in deferred])
        missing: List[str] = []
        estimates = []
        for trade in executable:
            estimate = self._call(ctx, run, "route_estimate", {"instrument_id": trade.instrument_id,
                                                              "side": trade.side.value,
                                                              "quantity": str(trade.quantity)}, missing)
            if estimate is not None:
                estimates.append((trade, estimate))
        if not estimates:
            return ExecutionPlan(role=AgentRole.EXECUTION, missing_inputs=missing, abstained=True,
                                 abstain_reason="no route estimate was available")
        # One order per approval: prepare the largest-notional executable candidate.
        trade, estimate = max(estimates, key=lambda pair: (Decimal(str(pair[1]["notional_gbp"])),
                                                           pair[0].instrument_id))
        chosen = estimate["estimate"]
        costs = Decimal(str(chosen.get("broker_fees", "0"))) + Decimal(str(chosen.get("venue_fees", "0")))
        others = [t.instrument_id for t, _ in estimates if t is not trade] + [t.instrument_id for t in deferred]
        return ExecutionPlan(
            role=AgentRole.EXECUTION,
            trade=trade.model_copy(update={"limit_price": Decimal(str(estimate["limit_price"]))}),
            route_candidates=chosen.get("route_candidates", []), chosen_venue=chosen.get("venue_id"),
            chosen_broker=chosen.get("broker_id"), eligible_venues=estimate["eligible_venues"],
            eligible_brokers=estimate["eligible_brokers"], estimated_cost_gbp=str(costs),
            evidence_ids=[estimate["evidence_id"]] if estimate.get("evidence_id") else [],
            observed=[f"router estimate prefers {chosen.get('venue_id')} via {chosen.get('broker_id')}",
                      f"estimated explicit costs {costs} GBP on notional {estimate['notional_gbp']} GBP"],
            interpretations=["one order is prepared per approval: the largest-notional executable candidate",
                             f"candidates not prepared in this proposal: {others or 'none'}"],
            assumptions=["limit set a few ticks through the touch so the router's all-in price fits",
                         "the final route is chosen at submission inside the approved envelope"],
            missing_inputs=missing)

    # -- compliance explanation (after the deterministic decision exists) ---------------------

    def explain_compliance(self, proposal: OrderProposal, decision: PolicyDecision, *, now: datetime,
                           question: Optional[str] = None) -> ComplianceExplanation:
        """Advisory explanation of a policy decision via the sibling compliance agent.

        The authoritative result is copied from ``decision`` and cannot be changed here.
        """
        p = self.platform
        base = dict(role=AgentRole.COMPLIANCE, decision_id=decision.decision_id,
                    authoritative_result=decision.result.value)
        failing = [f for f in decision.findings if not f.passed]
        plain = (f"The deterministic policy gate returned {decision.result.value} after evaluating "
                 f"{len(decision.findings)} rules under policy {decision.policy_version}."
                 + (" Failing rules: " + "; ".join(f"{f.rule_id} ({f.reason_code})" for f in failing[:8])
                    if failing else " Every rule passed."))
        try:
            with p.db.transaction() as conn:
                policy = p.policy_store.active(conn)["policy"]
                exposure = p.policy.exposure(conn, proposal.account_id, policy["pretrade_controls"])
            pretrade = policy["pretrade_controls"]
            strategy = pretrade["strategy"]
            instruments = {leg.instrument_id: p.market.instrument(leg.instrument_id) for leg in proposal.legs}
            quotes = {leg.instrument_id: p.market.quote(leg.instrument_id) for leg in proposal.legs}
            collar_bps = Decimal(str(pretrade.get("price_collar_pct", "5"))) * 100
            registry = {strategy["strategy_id"]: {
                "strategy_id": strategy["strategy_id"], "name": strategy["name"], "owner": strategy["owner"],
                "approval_status": strategy["status"], "approved_version": strategy["strategy_version"],
                "approved_by": strategy["approved_by"], "approved_at_utc": strategy["approved_utc"],
                "approval_expires_utc": "2027-11-02T07:30:00Z", "test_signoff_ref": strategy["test_evidence_ref"],
                "allowed_instruments": sorted(
                    p.market.instrument(i).venue_ids.get("XLON", i) for i in pretrade["allowed_instruments"]
                    if i not in pretrade.get("restricted_instruments", [])),
                "max_order_quantity": str(pretrade["max_order_quantity"]),
                "max_order_notional_gbp": str(pretrade["max_order_notional_gbp"]),
                "daily_notional_cap_gbp": str(pretrade["max_gross_notional_gbp"]),
                "price_collar_bps": str(collar_bps),
            }}
            reviews = p.registry.by_capability("ComplianceReviewService").review_proposal(
                proposal, decision, instruments=instruments, quotes=quotes, now=now,
                strategy_id=strategy["strategy_id"], strategy_version=strategy["strategy_version"],
                daily_notional_used_gbp=Decimal(exposure["book_gross_notional_gbp"]), strategy_registry=registry,
                explanation_request=question)
        except PlatformError as exc:
            return ComplianceExplanation(
                **base, explanation=plain,
                findings=[f.model_dump(mode="json") for f in failing],
                missing_inputs=[f"sibling compliance review unavailable: {exc.code}: {exc.message[:200]}"],
                interpretations=["explanation generated from the policy decision alone"])
        findings: List[Dict[str, Any]] = []
        themes: List[Dict[str, Any]] = []
        for review in reviews:
            body = review.to_dict()
            findings.extend(body.get("flagged_findings", []))
            themes.extend({"theme_id": t.get("theme_id"), "title": t.get("title"), "triggered": t.get("triggered")}
                          for t in body.get("fca_theme_evidence", []))
            if review.authoritative_result != decision.result:  # defensive: advisory can never differ
                raise PlatformError("compliance review altered the authoritative result")
        first = reviews[0].to_dict() if reviews else {}
        return ComplianceExplanation(
            **base,
            explanation=plain + " Advisory sibling view: " + str(first.get("explanation", ""))[:900],
            findings=[f.model_dump(mode="json") for f in failing] + findings[:20], themes=themes[:20],
            observed=[f"sibling advisory decision {first.get('sibling_decision')}; "
                      f"alignment {first.get('alignment')}"],
            interpretations=["the sibling compliance agent applies stricter illustrative thresholds than the "
                             "authoritative gate; its view is advisory and cannot change the decision",
                             "theme mapping is an educational aid, not a determination of regulatory compliance"],
            missing_inputs=list(first.get("missing_evidence", []))[:5])

    def summarise(self, run: AgentRun, *, workflow_id: str, state: str, proposal_id: Optional[str],
                  next_action: Optional[str], headline: str) -> WorkflowSummary:
        roles = [AgentRole(record["role"]) for record in run.records]
        return WorkflowSummary(
            role=AgentRole.SUPERVISOR, workflow_id=workflow_id, state=state, headline=headline[:500],
            proposal_id=proposal_id, next_human_action=next_action, roles_run=sorted(set(roles), key=lambda r: r.value),
            tool_calls=len(run.tool_calls), evidence_ids=sorted(run.evidence),
            missing_inputs=[f"{e['role']}/{e['tool']}: {e['code']}" for e in run.errors][:10])
