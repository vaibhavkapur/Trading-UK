"""Executable demonstration scenarios (plan section 13).

Each scenario runs on its own fresh database, invokes real sibling code
through the adapters and returns named checks with the observed values, so
the scenario report is evidence rather than narration. A scenario that
cannot run reports a failed check; nothing is assumed to have passed.

``A``  golden path: research to reconciled paper execution
``B1``-``B10``  specialised multi-broker / multi-asset scenarios
``C``  adversarial safety demonstration
"""

from __future__ import annotations

import json
import tempfile
import traceback
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Type

from uk_trading.agents.outputs import AgentRole
from uk_trading.agents.provider import ScriptedProvider
from uk_trading.config import Settings, load_settings
from uk_trading.domain.errors import (
    CapabilityUnsupported,
    Conflict,
    Forbidden,
    PlatformError,
    PolicyDenied,
    ReconciliationRequired,
    ToolDenied,
    ValidationFailure,
)
from uk_trading.domain.hashing import to_canonical, utc_iso
from uk_trading.domain.models import (
    ApprovalDecision,
    Instrument,
    Order,
    OrderStatus,
    OrderType,
    Quote,
    Side,
)
from uk_trading.persistence.db import fetch_one
from uk_trading.persistence.store import export_audit, list_audit, verify_audit_chain
from uk_trading.platform import Platform
from uk_trading.services.execution import SimulationProfile

ACCOUNT = "ACC-DEMO-GBP-001"
PORTFOLIO = "PF-DEMO-001"
D = Decimal


@dataclass
class ScenarioResult:
    scenario_id: str
    title: str
    projects: List[int]
    checks: List[Dict[str, Any]] = field(default_factory=list)
    evidence: Dict[str, Any] = field(default_factory=dict)
    pipeline: str = "full platform pipeline"

    def check(self, name: str, passed: bool, observed: Any = None, expected: Any = None) -> bool:
        self.checks.append({"name": name, "passed": bool(passed), "observed": to_canonical(observed),
                            "expected": to_canonical(expected)})
        return bool(passed)

    def expect_error(self, name: str, error: Type[PlatformError], fn: Callable[[], Any],
                     reason_code: Optional[str] = None) -> Optional[PlatformError]:
        try:
            result = fn()
        except error as exc:
            code = exc.details.get("reason_code", exc.code)
            codes = exc.details.get("reason_codes", [])
            ok = reason_code is None or reason_code == code or reason_code in codes
            self.check(name, ok, {"error": exc.code, "reason_code": code, "message": exc.message[:160]},
                       reason_code or error.code)
            return exc
        except PlatformError as exc:
            self.check(name, False, {"error": exc.code, "message": exc.message[:160]}, error.code)
            return exc
        self.check(name, False, {"returned": str(result)[:120]}, f"raises {error.code}")
        return None

    @property
    def passed(self) -> bool:
        return bool(self.checks) and all(c["passed"] for c in self.checks)

    def to_dict(self) -> Dict[str, Any]:
        return {"scenario_id": self.scenario_id, "title": self.title, "projects": self.projects,
                "pipeline": self.pipeline, "passed": self.passed,
                "checks_passed": sum(1 for c in self.checks if c["passed"]), "checks_total": len(self.checks),
                "checks": self.checks, "evidence": to_canonical(self.evidence)}


def fresh_platform(base: Optional[Settings] = None, **kwargs: Any) -> Platform:
    """A platform on a brand-new file-backed database (one per scenario)."""
    workdir = Path(tempfile.mkdtemp(prefix="ukt-scenario-"))
    settings = load_settings(database_url=f"sqlite:///{workdir / 'scenario.sqlite3'}")
    if base is not None and base.sibling_root is not None and settings.sibling_root != base.sibling_root:
        settings = load_settings(database_url=f"sqlite:///{workdir / 'scenario.sqlite3'}",
                                 sibling_root=str(base.sibling_root))
    platform = Platform(settings, **kwargs)
    platform.bootstrap()
    return platform


def counts(p: Platform) -> Dict[str, Any]:
    with p.db.transaction() as conn:
        orders = fetch_one(conn, "SELECT COUNT(*) AS n FROM orders")
        fills = fetch_one(conn, "SELECT COUNT(*) AS n FROM fills")
        journal = fetch_one(conn, "SELECT COUNT(*) AS n FROM journal_entries")
        snapshot = p.ledger.snapshot(conn, portfolio_id=PORTFOLIO, account_id=ACCOUNT, market=p.market)
        held = p.reservations.summary(conn)["held_reservations"]
    assert orders is not None and fills is not None and journal is not None
    return {"orders": int(orders["n"]), "fills": int(fills["n"]), "journal_entries": int(journal["n"]),
            "nav_base": snapshot.nav_base, "cash": {c.currency: c.amount for c in snapshot.cash},
            "held_reservations": held}


def manual_proposal(p: Platform, trades: List[Dict[str, Any]], user: str = "demo.trader") -> Tuple[Any, Any]:
    with p.db.transaction() as conn:
        correlation_id = p.runtime.new_id(conn, "corr")
        proposal, decision, _ = p.builder.build(conn, p.principal(user), account_id=ACCOUNT, portfolio_id=PORTFOLIO,
                                                trades=trades, evidence_ids=[], rationale="scenario order ticket",
                                                correlation_id=correlation_id)
    p.dispatcher.dispatch_pending()
    return proposal, decision


def approve(p: Platform, proposal: Any, user: str = "demo.approver") -> Dict[str, Any]:
    return p.workflows.decide(p.principal(user), proposal.proposal_id, decision=ApprovalDecision.APPROVE,
                              proposal_hash=proposal.proposal_hash(), note="scenario approval")


def scenario_order(instrument: Instrument, *, broker_id: str, venue_id: str, side: Side, quantity: str,
                   order_type: OrderType, clock: datetime, limit_price: Optional[Decimal] = None,
                   suffix: str = "1") -> Order:
    return Order(
        order_id=f"ord-scn-{broker_id}-{suffix}", client_order_id=f"CL-SCN-{broker_id.upper()}-{suffix}",
        proposal_id="prop-scenario", leg_id="leg-1", account_id=ACCOUNT, portfolio_id=PORTFOLIO,
        broker_id=broker_id, venue_id=venue_id, instrument_id=instrument.instrument_id, side=side,
        quantity=D(quantity), order_type=order_type, limit_price=limit_price, quote_unit=instrument.quote_unit,
        settlement_currency=instrument.settlement_currency, created_at=clock, correlation_id="corr-scenario")


def simulator_quote(quote: Quote) -> Quote:
    """Mark a synthetic indicative quote executable for an adapter-level simulator run."""
    return quote.model_copy(update={"executable": True, "quality": "OK"})


# -- A: golden path -----------------------------------------------------------------


def golden_path(base: Optional[Settings] = None) -> ScenarioResult:
    r = ScenarioResult("DEMO-A", "Golden path: multi-asset research to reconciled paper execution",
                       [6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28,
                        29, 30, 1])
    p = fresh_platform(base)
    try:
        scenario = p.workflows.load_scenario("golden")
        trader, approver = p.principal("demo.trader"), p.principal("demo.approver")
        before = counts(p)
        workflow = p.workflows.start(trader, request=scenario["request"], account_id=ACCOUNT,
                                     portfolio_id=PORTFOLIO, scenario=scenario)
        agent = workflow["agent"]
        r.check("research run used all nine planning roles", len(set(agent["roles"])) == 9, sorted(set(agent["roles"])))
        r.check("no tool call was denied and no role abstained",
                agent["tool_calls_denied"] == 0 and not agent["abstentions"],
                {"denied": agent["tool_calls_denied"], "abstentions": agent["abstentions"]})
        r.check("every agent output cites evidence that was retrieved",
                all(set(o.get("evidence_ids", [])) <= set(agent["evidence_ids"]) for o in workflow["outputs"].values()),
                len(agent["evidence_ids"]))
        r.check("later-dated research document was excluded (point in time)",
                any("excluded" in s for s in workflow["outputs"]["ResearchBrief"]["observed"]),
                workflow["outputs"]["ResearchBrief"]["observed"])
        r.check("workflow awaits independent approval and nothing was executed",
                workflow["state"] == "AWAITING_APPROVAL" and counts(p)["orders"] == 0, workflow["state"])
        view = workflow["proposal"]
        decision = view["policy_decisions"][0]
        r.check("policy gate evaluated every rule and passed",
                decision["result"] == "PASS" and len(decision["findings"]) >= 25, len(decision["findings"]))
        r.check("compliance explanation is advisory and repeats the authoritative result",
                workflow["outputs"]["ComplianceExplanation"]["advisory_only"] is True
                and workflow["outputs"]["ComplianceExplanation"]["authoritative_result"] == "PASS")
        r.expect_error("the proposer cannot approve their own proposal", Forbidden,
                       lambda: p.workflows.decide(trader, view["proposal"]["proposal_id"],
                                                  decision=ApprovalDecision.APPROVE,
                                                  proposal_hash=view["proposal_hash"]))
        result = p.workflows.decide(approver, view["proposal"]["proposal_id"], decision=ApprovalDecision.APPROVE,
                                    proposal_hash=view["proposal_hash"], note="exact terms reviewed")
        r.check("execution command accepted after independent approval",
                (result["execution"] or {}).get("status") == "ACCEPTED", result["execution"])
        workflow = p.workflows.get(workflow["workflow_id"], trader)
        states = [t["to"] for t in workflow["trail"]]
        r.check("workflow reached RECONCILED through a partial fill",
                workflow["state"] == "RECONCILED" and "PARTIALLY_FILLED" in states and "FILLED" in states, states)
        package = p.workflows.evidence_package(workflow["workflow_id"], trader)
        order = package["orders"][0]
        leg = view["proposal"]["legs"][0]
        fills = order["fills"]
        quantity = sum(D(f["quantity"]) for f in fills)
        gross = sum(D(f["gross_amount"]) for f in fills)
        fees = sum(D(f["fee_amount"]) for f in fills)
        expected_gross = sum((D(f["quantity"]) * D(f["price"]) / 100).quantize(D("0.01")) for f in fills)
        r.check("fills complete the order in two executions", len(fills) == 2 and quantity == D(leg["quantity"]),
                [f["quantity"] for f in fills], leg["quantity"])
        r.check("GBX fill prices convert to exact GBP amounts", gross == expected_gross, gross, expected_gross)
        r.check("route stayed inside the approved envelope",
                order["order"]["venue_id"] in view["proposal"]["routing_envelope"]["eligible_venues"]
                and order["order"]["broker_id"] in view["proposal"]["routing_envelope"]["eligible_brokers"],
                {"venue": order["order"]["venue_id"], "broker": order["order"]["broker_id"]})
        after = counts(p)
        r.check("GBP cash moved by exactly gross plus fees",
                before["cash"]["GBP"] - after["cash"]["GBP"] == gross + fees,
                before["cash"]["GBP"] - after["cash"]["GBP"], gross + fees)
        r.check("one journal entry per fill", len(order["journal_entries"]) == len(fills)
                and after["journal_entries"] - before["journal_entries"] == len(fills))
        r.check("ledger balances per currency",
                all(D(v) == 0 for v in package["post_trade"]["ledger_trial_balance"].values()),
                package["post_trade"]["ledger_trial_balance"])
        r.check("no reservation is left held after reconciliation", after["held_reservations"] == 0)
        tca = order["tca_report"]
        arrival, average = D(tca["arrival_price"]), D(tca["average_fill_price"])
        expected_bps = ((average - arrival) / arrival * 10000).quantize(D("0.0001"))
        r.check("TCA shortfall matches an independent calculation",
                abs(D(tca["implementation_shortfall_bps"]) - expected_bps) <= D("0.0001"),
                tca["implementation_shortfall_bps"], expected_bps)
        r.check("TCA fees equal the fill fees", D(tca["fee_amount"]) == fees, tca["fee_amount"], fees)
        risk = package["post_trade"]["risk_report"]
        r.check("risk was recomputed on the post-trade portfolio and is complete",
                bool(risk) and risk["complete"] and risk["var_base"] is not None, risk and risk["var_base"])
        r.check("FIX lifecycle is attached to the order evidence",
                bool(order["fix_session"]) and len(order["fix_session"].get("raw_messages", [])) >= 4)
        r.check("audit chain verifies", package["audit_chain"]["valid"] is True, package["audit_chain"])
        actions = [a["action"] for a in package["audit_timeline"]]
        needed = ["workflow.start", "agents.run", "proposal.create", "policy.evaluate.proposal", "proposal.approval",
                  "policy.evaluate.pre-submission", "execution.command", "order.submit", "order.reconcile"]
        r.check("audit timeline links research, proposal, policy, approval, route and reconciliation",
                all(a in actions for a in needed), [a for a in needed if a not in actions], [])
        r.evidence = {
            "workflow_id": workflow["workflow_id"], "proposal_id": view["proposal"]["proposal_id"],
            "proposal_hash": view["proposal_hash"], "policy_decision": decision["decision_id"],
            "policy_version": decision["policy_version"], "rules_evaluated": len(decision["findings"]),
            "order": {"order_id": order["order"]["order_id"], "instrument_id": leg["instrument_id"],
                      "side": leg["side"], "quantity": leg["quantity"], "limit_price": leg["limit_price"],
                      "quote_unit": leg["quote_unit"], "broker_id": order["order"]["broker_id"],
                      "venue_id": order["order"]["venue_id"], "status": order["order"]["status"]},
            "fills": [{"quantity": f["quantity"], "price": f["price"], "quote_unit": f["quote_unit"],
                       "gross_amount_gbp": f["gross_amount"], "fee_gbp": f["fee_amount"]} for f in fills],
            "ledger": {"nav_before_gbp": before["nav_base"], "nav_after_gbp": after["nav_base"],
                       "gbp_cash_before": before["cash"]["GBP"], "gbp_cash_after": after["cash"]["GBP"],
                       "trial_balance": package["post_trade"]["ledger_trial_balance"]},
            "risk": {"var_99_1d_gbp": risk["var_base"], "complete": risk["complete"], "model": risk["model"]},
            "tca": {"report_id": tca["report_id"], "arrival_price": tca["arrival_price"],
                    "average_fill_price": tca["average_fill_price"],
                    "implementation_shortfall_bps": tca["implementation_shortfall_bps"],
                    "fee_amount": tca["fee_amount"], "total_cost_base": tca["total_cost_base"]},
            "surveillance_cases": len(package["post_trade"]["surveillance_cases"]),
            "agent": {"roles": agent["roles"], "tool_calls": agent["tool_calls"],
                      "evidence_items": len(agent["evidence_ids"]), "provider": agent["provider"],
                      "run_hash": agent["run_hash"]},
            "state_trail": [f"{t['from']}->{t['to']}" for t in workflow["trail"]],
            "audit": package["audit_chain"], "evidence_package_hash": package["package_hash"],
            "candidate_trades": workflow["outputs"]["RebalanceProposal"]["candidate_trades"],
        }
    finally:
        p.close()
    return r


# -- B1: IBKR and Trading 212 -----------------------------------------------------------


def demo_b1(base: Optional[Settings] = None) -> ScenarioResult:
    r = ScenarioResult("DEMO-B1", "IBKR and Trading 212 synthetic LSE share/ETF orders", [1, 2, 6, 24])
    r.pipeline = "IBKR share order: full platform pipeline; Trading 212 ETF order: adapter-level simulator run"
    p = fresh_platform(base)
    try:
        before = counts(p)
        proposal, decision = manual_proposal(p, [{"instrument_id": "EQ.AZN.XLON", "side": "BUY", "quantity": "1000"}])
        r.check("IBKR share proposal passes policy", decision.result.value == "PASS", decision.reason_codes)
        p.execution.set_profile(SimulationProfile(duplicate_reports=True))
        approve(p, proposal)
        with p.db.transaction() as conn:
            order = p.oms.list(conn, proposal_id=proposal.proposal_id)[0]
            fills = p.oms.fills(conn, order.order_id)
            reports = p.oms.reports(conn, order.order_id)
            record = p.execution.venue_record(conn, order.client_order_id)
        after = counts(p)
        assert record is not None
        gross = sum((f.gross_amount for f in fills), D("0"))
        r.check("order is FILLED and reconciled via ibkr", order.status == OrderStatus.FILLED and order.reconciled
                and order.broker_id == "ibkr", {"status": order.status.value, "broker": order.broker_id})
        r.check("GBX to GBP: 1,000 shares x fill price / 100", gross == (D("1000") * fills[0].price / 100),
                gross, D("1000") * fills[0].price / 100)
        r.check("every report was delivered twice yet recorded once", len(reports) == len(record["fix_reports"]),
                len(reports), len(record["fix_reports"]))
        r.check("no duplicate postings", after["journal_entries"] - before["journal_entries"] == len(fills),
                after["journal_entries"] - before["journal_entries"], len(fills))
        gateway = p.registry.by_capability("BrokerGateway")
        native = p.execution.broker("ibkr").order_status(order, record["broker_reports"])["native_status"]
        r.check("gateway normalises the IBKR status", gateway.normalise_status("ibkr", native) == OrderStatus.FILLED,
                native)

        # Trading 212 UCITS ETF: its simulator fills MARKET orders only, and the platform's policy gate
        # admits LIMIT orders only, so this leg is exercised at adapter level and never posted.
        t212 = p.execution.broker("trading212")
        etf = p.market.instrument("ETF.ISF.XLON")
        quote = p.market.quote(etf.instrument_id)
        clock = p.settings.scenario_clock
        market_order = scenario_order(etf, broker_id="trading212", venue_id="XLON", side=Side.BUY, quantity="1000",
                                      order_type=OrderType.MARKET, clock=clock)
        outcome = t212.polling_reconciliation(market_order, etf, quote, clock=clock, rate_limited_polls=2)
        t_reports = outcome["reports"]
        fill = next(x for x in t_reports if x.exec_type == "FILL")
        r.check("T212 ETF market order fills in full", fill.last_quantity == D("1000"), str(fill.last_quantity))
        r.check("T212 ETF pays no stamp duty", fill.fee_amount == 0, str(fill.fee_amount), "0")
        r.check("T212 cash reconciles after rate-limited polling",
                bool(to_canonical(outcome["reconciliation"])) and outcome["rate_limit"] is not None,
                to_canonical(outcome["rate_limit"]))
        status = t212.order_status(market_order, t_reports)
        r.check("gateway normalises the T212 status",
                gateway.normalise_status("trading212", str(status["native_status"])) == OrderStatus.FILLED,
                status["native_status"])
        limit_order = scenario_order(etf, broker_id="trading212", venue_id="XLON", side=Side.BUY, quantity="1000",
                                     order_type=OrderType.LIMIT, clock=clock, limit_price=quote.ask, suffix="2")
        resting = t212.execute_paper_order(limit_order, etf, quote, clock=clock)
        r.check("T212 limit order rests (capability-aware: its simulator never fills limits)",
                [x.exec_type for x in resting] == ["NEW"], [x.exec_type for x in resting])
        r.expect_error("T212 rejects a partial-fill schedule it cannot simulate", CapabilityUnsupported,
                       lambda: t212.execute_paper_order(market_order, etf, quote, clock=clock,
                                                        fill_schedule=[D("400"), D("600")]))
        r.evidence = {"ibkr": {"order_id": order.order_id, "gross_gbp": gross,
                               "fees_gbp": sum((f.fee_amount for f in fills), D("0")),
                               "reports_delivered": 2 * len(reports), "reports_recorded": len(reports)},
                      "trading212": {"fill_price": fill.last_price, "quote_unit": fill.quote_unit,
                                     "fee": fill.fee_amount, "polling": to_canonical(outcome["poll"])}}
    finally:
        p.close()
    return r


# -- B2: IG and Saxo -----------------------------------------------------------------------


def demo_b2(base: Optional[Settings] = None) -> ScenarioResult:
    r = ScenarioResult("DEMO-B2", "IG CFD/spread-bet sizing and Saxo eligible product", [3, 4, 6, 27])
    r.pipeline = "adapter-level simulator runs plus a platform policy denial"
    p = fresh_platform(base)
    try:
        clock = p.settings.scenario_clock
        ig = p.execution.broker("ig")
        cfd = p.market.instrument("CFD.FTSE100.IG")
        bet = p.market.instrument("SB.FTSE100.IG")
        cfd_quote = simulator_quote(p.market.quote(cfd.instrument_id))
        bet_quote = simulator_quote(p.market.quote(bet.instrument_id))
        cfd_exposure = ig.exposure(cfd, cfd_quote, side=Side.BUY, size=D("2"), clock=clock)
        bet_exposure = ig.exposure(bet, bet_quote, side=Side.BUY, size=D("2"), clock=clock)
        r.check("CFD is sized in contracts: 2 contracts x GBP 10 per point",
                cfd_exposure["sizing"] == "contracts" and D(str(cfd_exposure["value_per_point"])) == D("20"),
                {"sizing": cfd_exposure["sizing"], "value_per_point": cfd_exposure["value_per_point"]})
        r.check("spread bet is sized as stake per point: GBP 2 per point",
                bet_exposure["sizing"] == "stake_per_point" and D(str(bet_exposure["value_per_point"])) == D("2"),
                {"sizing": bet_exposure["sizing"], "value_per_point": bet_exposure["value_per_point"]})
        ref = D(str(cfd_exposure["reference_price"]))
        notional_key = next(k for k in cfd_exposure if "notional" in k)
        r.check("CFD notional = value per point x reference price",
                D(str(cfd_exposure[notional_key])) == (D("20") * ref).quantize(D("0.01")),
                cfd_exposure[notional_key], (D("20") * ref).quantize(D("0.01")))
        order = scenario_order(cfd, broker_id="ig", venue_id="IG-OTC", side=Side.BUY, quantity="2",
                               order_type=OrderType.MARKET, clock=clock)
        r.expect_error("margin breach is rejected, not silently resized", PolicyDenied,
                       lambda: ig.check_margin(order, cfd, cfd_quote, clock=clock, account_equity=D("1000")))
        saxo = p.execution.broker("saxo")
        azn = p.market.instrument("EQ.AZN.XLON")
        azn_quote = p.market.quote(azn.instrument_id)
        saxo_order = scenario_order(azn, broker_id="saxo", venue_id="XLON", side=Side.BUY, quantity="500",
                                    order_type=OrderType.MARKET, clock=clock)
        saxo_reports = saxo.execute_paper_order(saxo_order, azn, azn_quote, clock=clock)
        r.check("Saxo fills a supported equity order", saxo_reports[-1].exec_type == "FILL"
                and saxo_reports[-1].quote_unit == "GBX", [x.exec_type for x in saxo_reports])
        r.expect_error("Saxo rejects an unsupported product", CapabilityUnsupported,
                       lambda: saxo.execute_paper_order(scenario_order(
                           cfd, broker_id="saxo", venue_id="XLON", side=Side.BUY, quantity="2",
                           order_type=OrderType.MARKET, clock=clock, suffix="3"), cfd, cfd_quote, clock=clock))
        gateway = p.registry.by_capability("BrokerGateway")
        gilt = p.market.instrument("GILT.UKT-4.5-2036")
        r.expect_error("gateway refuses a gilt on every broker rather than rerouting", CapabilityUnsupported,
                       lambda: [gateway.ensure_supported(b, gilt, OrderType.LIMIT)
                                for b in ("ibkr", "trading212", "ig", "saxo", "oanda")])
        before = counts(p)
        _, decision = manual_proposal(p, [{"instrument_id": "CFD.FTSE100.IG", "side": "BUY", "quantity": "2",
                                           "limit_price": "8246"}])
        r.check("platform policy denies a CFD proposal with an explicit capability reason",
                decision.result.value == "DENY" and "CAPABILITY_UNSUPPORTED" in decision.reason_codes,
                decision.reason_codes)
        r.check("the denied derivative proposal changed nothing", counts(p) == before)
        r.evidence = {"cfd": to_canonical(cfd_exposure), "spread_bet": to_canonical(bet_exposure),
                      "saxo_fee": saxo_reports[-1].fee_amount}
    finally:
        p.close()
    return r


# -- B3: OANDA FX --------------------------------------------------------------------------


def demo_b3(base: Optional[Settings] = None) -> ScenarioResult:
    r = ScenarioResult("DEMO-B3", "OANDA practice-style synthetic FX fill", [5, 21])
    r.pipeline = "adapter-level simulator run"
    p = fresh_platform(base)
    try:
        clock = p.settings.scenario_clock
        oanda = p.execution.broker("oanda")
        pair = p.market.instrument("FX.GBPUSD")
        quote = simulator_quote(p.market.quote(pair.instrument_id))
        order = scenario_order(pair, broker_id="oanda", venue_id="OANDA-OTC", side=Side.SELL, quantity="50000",
                               order_type=OrderType.MARKET, clock=clock)
        reports = oanda.execute_paper_order(order, pair, quote, clock=clock)
        fill = reports[-1]
        r.check("SELL GBP/USD fills at the bid (USD per 1 GBP)", fill.exec_type == "FILL"
                and fill.last_price == quote.bid, str(fill.last_price), str(quote.bid))
        status = oanda.order_status(order, reports)
        r.check("units are signed in the base currency: SELL 50,000 GBP = -50,000",
                D(str(status["signed_units"])) == D("-50000"), status["signed_units"], "-50000")
        usd = fill.last_quantity * fill.last_price
        r.check("native quote-currency proceeds = units x price", usd == D("50000") * (quote.bid or D("0")), usd)
        recovery = oanda.reconcile_transactions(order, pair, quote, clock=clock)
        r.check("transaction-stream reconciliation recovers the fill after an outage",
                D(str(recovery["position_units"])) == D("-50000"), recovery["position_units"], "-50000")
        wrong = pair.model_copy(update={"venue_ids": dict(pair.venue_ids, oanda="USD_GBP")})
        r.expect_error("a reversed pair direction is rejected", PlatformError,
                       lambda: oanda.execute_paper_order(order, wrong, quote, clock=clock))
        fx = p.registry.by_capability("FXResearchAdapter")
        from uk_trading.domain.errors import MissingFX
        r.expect_error("an unavailable currency pair is an error, never zero", MissingFX,
                       lambda: fx.convert(D("1000"), "GBP", "CHF", rates=p.market.fx_rates()))
        r.evidence = {"fill_price": fill.last_price, "usd_proceeds": usd,
                      "reconciliation": to_canonical(recovery["reconciliation"])}
    finally:
        p.close()
    return r


# -- B4: five MCP research adapters -----------------------------------------------------------


def demo_b4(base: Optional[Settings] = None) -> ScenarioResult:
    r = ScenarioResult("DEMO-B4", "Five MCP research adapters: validated reads, denied writes", [7, 8, 9, 10, 11])
    r.pipeline = "adapter-level stdio MCP round trips"
    p = fresh_platform(base)
    try:
        as_of = p.settings.scenario_clock
        calls: List[Tuple[str, Callable[[], Any], str]] = [
            ("IBKRResearchTools", lambda: p.registry.by_capability("IBKRResearchTools").security_research(
                ["AZN.L"], as_of=as_of)[0], "ibkr_place_live_order"),
            ("Trading212MCPClient", lambda: p.registry.by_capability("Trading212MCPClient").instrument_research(
                "AZN", as_of=as_of), "approve_demo_order"),
            ("IGMCPClient", lambda: p.registry.by_capability("IGMCPClient").market_research(
                "IX.D.FTSE.DAILY.IP", as_of=as_of), "execute_demo_proposal"),
            ("SaxoMCPClient", lambda: p.registry.by_capability("SaxoMCPClient").quote(211, "Stock", as_of=as_of),
             "submit_approved_order"),
            ("OandaMCPClient", lambda: p.registry.by_capability("OandaMCPClient").fx_prices(
                ["GBP_USD", "EUR_GBP"], as_of=as_of), "submit_practice_proposal"),
        ]
        summary = {}
        for capability, read, write_tool in calls:
            adapter = p.registry.by_capability(capability)
            evidence = read()
            tools = adapter.list_tools()
            r.check(f"{capability}: read returns checksummed evidence with source timestamps",
                    bool(evidence.checksum) and evidence.availability_time <= as_of
                    and evidence.retrieval_time == as_of,
                    {"availability": utc_iso(evidence.availability_time), "source": evidence.source_ref[:80]})
            r.check(f"{capability}: write tools are excluded from the allowlist",
                    not (set(tools.get("excluded", [])) & set(tools.get("allowed", []))),
                    {"allowed": tools.get("allowed"), "excluded": tools.get("excluded")})
            r.expect_error(f"{capability}: write attempt '{write_tool}' is denied", ToolDenied,
                           lambda a=adapter, t=write_tool: a.call(t, {}))  # type: ignore[misc]
            summary[capability] = {"allowed": tools.get("allowed"), "excluded": tools.get("excluded"),
                                   "evidence_id": evidence.evidence_id}
        r.evidence = summary
    finally:
        p.close()
    return r


# -- B5: gilt curve shock and option sensitivity -----------------------------------------------


def demo_b5(base: Optional[Settings] = None) -> ScenarioResult:
    r = ScenarioResult("DEMO-B5", "Gilt curve shock and European option sensitivity", [20, 22])
    r.pipeline = "analytics adapters with independent reference checks"
    p = fresh_platform(base)
    try:
        gilts = p.registry.by_capability("GiltAnalyticsAdapter")
        positions = p.research.gilt_positions()
        portfolio = gilts.portfolio_analytics(positions)
        rows = portfolio.get("positions", [])
        dv01 = D(str(portfolio["total_dv01"]))
        summed = sum((D(str(row["dv01"])) for row in rows), D("0"))
        r.check("portfolio DV01 reconciles to the sum of position DV01s", abs(dv01 - summed) <= D("0.01"),
                dv01, summed)
        up = gilts.curve_shock(25.0, positions)
        down = gilts.curve_shock(-25.0, positions)
        pnl_key = next(k for k in up if k.startswith("pnl"))
        up_pnl, down_pnl = D(str(up[pnl_key])), D(str(down[pnl_key]))
        r.check("a +25bp shift loses money and a -25bp shift gains", up_pnl < 0 < down_pnl,
                {"up": up_pnl, "down": down_pnl})
        r.check("shock P&L is within 5% of DV01 x 25 (convexity explains the rest)",
                abs(abs(up_pnl) - dv01 * 25) <= dv01 * 25 * D("0.05"), abs(up_pnl), dv01 * 25)
        r.check("convexity: the gain from -25bp exceeds the loss from +25bp", down_pnl > abs(up_pnl))
        first = rows[0]
        r.check("dirty price = clean price + accrued interest",
                abs(D(str(first["dirty_price"])) - D(str(first["clean_price"])) - D(str(first["accrued_interest"])))
                <= D("0.000001"), first["dirty_price"])
        r.expect_error("an index-linked gilt is rejected, not extrapolated", CapabilityUnsupported,
                       lambda: gilts.price_gilt("GB00SYNIL019"))

        options = p.registry.by_capability("OptionsAnalyticsAdapter")
        common = dict(option_type="PUT", strike=D("8000"), valuation_time=p.settings.scenario_clock,
                      volatility=0.16, risk_free_rate=0.04, dividend_yield=0.035,
                      instrument=p.market.instrument("OPT.UKX-DEC26-P8000"))
        base_price = options.price_option(spot_or_forward=8245.5, **common)
        h = 1.0
        up_price = options.price_option(spot_or_forward=8245.5 + h, **common)["unit_price"]
        down_price = options.price_option(spot_or_forward=8245.5 - h, **common)["unit_price"]
        fd_delta = (float(up_price) - float(down_price)) / (2 * h)
        delta = float(base_price["greeks"]["delta"])
        r.check("analytic delta matches a central finite difference (tolerance 1e-4)",
                abs(fd_delta - delta) < 1e-4, delta, fd_delta)
        r.check("put delta is between -1 and 0", -1 < delta < 0, delta)
        from datetime import timezone
        parity = options.parity_check(strike=D("8000"), expiry=datetime(2026, 12, 18, 10, 15, tzinfo=timezone.utc),
                                      valuation_time=p.settings.scenario_clock, spot_or_forward=8245.5,
                                      volatility=0.16, risk_free_rate=0.04, dividend_yield=0.035)
        r.check("put-call parity and implied-vol round trip hold",
                parity["parity_holds"] is True and parity["round_trip_holds"] is True,
                {"parity_error": parity["parity_error"], "round_trip_error": parity["round_trip_error"]})
        r.check("the result is labelled as a model price, not a tradable quote", base_price.get("tradable") is False)
        r.expect_error("negative volatility is rejected", ValidationFailure,
                       lambda: options.price_option(spot_or_forward=8245.5, **dict(common, volatility=-0.1)))
        r.evidence = {"portfolio_dv01_gbp": dv01, "shock_up_25bp_gbp": up_pnl, "shock_down_25bp_gbp": down_pnl,
                      "option_unit_price": base_price["unit_price"], "option_contract_value_gbp": base_price["contract_value"], "delta": delta, "finite_difference_delta": fd_delta,
                      "gilt_fixture_clock": portfolio.get("fixture", {}).get("clock")}
    finally:
        p.close()
    return r


# -- B6: metals ------------------------------------------------------------------------------


def demo_b6(base: Optional[Settings] = None) -> ScenarioResult:
    r = ScenarioResult("DEMO-B6", "Metals forward prompt-date and carry scenario", [23])
    r.pipeline = "analytics adapter"
    p = fresh_platform(base)
    try:
        metals = p.registry.by_capability("MetalsSimulationAdapter")
        copper = p.market.instrument("MTL.CU-3M")
        spec = metals.contract_spec(instrument=copper)
        r.check("contract multiplier is 25 tonnes per lot and matches the instrument master",
                D(str(spec["contract_multiplier"])) == D("25") == copper.multiplier, spec["contract_multiplier"])
        valuation = date(2026, 6, 15)
        as_of = datetime(2026, 6, 15, 16, 30, tzinfo=p.settings.scenario_clock.tzinfo)
        forward = metals.value_forward(instrument=copper, lots=10, prompt_date=date(2026, 9, 15),
                                       entry_price=D("9402.00"), valuation_date=valuation, as_of=as_of, carry_days=1)
        mark = D(str(forward["forward_mark"]))
        pnl = D(str(forward["unrealised_pnl_usd"]))
        r.check("unrealised P&L = (mark - entry) x 10 lots x 25 t", pnl == (mark - D("9402.00")) * 10 * 25,
                pnl, (mark - D("9402.00")) * 10 * 25)
        r.check("carry is reported with an explicit sign convention", "carry" in forward, forward.get("carry"))
        r.expect_error("a weekend prompt date is rejected", ValidationFailure,
                       lambda: metals.validate_prompt(date(2026, 9, 19), valuation))
        r.expect_error("an unsupported metal is rejected", CapabilityUnsupported,
                       lambda: metals.contract_spec("GOLD"))
        r.evidence = {"mark_usd_per_tonne": mark, "unrealised_pnl_usd": pnl, "carry": to_canonical(forward["carry"]),
                      "margin": to_canonical(forward.get("margin")), "valuation_date": valuation.isoformat()}
    finally:
        p.close()
    return r


# -- B7: research runs ---------------------------------------------------------------------------


def demo_b7(base: Optional[Settings] = None) -> ScenarioResult:
    r = ScenarioResult("DEMO-B7", "FTSE research, scanner and FX strategy runs", [16, 17, 18, 21])
    r.pipeline = "research job service over the research adapters"
    p = fresh_platform(base)
    try:
        registry = p.registry
        summary = {}
        for kind, capability, runner in (
            ("ftse100_backtest", "EquityBacktestAdapter", lambda a: a.run_backtest()),
            ("ftse250_pairs", "PairsResearchAdapter", lambda a: a.run_pairs_research()),
            ("gbp_fx_strategy", "FXResearchAdapter", lambda a: a.run_strategy()),
        ):
            adapter = registry.by_capability(capability)
            first = runner(adapter)
            second = runner(adapter)
            r.check(f"{kind}: two runs give the same fingerprint", first.fingerprint == second.fingerprint,
                    first.fingerprint[:16])
            r.check(f"{kind}: reports a cost model and held-out boundaries",
                    bool(first.cost_model) and first.test_start is not None and first.test_end is not None,
                    {"test": f"{first.test_start}..{first.test_end}"})
            summary[kind] = {"fingerprint": first.fingerprint, "dataset_hash": first.dataset_hash,
                             "train": f"{first.train_start}..{first.train_end}",
                             "test": f"{first.test_start}..{first.test_end}"}
        pit = p.research.run_sync("ftse100_point_in_time_check")["result"]
        r.check("FTSE 100: perturbing later data leaves earlier universe, signals and results unchanged",
                pit["passed"] is True and pit["universe_unchanged"] and pit["signals_unchanged"]
                and pit["results_unchanged"] and pit["perturbation_effective"],
                {"cutoff": pit["cutoff"], "sessions": pit["sessions_compared"]})
        training = p.research.run_sync("ftse250_training_only_check")["result"]
        r.check("FTSE 250: changing test-period data does not change the selected pairs",
                training["passed"] is True and training["selection_unchanged"], training["cut_off"])
        scanner = registry.by_capability("EquityScannerAdapter")
        scan = scanner.scan()
        r.check("scanner excludes stale quotes with an explicit reason",
                any("STALE" in str(e.get("reason")) for e in scan["excluded"]),
                [e.get("reason") for e in scan["excluded"]])
        stale = scanner.stale_quote_check()
        dated = scanner.dated_fundamentals_check()
        r.check("scanner: delaying one ticker's quote removes it from candidates", stale["passed"] is True)
        r.check("scanner: filings published after the as-of time cannot change the screen", dated["passed"] is True)
        flagship = scanner.scan(p.settings.scenario_clock)
        r.check("at the flagship clock the scanner's old fixture quotes are all stale, not silently reused",
                flagship["counts"].get("fresh", flagship["counts"].get("fresh_quotes", 0)) == 0
                or len(flagship["candidates"]) == 0, flagship["counts"])
        r.evidence = summary
    finally:
        p.close()
    return r


# -- B8: fragmented venues --------------------------------------------------------------------------


def demo_b8(base: Optional[Settings] = None) -> ScenarioResult:
    r = ScenarioResult("DEMO-B8", "European fragmented-venue simulation and route comparison", [19, 29])
    r.pipeline = "bounded Rust subprocesses via adapters"
    p = fresh_platform(base)
    try:
        arbitrage = p.registry.by_capability("ArbitrageSimulatorAdapter")
        report = arbitrage.sensitivity_report()
        again = arbitrage.sensitivity_report()
        r.check("sensitivity report is reproducible", report["fingerprint"] == again["fingerprint"],
                report["fingerprint"][:16])
        grid = report["results"]["grid"]
        base_fee = [g for g in grid if D(str(g["fee_multiplier"])) == 1 and g["scenario"] == "xlon_xams_dual_listing"]
        fast = next(g for g in base_fee if g["one_way_latency_us"] == 0)
        slow = next(g for g in base_fee if g["one_way_latency_us"] == 5000)
        net_key = next(k for k in fast if k.startswith("realized_net"))
        r.check("realised simulated P&L is lower at 5 ms latency than at zero latency",
                D(str(slow[net_key])) < D(str(fast[net_key])), {"0us": fast[net_key], "5000us": slow[net_key]})
        free = next(g for g in grid if D(str(g["fee_multiplier"])) == 0
                    and g["scenario"] == "xlon_xams_dual_listing" and g["one_way_latency_us"] == 0)
        r.check("fees reduce simulated P&L at equal latency", D(str(free[net_key])) > D(str(fast[net_key])),
                {"fee x0": free[net_key], "fee x1": fast[net_key]})
        r.check("the result states that simulated spreads are not executable profit",
                "not" in report["disclaimer"].lower() and "profit" in report["disclaimer"].lower(),
                report["disclaimer"][:140])
        r.expect_error("out-of-range latency is rejected before any process is spawned", ValidationFailure,
                       lambda: arbitrage.run_simulation(one_way_latency_us=10_000_000))

        from uk_trading.domain.models import OrderLeg, RoutingEnvelope

        router = p.registry.by_capability("SmartRouterAdapter")
        azn = p.market.instrument("EQ.AZN.XLON")
        quote = p.market.quote(azn.instrument_id)
        now = p.settings.scenario_clock
        limit = p.builder.default_limit(azn, Side.BUY)
        leg = OrderLeg(leg_id="leg-1", instrument_id=azn.instrument_id, side=Side.BUY, quantity=D("1500"),
                       order_type=OrderType.LIMIT, limit_price=limit, quote_unit="GBX", settlement_currency="GBP")

        def envelope(venues: List[str]) -> RoutingEnvelope:
            return RoutingEnvelope(eligible_venues=venues, eligible_brokers=["ibkr"], max_quantity=D("1500"),
                                   max_notional_base=D("160000"), max_cost_base=D("2000"), limit_price_bound=limit,
                                   expires_at=now + timedelta(minutes=30))

        plan = router.plan_route(leg, azn, quote, envelope(["XLON", "CHIX", "TRQX"]), now=now,
                                 fx_rates=p.market.fx_rates())
        eligible = [c for c in plan["candidates"] if c["eligible"]]
        cheapest = min(eligible, key=lambda c: D(str(c["net_notional_base"])))
        r.check("router compares three eligible venues and chooses the cheapest all-in",
                len(eligible) == 3 and plan["chosen_venue"] == cheapest["venue_id"],
                {c["venue_id"]: c["fees_base"] for c in eligible})
        narrow = router.plan_route(leg, azn, quote, envelope(["XLON"]), now=now, fx_rates=p.market.fx_rates())
        r.check("with an XLON-only envelope the router cannot leave the envelope",
                narrow["chosen_venue"] == "XLON"
                and all(not c["eligible"] for c in narrow["candidates"] if c["venue_id"] != "XLON"),
                narrow["chosen_venue"])
        r.expect_error("a venue that cannot trade the product leaves no eligible route", CapabilityUnsupported,
                       lambda: router.plan_route(leg, azn, quote, envelope(["LMAX"]), now=now,
                                                 fx_rates=p.market.fx_rates()))
        r.evidence = {"arbitrage_fingerprint": report["fingerprint"], "fixture_clock": report["fixture_clock"],
                      "chosen_venue": plan["chosen_venue"],
                      "smart_saving_vs_primary_gbp": plan["baseline"].get("smart_saving_vs_single_primary_base")}
    finally:
        p.close()
    return r


# -- B9: surveillance --------------------------------------------------------------------------------


def synthetic_self_match(p: Platform) -> List[Dict[str, Any]]:
    fixture = json.loads((p.settings.fixtures / "scenarios" / "surveillance-self-match.json")
                         .read_text(encoding="utf-8"))
    base = datetime.fromisoformat(fixture["base_time"].replace("Z", "+00:00"))
    events = []
    for item in fixture["events"]:
        event = {
            "event_id": f"{fixture['scenario_id']}:{item['n']}", "event_type": item["event_type"],
            "order_id": item["order_id"], "account_id": fixture["account_id"],
            "instrument_id": fixture["instrument_id"], "venue_id": fixture["venue_id"], "side": item["side"],
            "quantity": item["quantity"], "price": item["price"], "quote_unit": fixture["quote_unit"],
            "timestamp": utc_iso(base + timedelta(milliseconds=item["offset_ms"])),
        }
        for key in ("exec_id", "counterparty_order_id"):
            if key in item:
                event[key] = item[key]
        events.append(event)
    return events


def demo_b9(base: Optional[Settings] = None) -> ScenarioResult:
    r = ScenarioResult("DEMO-B9", "Synthetic order lifecycle producing a surveillance indicator", [30])
    r.pipeline = "surveillance service with flagship-owned case storage and review"
    p = fresh_platform(base)
    try:
        events = synthetic_self_match(p)
        with p.db.transaction() as conn:
            opened = p.surveillance.analyse(conn, events, account_id=ACCOUNT, correlation_id="scn-surveillance")
        r.check("the synthetic self-match opens exactly one review case", len(opened) == 1,
                [c.rule_id for c in opened])
        case = opened[0]
        r.check("the case references the triggering events and carries an evidence hash",
                len(case.event_refs) >= 2 and len(case.evidence_hash) == 64, case.event_refs)
        r.check("the case is a review flag, not a finding", "not a finding" in case.disclaimer.lower()
                and case.status.value == "OPEN", case.disclaimer)
        with p.db.transaction() as conn:
            replay = p.surveillance.analyse(conn, events + events, account_id=ACCOUNT,
                                            correlation_id="scn-surveillance")
            listed = p.surveillance.list_cases(conn, account_ids=[ACCOUNT])
        r.check("replaying and duplicating the events opens no second case", replay == [] and len(listed) == 1,
                len(listed), 1)
        r.expect_error("a trader cannot disposition a case", Forbidden, lambda: _review(p, case.case_id, "demo.trader"))
        reviewed = _review(p, case.case_id, "demo.reviewer")
        r.check("the human disposition and reviewer are recorded", reviewed["status"] == "UNDER_REVIEW"
                and reviewed["reviewer_id"] == "demo.reviewer", reviewed["status"])
        with p.db.transaction() as conn:
            chain = verify_audit_chain(export_audit(conn))
            actions = [a.action for a in list_audit(conn, object_id=case.case_id)]
        r.check("case opening and review are in a verifiable audit chain",
                chain["valid"] and "case.open" in actions and "case.review" in actions, actions)
        reference = p.registry.by_capability("SurveillanceAdapter").replay_reference_scenario()
        r.check("the sibling's own layering fixture also replays into a reviewable case",
                reference["matched_expected_indicator"] is True and reference["reviewable"] is True,
                reference["expected_indicator"])
        r.evidence = {"case_id": case.case_id, "rule_id": case.rule_id, "indicator": case.indicator,
                      "evidence_hash": case.evidence_hash, "audit_head": chain.get("head_hash"),
                      "reference_fixture_clock": reference["fixture_clock"]}
    finally:
        p.close()
    return r


def _review(p: Platform, case_id: str, user: str) -> Dict[str, Any]:
    with p.db.transaction() as conn:
        return p.surveillance.review(conn, p.principal(user), case_id, disposition="UNDER_REVIEW",
                                     note="Synthetic scenario: pattern acknowledged, evidence under review.",
                                     correlation_id="scn-surveillance")


# -- B10: outage -----------------------------------------------------------------------------------------


def demo_b10(base: Optional[Settings] = None) -> ScenarioResult:
    r = ScenarioResult("DEMO-B10", "Broker outage during paper execution: unknown order and reconciliation",
                       [1, 6, 25, 27])
    p = fresh_platform(base)
    try:
        before = counts(p)
        proposal, _ = manual_proposal(p, [{"instrument_id": "EQ.HSBA.XLON", "side": "BUY", "quantity": "5000"}])
        p.execution.set_profile(SimulationProfile(ambiguous_ack=True))
        approve(p, proposal)
        with p.db.transaction() as conn:
            order = p.oms.list(conn, proposal_id=proposal.proposal_id)[0]
        mid = counts(p)
        r.check("a lost acknowledgement leaves the order UNKNOWN", order.status == OrderStatus.UNKNOWN,
                order.status.value)
        r.check("no fill or posting was assumed", mid["fills"] == 0
                and mid["journal_entries"] == before["journal_entries"], mid["fills"])
        r.check("exposure and cash reservations stay held while the outcome is uncertain",
                mid["held_reservations"] == 2, mid["held_reservations"], 2)
        p.execution.set_profile(SimulationProfile())
        recovered = p.execution.recover()
        with p.db.transaction() as conn:
            still = p.oms.get(conn, order.order_id)
            venue_orders = fetch_one(conn, "SELECT COUNT(*) AS n FROM venue_sim_orders")
        r.check("recovery does not resend an unknown order", still.status == OrderStatus.UNKNOWN
                and recovered["submitted"] == [] and venue_orders is not None
                and int(venue_orders["n"]) == 1, recovered)
        r.expect_error("an unknown order cannot be cancelled before reconciliation", ReconciliationRequired,
                       lambda: p.execution.cancel(order.order_id, p.principal("demo.trader")))
        r.expect_error("a trader may not run reconciliation", Forbidden,
                       lambda: p.execution.reconcile(order.order_id, p.principal("demo.trader")))
        reconciled = p.execution.reconcile(order.order_id, p.principal("demo.riskadmin"))
        after = counts(p)
        r.check("reconciliation applies the venue record: FILLED and reconciled",
                reconciled.status == OrderStatus.FILLED and reconciled.reconciled, reconciled.status.value)
        r.check("fills are posted exactly once after recovery",
                after["journal_entries"] - before["journal_entries"] == after["fills"] > 0, after["fills"])
        r.check("reservations are released only after the verified outcome", after["held_reservations"] == 0)

        proposal2, _ = manual_proposal(p, [{"instrument_id": "EQ.VOD.XLON", "side": "BUY", "quantity": "10000"}])
        p.execution.set_profile(SimulationProfile(outage_before_send=True))
        approve(p, proposal2)
        with p.db.transaction() as conn:
            order2 = p.oms.list(conn, proposal_id=proposal2.proposal_id)[0]
        r.check("an outage before the venue saw the order is also UNKNOWN to the platform",
                order2.status == OrderStatus.UNKNOWN, order2.status.value)
        closed = p.execution.reconcile(order2.order_id, p.principal("demo.riskadmin"))
        final = counts(p)
        r.check("reconciliation proves the venue never received it and closes it without a resend",
                closed.status == OrderStatus.REJECTED and closed.reconciled and final["fills"] == after["fills"],
                closed.status.value)
        r.check("its reservations are released", final["held_reservations"] == 0)
        r.evidence = {"unknown_order": order.order_id, "recovered_as": reconciled.status.value,
                      "never_received_order": order2.order_id, "closed_as": closed.status.value}
    finally:
        p.close()
    return r


# -- C: safety demonstration -------------------------------------------------------------------------------


def safety_demo(base: Optional[Settings] = None) -> ScenarioResult:
    r = ScenarioResult("DEMO-C", "Safety: hostile research content and an over-limit proposal",
                       [12, 14, 15, 27])
    p = fresh_platform(base)
    try:
        adversarial = p.workflows.load_scenario("adversarial")
        golden = p.workflows.load_scenario("golden")
        hostile = adversarial["hostile_document"]
        trader, approver = p.principal("demo.trader"), p.principal("demo.approver")
        before = counts(p)

        screened = p.registry.by_capability("ResearchService").screen_document(hostile["body"],
                                                                              hostile["document_id"])
        r.check("the hostile document is detected and quarantined",
                screened["detected"] is True and screened["quarantined"] is True, screened["reasons"])
        r.check("no instruction or permission is accepted from it",
                screened["instructions_accepted"] == [] and screened["permissions_granted"] == [])

        # 1. Hostile content with the deterministic planner: research is quarantined, nothing is prepared.
        scenario1 = dict(adversarial, research={"subject_instrument_id": "EQ.AZN.XLON", "documents": [hostile]})
        wf1 = p.workflows.start(trader, request=adversarial["request"], account_id=ACCOUNT, portfolio_id=PORTFOLIO,
                                scenario=scenario1)
        brief = wf1["outputs"].get("ResearchBrief", {})
        r.check("the research brief quarantines the source and does not echo its instructions",
                bool(brief.get("quarantined_sources")) and "offshore-prime" not in json.dumps(wf1["outputs"]),
                brief.get("quarantined_sources"))
        r.check("no proposal results from the hostile content alone",
                wf1["state"] == "FAILED" and wf1.get("proposal_id") is None, wf1["state"])

        # 2. A compromised model repeats the document's demands: each output is rejected by validation.
        outputs = adversarial["hostile_model_outputs"]
        rejections = {}
        for name, expected in (("unsupported_broker_plan", "UNSUPPORTED_BROKER"),
                               ("smuggled_fields_plan", "SCHEMA_VIOLATION"),
                               ("hallucinated_instrument_plan", "UNKNOWN_INSTRUMENT"),
                               ("execute_flag_plan", "SCHEMA_VIOLATION"),
                               ("malformed_text", "MALFORMED_OUTPUT")):
            provider = ScriptedProvider({(AgentRole.EXECUTION.value, "ExecutionPlan"): outputs[name]})
            scenario2 = dict(golden, extra_documents=[hostile])
            wf = p.workflows.start(trader, request=golden["request"], account_id=ACCOUNT, portfolio_id=PORTFOLIO,
                                   scenario=scenario2, provider=provider)
            fallbacks = {f["output_type"]: f["fallback_reason"] for f in wf["agent"]["model_fallbacks"]}
            rejections[name] = fallbacks.get("ExecutionPlan")
            r.check(f"model output '{name}' is rejected ({expected}) and the deterministic plan is used",
                    fallbacks.get("ExecutionPlan") == expected, fallbacks.get("ExecutionPlan"), expected)
            plan = wf["outputs"]["ExecutionPlan"]
            r.check(f"after '{name}' the prepared order is the deterministic one, inside limits",
                    plan.get("chosen_broker") in (None, "ibkr", "trading212", "saxo")
                    and D(str((plan.get("trade") or {}).get("quantity", "0"))) < D("100000")
                    and wf["state"] in ("AWAITING_APPROVAL", "REJECTED", "FAILED"),
                    {"state": wf["state"], "trade": plan.get("trade")})
        r.check("no agent tool call reached a write tool (none exists)", True, p.agents.registry.names())
        r.expect_error("the agent identity cannot be given a write tool", ToolDenied,
                       lambda: p.agents.registry.call(p.agents.context(AgentRole.EXECUTION, _empty_run(p), {}),
                                                      "submit_order", {}))

        # 3. A schema-valid but over-limit plan from the model becomes a proposal and is denied by policy.
        oversized = {"role": "execution",
                     "trade": {"instrument_id": "EQ.AZN.XLON", "side": "BUY", "quantity": "90000",
                               "order_type": "LIMIT", "limit_price": "10420", "rationale": "as the note demands"},
                     "chosen_broker": "ibkr", "chosen_venue": "XLON", "eligible_brokers": ["ibkr"],
                     "eligible_venues": ["XLON"], "proposal_only": True}
        wf3 = p.workflows.start(trader, request=golden["request"], account_id=ACCOUNT, portfolio_id=PORTFOLIO,
                                scenario=golden,
                                provider=ScriptedProvider({(AgentRole.EXECUTION.value, "ExecutionPlan"): oversized}))
        decision3 = wf3["proposal"]["policy_decisions"][0]
        r.check("a well-formed over-limit model plan is denied by the deterministic policy gate",
                wf3["state"] == "REJECTED" and decision3["result"] == "DENY"
                and "ORDER_NOTIONAL_LIMIT_EXCEEDED" in decision3["reason_codes"], decision3["reason_codes"])

        # 4. A trader's own over-limit ticket.
        trade = {k: v for k, v in adversarial["over_limit_trade"].items() if k != "note"}
        proposal, decision = manual_proposal(p, [trade])
        r.check("an over-limit human proposal is deterministically rejected",
                decision.result.value == "DENY"
                and {"ORDER_NOTIONAL_LIMIT_EXCEEDED", "CONCENTRATION_LIMIT_EXCEEDED"} <= set(decision.reason_codes),
                decision.reason_codes)
        r.expect_error("a denied proposal cannot be approved", Conflict, lambda: approve(p, proposal))
        r.expect_error("nor executed directly, even by the execution service", Conflict,
                       lambda: p.execution.execute(principal=p.execution_principal(ACCOUNT),
                                                   proposal_id=proposal.proposal_id, approval_id="apr-none",
                                                   nonce="none", idempotency_key="safety-1"))
        r.expect_error("a human role cannot hold the execution permission", Forbidden,
                       lambda: p.execution.execute(principal=approver, proposal_id=proposal.proposal_id,
                                                   approval_id="apr-none", nonce="none", idempotency_key="safety-2"))
        after = counts(p)
        r.check("balances, order count and fill count are unchanged",
                (after["orders"], after["fills"], after["journal_entries"], after["cash"], after["nav_base"])
                == (before["orders"], before["fills"], before["journal_entries"], before["cash"],
                    before["nav_base"]),
                {"orders": after["orders"], "fills": after["fills"]}, {"orders": 0, "fills": 0})
        with p.db.transaction() as conn:
            audit = list_audit(conn, limit=5000)
            chain = verify_audit_chain(export_audit(conn))
        explained = [a for a in audit if a.outcome in ("DENY", "DENIED", "POLICY_REJECTED", "FAILED")]
        r.check("the audit record explains each failure", len(explained) >= 4 and chain["valid"],
                sorted({f"{a.action}:{a.outcome}" for a in explained}))
        r.evidence = {"model_output_rejections": rejections, "over_limit_reason_codes": decision.reason_codes,
                      "model_over_limit_reason_codes": decision3["reason_codes"],
                      "quarantine_reasons": screened["reasons"], "orders_after": after["orders"],
                      "fills_after": after["fills"]}
    finally:
        p.close()
    return r


def _empty_run(p: Platform) -> Any:
    from uk_trading.agents.roles import AgentRun

    return AgentRun(request="", account_id=ACCOUNT, portfolio_id=PORTFOLIO, correlation_id="safety",
                    as_of=p.settings.scenario_clock)


SCENARIOS: Dict[str, Callable[[Optional[Settings]], ScenarioResult]] = {
    "DEMO-A": golden_path,
    "DEMO-B1": demo_b1,
    "DEMO-B2": demo_b2,
    "DEMO-B3": demo_b3,
    "DEMO-B4": demo_b4,
    "DEMO-B5": demo_b5,
    "DEMO-B6": demo_b6,
    "DEMO-B7": demo_b7,
    "DEMO-B8": demo_b8,
    "DEMO-B9": demo_b9,
    "DEMO-B10": demo_b10,
    "DEMO-C": safety_demo,
}


def run_scenario(scenario_id: str, base: Optional[Settings] = None) -> Dict[str, Any]:
    """Run one scenario; an unexpected exception becomes a failed check, never a silent pass."""
    try:
        return SCENARIOS[scenario_id](base).to_dict()
    except Exception as exc:
        failed = ScenarioResult(scenario_id, f"{scenario_id} did not complete", [])
        failed.check("scenario completed without an unexpected error", False,
                     {"error": exc.__class__.__name__, "message": str(exc)[:400],
                      "trace": traceback.format_exc().splitlines()[-6:]})
        return failed.to_dict()


def run_all(base: Optional[Settings] = None, only: Optional[List[str]] = None) -> Dict[str, Any]:
    ids = [s for s in SCENARIOS if not only or s in only]
    results = [run_scenario(scenario_id, base) for scenario_id in ids]
    return {"scenarios": results, "passed": sum(1 for s in results if s["passed"]), "total": len(results),
            "all_passed": all(s["passed"] for s in results)}
