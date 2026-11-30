"""FastAPI application API (version 1).

Every mutation authenticates a bearer session and checks role permission and
account scope on the server. There is deliberately no route that executes an
order: ``POST /v1/paper-execution/commands`` exists only to document the
boundary and refuses every caller. Execution happens when an independent
approver's decision is handed, in-process, to the deterministic execution
service.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Dict, List, Optional

from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from uk_trading import __version__
from uk_trading.domain.calendar import london_display
from uk_trading.domain.errors import Forbidden, NotFound, PlatformError, ValidationFailure
from uk_trading.domain.hashing import to_canonical
from uk_trading.domain.models import ApprovalDecision, OrderStatus
from uk_trading.persistence.db import fetch_one
from uk_trading.persistence.store import (
    append_audit,
    audit_checkpoint,
    get_document,
    list_audit,
    list_documents,
    put_document,
    verify_audit_chain,
)
from uk_trading.platform import Platform
from uk_trading.services.security import (
    AUDIT_READ,
    EXECUTION_COMMAND,
    PROPOSAL_CREATE,
    READ,
    ROLE_PERMISSIONS,
    SURVEILLANCE_REVIEW,
    Principal,
)

SIMULATION_BANNER = "OFFLINE SIMULATION - synthetic data - no real orders, brokers or money"


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SessionRequest(Body):
    user_id: str = Field(max_length=80)


class ResearchRunRequest(Body):
    kind: str = Field(max_length=40)
    parameters: Dict[str, Any] = Field(default_factory=dict)


class TradeRequest(Body):
    instrument_id: str = Field(max_length=40)
    side: str = Field(pattern="^(BUY|SELL)$")
    quantity: str = Field(max_length=24, pattern=r"^[0-9]+(\.[0-9]+)?$")
    order_type: str = Field(default="LIMIT", pattern="^(LIMIT|MARKET)$")
    limit_price: Optional[str] = Field(default=None, max_length=24, pattern=r"^[0-9]+(\.[0-9]+)?$")


class RebalanceRequest(Body):
    trades: List[TradeRequest] = Field(default_factory=list, max_length=10)
    rationale: str = Field(default="", max_length=2000)


class WorkflowRequest(Body):
    request: str = Field(min_length=1, max_length=4000)
    account_id: str = Field(max_length=40)
    portfolio_id: str = Field(max_length=40)
    scenario: str = Field(default="golden", max_length=40, pattern=r"^[a-z0-9\-]+$")


class ApprovalRequest(Body):
    decision: ApprovalDecision
    proposal_hash: str = Field(min_length=64, max_length=64, pattern="^[0-9a-f]{64}$")
    note: Optional[str] = Field(default=None, max_length=1000)


class KillSwitchRequest(Body):
    active: bool
    reason: str = Field(min_length=3, max_length=500)


class ReviewRequest(Body):
    disposition: str = Field(max_length=40)
    note: str = Field(min_length=3, max_length=2000)


class ExecutionCommandRequest(Body):
    proposal_id: str = Field(max_length=80)
    approval_id: str = Field(max_length=80)
    nonce: str = Field(max_length=120)
    idempotency_key: str = Field(max_length=200)


def error_response(exc: PlatformError) -> JSONResponse:
    return JSONResponse(status_code=exc.http_status, content={"error": to_canonical(exc.to_dict())})


def create_app(platform: Optional[Platform] = None, *, warm: bool = False) -> FastAPI:
    p = platform or Platform()
    if platform is None:
        p.bootstrap()
        # Restart recovery: drain the outbox, send accepted-but-unsent orders, and mark orders whose
        # send attempt has no acknowledgement as UNKNOWN (never resent; they need reconciliation).
        p.execution.recover()
    app = FastAPI(
        title="UK Agentic & Institutional Trading Platform",
        version=__version__,
        description="Offline paper trading on synthetic data. There is no live mode and no order-execution route.",
    )
    app.state.platform = p

    @app.exception_handler(PlatformError)
    async def _platform_error(_: Request, exc: PlatformError) -> JSONResponse:
        return error_response(exc)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        details = [{"loc": [str(part) for part in e.get("loc", [])], "msg": e.get("msg"), "type": e.get("type")}
                   for e in exc.errors()[:20]]
        return error_response(ValidationFailure("request validation failed", details={"errors": details}))

    @app.middleware("http")
    async def _simulation_headers(request: Request, call_next: Callable) -> Any:
        response = await call_next(request)
        response.headers["X-Execution-Mode"] = p.settings.mode
        response.headers["X-Simulation-Notice"] = SIMULATION_BANNER
        response.headers["Cache-Control"] = "no-store"
        return response

    def current(authorization: Optional[str] = Header(default=None)) -> Principal:
        token = None
        if authorization and authorization.lower().startswith("bearer "):
            token = authorization[7:].strip()
        return p.auth.authenticate(token)

    def ok(payload: Any) -> Any:
        return to_canonical(payload)

    def page(items: List[Any], limit: int, offset: int) -> Dict[str, Any]:
        return {"items": items[offset: offset + limit], "total": len(items), "limit": limit, "offset": offset}

    def account_of(principal: Principal, account_id: Optional[str]) -> str:
        if account_id is None:
            if len(principal.accounts) != 1:
                raise ValidationFailure("account_id is required for identities with several accounts")
            return next(iter(principal.accounts))
        principal.require_account(account_id)
        return account_id

    def portfolio_for(principal: Principal, portfolio_id: str) -> Dict[str, Any]:
        fixture = p.portfolio_fixture(portfolio_id)
        principal.require_account(fixture["account_id"])
        return fixture

    def default_portfolio(principal: Principal, portfolio_id: Optional[str]) -> Dict[str, Any]:
        """The requested portfolio, or the identity's only one. A typed 404 when it has none."""
        if portfolio_id:
            return portfolio_for(principal, portfolio_id)
        owned = [f for f in p.portfolios() if f["account_id"] in principal.accounts]
        if not owned:
            raise NotFound("this identity's accounts have no portfolio",
                           details={"accounts": sorted(principal.accounts)})
        return owned[0]

    # -- session and health -------------------------------------------------------

    @app.get("/v1/health")
    def health() -> Any:
        status = p.health()
        from datetime import datetime as _datetime

        return ok(dict(status, version=__version__, notice=SIMULATION_BANNER,
                       scenario_clock_london=london_display(_datetime.fromisoformat(status["scenario_clock"]))))

    @app.get("/v1/scenarios")
    def scenarios(principal: Principal = Depends(current)) -> Any:
        """Workflow scenarios the copilot can run, with their default request text."""
        principal.require(READ)
        items = []
        for name in ("golden", "adversarial"):
            scenario = p.workflows.load_scenario(name)
            items.append({"scenario": name, "scenario_id": scenario["scenario_id"],
                          "description": scenario["description"], "request": scenario["request"],
                          "account_id": scenario["account_id"], "portfolio_id": scenario["portfolio_id"]})
        return ok({"items": items})

    @app.get("/v1/dev/identities")
    def identities() -> Any:
        """Dev-only: the fictional demo identities."""
        return ok({"dev_only": True, "identities": [
            {"user_id": u.user_id, "display_name": u.display_name, "role": u.role.value,
             "accounts": sorted(u.accounts), "permissions": sorted(ROLE_PERMISSIONS[u.role])}
            for u in sorted(p.auth.users.values(), key=lambda x: x.user_id)]})

    @app.post("/v1/dev/session")
    def session(body: SessionRequest) -> Any:
        """Dev-only: issue a signed session for a fictional demo identity."""
        principal = p.auth.principal(body.user_id)
        return ok({"dev_only": True, "token": p.auth.issue(principal.user_id), "user_id": principal.user_id,
                   "display_name": principal.display_name, "role": principal.role.value,
                   "accounts": sorted(principal.accounts),
                   "permissions": sorted(ROLE_PERMISSIONS[principal.role])})

    @app.get("/v1/me")
    def me(principal: Principal = Depends(current)) -> Any:
        return ok({"user_id": principal.user_id, "display_name": principal.display_name,
                   "role": principal.role.value, "accounts": sorted(principal.accounts),
                   "permissions": sorted(ROLE_PERMISSIONS[principal.role])})

    # -- capabilities and brokers ---------------------------------------------------

    @app.get("/v1/capabilities")
    def capabilities(principal: Principal = Depends(current)) -> Any:
        principal.require(READ)
        report_path = p.settings.reports / "integration-report.json"
        verified: Dict[int, Dict[str, Any]] = {}
        if report_path.is_file():
            data = json.loads(report_path.read_text(encoding="utf-8"))
            verified = {int(row["project_number"]): row for row in data.get("integrations", [])}
        rows = []
        for descriptor in p.registry.describe_all():
            evidence = verified.get(int(descriptor["project_number"]))
            rows.append(dict(descriptor, last_verification=(
                {"status": evidence["status"], "output_sha256": evidence.get("output_sha256"),
                 "verified_at": data.get("generated_at"), "invoked": evidence.get("invoked", [])[:6]}
                if evidence else None)))
        return ok({"mode": p.settings.mode, "supported_modes": ["OFFLINE_SIMULATION"], "projects": rows,
                   "status_vocabulary": ["planned", "fixture-verified", "demo-verified", "blocked", "unsupported"],
                   "note": "fixture-verified never implies broker connectivity"})

    @app.get("/v1/brokers")
    def brokers(principal: Principal = Depends(current)) -> Any:
        principal.require(READ)
        capabilities_ = [c.model_dump(mode="json") for c in
                         p.registry.by_capability("BrokerGateway").list_capabilities()]
        with p.db.transaction() as conn:
            counts = p.oms.counts(conn)
            unreconciled = [o.order_id for o in p.oms.list(conn, account_ids=sorted(principal.accounts))
                            if not o.reconciled and o.status != OrderStatus.PENDING_SUBMIT]
        return ok({"brokers": capabilities_, "connection": "mock (in-process simulators; no network)",
                   "reconciliation": {"unknown_orders": counts.get("UNKNOWN", 0),
                                      "unreconciled_order_ids": unreconciled,
                                      "discrepancies": p.health()["reconciliation_discrepancies"]}})

    # -- market data ------------------------------------------------------------------

    @app.get("/v1/market/snapshots/{snapshot_id}")
    def market_snapshot(snapshot_id: str, principal: Principal = Depends(current)) -> Any:
        principal.require(READ)
        snapshot = p.market.snapshot if snapshot_id == "current" else p.market.get_snapshot(snapshot_id)
        with p.db.transaction() as conn:
            now = p.runtime.now(conn)
            max_age = int(p.policy_store.active(conn)["policy"]["pretrade_controls"]["max_quote_age_seconds"])
        quotes = []
        for quote in snapshot.quotes:
            instrument = p.market.instrument(quote.instrument_id)
            age = (now - quote.as_of).total_seconds()
            quotes.append(dict(quote.model_dump(mode="json"), symbol=instrument.symbol, name=instrument.name,
                               asset_class=instrument.asset_class.value,
                               settlement_currency=instrument.settlement_currency, age_seconds=age,
                               fresh=0 <= age <= max_age, mid=quote.mid))
        return ok({"snapshot_id": snapshot.snapshot_id, "snapshot_hash": snapshot.snapshot_hash,
                   "as_of": snapshot.as_of, "as_of_london": london_display(snapshot.as_of),
                   "scenario_clock": now, "scenario_clock_london": london_display(now),
                   "max_quote_age_seconds": max_age, "provenance": snapshot.provenance, "quotes": quotes,
                   "fx_rates": snapshot.fx_rates, "synthetic": True})

    @app.get("/v1/market/instruments")
    def instruments(q: str = Query(default="", max_length=40), principal: Principal = Depends(current)) -> Any:
        principal.require(READ)
        found = p.market.search(q) if q else list(p.market.instruments.values())
        return ok({"items": sorted((i.model_dump(mode="json") for i in found), key=lambda i: i["instrument_id"])})

    # -- research ---------------------------------------------------------------------

    @app.get("/v1/research/kinds")
    def research_kinds(principal: Principal = Depends(current)) -> Any:
        principal.require(READ)
        return ok({"items": p.research.describe()})

    @app.post("/v1/research/runs", status_code=202)
    def research_start(body: ResearchRunRequest, principal: Principal = Depends(current)) -> Any:
        return ok(p.research.submit(principal, body.kind, body.parameters))

    @app.get("/v1/research/runs")
    def research_list(principal: Principal = Depends(current), limit: int = Query(50, ge=1, le=200),
                      offset: int = Query(0, ge=0)) -> Any:
        principal.require(READ)
        return ok(page(p.research.list_jobs(), limit, offset))

    @app.get("/v1/research/runs/{job_id}")
    def research_get(job_id: str, principal: Principal = Depends(current)) -> Any:
        principal.require(READ)
        return ok(p.research.get_job(job_id))

    @app.post("/v1/research/runs/{job_id}/cancel")
    def research_cancel(job_id: str, principal: Principal = Depends(current)) -> Any:
        return ok(p.research.cancel(principal, job_id))

    @app.get("/v1/desks/{desk}")
    def desk(desk: str, principal: Principal = Depends(current),
             portfolio_id: Optional[str] = Query(None, max_length=40)) -> Any:
        """Fixture-backed analytics for a desk view; every figure comes from a sibling engine run."""
        principal.require(READ)
        kinds = {
            "strategy-lab": ["ftse100_backtest", "ftse250_pairs", "gbp_fx_strategy", "eu_arbitrage_sensitivity",
                             "ftse100_point_in_time_check", "ftse250_training_only_check"],
            "options": ["option_analytics"],
            "fixed-income": ["gilt_analytics"],
            "fx": ["gbp_fx_strategy"],
            "commodities": ["metals_carry"],
            "market": ["equity_scan"],
        }
        if desk not in kinds:
            raise NotFound(f"desk {desk!r} not found")
        runs = {}
        for kind in kinds[desk]:
            try:
                runs[kind] = p.research.run_sync(kind)
            except PlatformError as exc:
                runs[kind] = {"error": exc.to_dict()}
        extra: Dict[str, Any] = {}
        if desk == "fx":
            portfolio = default_portfolio(principal, portfolio_id)
            with p.db.transaction() as conn:
                snapshot = p.ledger.snapshot(conn, portfolio_id=portfolio["portfolio_id"],
                                             account_id=portfolio["account_id"], market=p.market)
            exposure: Dict[str, Dict[str, Any]] = {}
            for balance in snapshot.cash:
                exposure.setdefault(balance.currency, {"cash_native": "0", "cash_base": "0",
                                                       "positions_base": "0"})
                exposure[balance.currency]["cash_native"] = balance.amount
                exposure[balance.currency]["cash_base"] = balance.amount_base
            for position in snapshot.positions:
                row = exposure.setdefault(position.settlement_currency, {"cash_native": "0", "cash_base": "0",
                                                                         "positions_base": "0"})
                row["positions_base"] = (to_decimal_safe(row["positions_base"])
                                         + (position.market_value_base or 0))
            extra = {"fx_rates": p.market.fx_rates(), "currency_exposure": exposure,
                     "nav_base": snapshot.nav_base, "base_currency": snapshot.base_currency,
                     "convention": "FXRate.mid is units of quote currency per one unit of base currency"}
        return ok({"desk": desk, "runs": runs, "synthetic": True, **extra})

    # -- portfolios -------------------------------------------------------------------

    @app.get("/v1/portfolios")
    def portfolios(principal: Principal = Depends(current)) -> Any:
        principal.require(READ)
        return ok({"items": [{"portfolio_id": f["portfolio_id"], "account_id": f["account_id"],
                              "base_currency": f["base_currency"], "description": f["description"]}
                             for f in p.portfolios() if f["account_id"] in principal.accounts]})

    @app.get("/v1/portfolios/{portfolio_id}")
    def portfolio(portfolio_id: str, principal: Principal = Depends(current)) -> Any:
        principal.require(READ)
        fixture = portfolio_for(principal, portfolio_id)
        with p.db.transaction() as conn:
            held_cash = {"GBP": p.policy.held_cash(conn, portfolio_id, "GBP")}
            pending = sum((to_decimal_safe(b["reserved"]) for b in p.reservations.summary(conn)["buckets"]
                           if b["bucket"].startswith("notional:")), to_decimal_safe("0"))
            snapshot = p.ledger.snapshot(conn, portfolio_id=portfolio_id, account_id=fixture["account_id"],
                                         market=p.market, pending_exposure_base=pending, reserved_cash=held_cash)
            trial = p.ledger.trial_balance(conn, portfolio_id)
            entries = p.ledger.entry_count(conn, portfolio_id)
            now = p.runtime.now(conn)
        positions = []
        for position in snapshot.positions:
            instrument = p.market.instrument(position.instrument_id)
            weight = (position.market_value_base / snapshot.nav_base * 100
                      if snapshot.nav_base and position.market_value_base is not None else None)
            positions.append(dict(position.model_dump(mode="json"), symbol=instrument.symbol, name=instrument.name,
                                  weight_pct=weight))
        return ok({
            "portfolio_id": portfolio_id, "account_id": fixture["account_id"], "description": fixture["description"],
            "snapshot": dict(snapshot.model_dump(mode="json"), positions=positions),
            "as_of_london": london_display(now),
            "reconciliation": {"trial_balance": trial, "balanced": all(v == 0 for v in trial.values()),
                               "journal_entries": entries},
            "overlays": {"gilt_ladder": fixture.get("gilt_ladder_overlay", []),
                         "derivatives": fixture.get("derivative_overlay", []), "note": fixture.get("overlay_note")},
            "synthetic": True,
        })

    @app.post("/v1/portfolios/{portfolio_id}/rebalance-proposals", status_code=201)
    def rebalance(portfolio_id: str, body: RebalanceRequest, principal: Principal = Depends(current),
                  idempotency_key: Optional[str] = Header(default=None, max_length=200)) -> Any:
        """Construct a typed, non-executing proposal and run it through the policy gate."""
        principal.require(PROPOSAL_CREATE)
        fixture = portfolio_for(principal, portfolio_id)
        if not body.trades:
            raise ValidationFailure("at least one trade is required")
        with p.db.transaction() as conn:
            if idempotency_key:
                seen = fetch_one(conn, "SELECT body FROM documents WHERE kind = 'idempotency' AND doc_id = :d",
                                 {"d": f"{principal.user_id}:{idempotency_key}"})
                if seen:
                    proposal_id = json.loads(seen["body"])["proposal_id"]
                    return ok(dict(p.workflows.proposal_view(conn, proposal_id), replayed=True))
            correlation_id = p.runtime.new_id(conn, "corr")
            proposal, decision, estimate = p.builder.build(
                conn, principal, account_id=fixture["account_id"], portfolio_id=portfolio_id,
                trades=[t.model_dump(exclude_none=True) for t in body.trades], evidence_ids=[],
                rationale=body.rationale or "manual order ticket", correlation_id=correlation_id)
            if idempotency_key:
                put_document(conn, p.runtime, kind="idempotency", doc_id=f"{principal.user_id}:{idempotency_key}",
                             body={"proposal_id": proposal.proposal_id}, account_id=fixture["account_id"])
            view = p.workflows.proposal_view(conn, proposal.proposal_id)
        p.dispatcher.dispatch_pending()
        return ok(dict(view, cost_estimate=estimate, replayed=False))

    # -- workflows ---------------------------------------------------------------------

    @app.post("/v1/workflows", status_code=201)
    def workflow_start(body: WorkflowRequest, principal: Principal = Depends(current),
                       idempotency_key: Optional[str] = Header(default=None, max_length=200)) -> Any:
        if idempotency_key:
            with p.db.transaction() as conn:
                seen = fetch_one(conn, "SELECT body FROM documents WHERE kind = 'idempotency' AND doc_id = :d",
                                 {"d": f"{principal.user_id}:wf:{idempotency_key}"})
            if seen:
                return ok(dict(p.workflows.get(json.loads(seen["body"])["workflow_id"], principal), replayed=True))
        scenario = p.workflows.load_scenario(body.scenario)
        result = p.workflows.start(principal, request=body.request, account_id=body.account_id,
                                   portfolio_id=body.portfolio_id, scenario=scenario)
        if idempotency_key:
            with p.db.transaction() as conn:
                put_document(conn, p.runtime, kind="idempotency",
                             doc_id=f"{principal.user_id}:wf:{idempotency_key}",
                             body={"workflow_id": result["workflow_id"]}, account_id=body.account_id)
        return ok(result)

    @app.get("/v1/workflows")
    def workflow_list(principal: Principal = Depends(current), limit: int = Query(50, ge=1, le=200),
                      offset: int = Query(0, ge=0)) -> Any:
        return ok(page(p.workflows.list(principal), limit, offset))

    @app.get("/v1/workflows/{workflow_id}")
    def workflow_get(workflow_id: str, principal: Principal = Depends(current)) -> Any:
        return ok(p.workflows.get(workflow_id, principal))

    @app.get("/v1/workflows/{workflow_id}/evidence-package")
    def workflow_package(workflow_id: str, principal: Principal = Depends(current)) -> Any:
        principal.require(AUDIT_READ)
        return ok(p.workflows.evidence_package(workflow_id, principal))

    # -- proposals and approvals --------------------------------------------------------

    @app.get("/v1/proposals")
    def proposal_list(principal: Principal = Depends(current), status: Optional[str] = Query(None, max_length=40),
                      limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)) -> Any:
        principal.require(READ)
        with p.db.transaction() as conn:
            rows = p.proposals.list(conn, account_ids=sorted(principal.accounts), status=status)
            items = []
            for row in rows:
                body = json.loads(row["body"])
                items.append({"proposal_id": row["proposal_id"], "proposal_hash": row["proposal_hash"],
                              "status": row["status"], "account_id": row["account_id"],
                              "portfolio_id": row["portfolio_id"], "proposer_id": row["proposer_id"],
                              "workflow_id": row["workflow_id"], "created_at": row["created_at"],
                              "expires_at": row["expires_at"], "legs": body["legs"],
                              "estimated_notional_base": body["estimated_notional_base"],
                              "estimated_costs_base": body["estimated_costs_base"]})
        return ok(page(items, limit, offset))

    @app.get("/v1/proposals/{proposal_id}")
    def proposal_get(proposal_id: str, principal: Principal = Depends(current)) -> Any:
        principal.require(READ)
        with p.db.transaction() as conn:
            row = p.proposals.row(conn, proposal_id)
            principal.require_account(row["account_id"])
            return ok(p.workflows.proposal_view(conn, proposal_id))

    @app.post("/v1/proposals/{proposal_id}/approvals", status_code=201)
    def proposal_decide(proposal_id: str, body: ApprovalRequest, principal: Principal = Depends(current)) -> Any:
        result = p.workflows.decide(principal, proposal_id, decision=body.decision,
                                    proposal_hash=body.proposal_hash, note=body.note)
        with p.db.transaction() as conn:
            result["proposal"] = p.workflows.proposal_view(conn, proposal_id)
        return ok(result)

    @app.post("/v1/paper-execution/commands")
    def execution_command(body: ExecutionCommandRequest, principal: Principal = Depends(current)) -> Any:
        """Documented boundary only. No identity obtainable over HTTP holds ``execution:command``."""
        with p.db.transaction() as conn:
            append_audit(conn, p.runtime, actor=principal.user_id, actor_role=principal.role.value,
                         action="execution.command.http", object_type="proposal", object_id=body.proposal_id,
                         outcome="DENIED", correlation_id=f"http-bypass:{body.proposal_id}",
                         payload={"reason": "the execution command is not reachable over HTTP"})
        if principal.has(EXECUTION_COMMAND):  # unreachable by construction; kept as a second lock
            raise Forbidden("the execution service is in-process only")
        raise Forbidden("the paper-execution command is an in-process service boundary; "
                        "it cannot be invoked through the API by any role",
                        details={"reason_code": "EXECUTION_BOUNDARY_NOT_REACHABLE"})

    # -- orders -------------------------------------------------------------------------

    def order_view(order_id: str, principal: Principal) -> Dict[str, Any]:
        with p.db.transaction() as conn:
            order = p.oms.get(conn, order_id)
            principal.require_account(order.account_id)
            route = fetch_one(conn, "SELECT body FROM documents WHERE kind = 'route_plan' AND doc_id = :d",
                              {"d": order_id})
            rejection = None
            if order.status == OrderStatus.REJECTED:
                from uk_trading.persistence.store import events_for

                rejected = [e for e in events_for(conn, aggregate_id=order_id) if e.event_type == "OrderRejected"]
                if rejected:
                    rejection = {"reason": rejected[-1].payload.get("reason"),
                                 "origin": rejected[-1].payload.get("origin"),
                                 "recorded_at": rejected[-1].recorded_at}
            return {
                "order": order, "remaining_quantity": order.remaining_quantity, "rejection": rejection,
                "execution_reports": p.oms.reports(conn, order_id), "fills": p.oms.fills(conn, order_id),
                "reservations": [{"bucket": r["bucket"], "status": r["status"],
                                  "amount": to_decimal_safe(r["amount_minor"]) / 100,
                                  "consumed": to_decimal_safe(r["consumed_minor"]) / 100}
                                 for r in p.reservations.for_order(conn, order_id)],
                "route_plan": json.loads(route["body"]) if route else None,
                "tca_report_id": p.tca.report_id(order_id) if fetch_one(
                    conn, "SELECT 1 AS x FROM documents WHERE kind = 'tca_report' AND doc_id = :d",
                    {"d": p.tca.report_id(order_id)}) else None,
                "reconciliation": {"reconciled": order.reconciled,
                                   "requires_action": order.status == OrderStatus.UNKNOWN},
            }

    @app.get("/v1/orders")
    def order_list(principal: Principal = Depends(current), limit: int = Query(100, ge=1, le=500),
                   offset: int = Query(0, ge=0)) -> Any:
        principal.require(READ)
        with p.db.transaction() as conn:
            orders = p.oms.list(conn, account_ids=sorted(principal.accounts))
            items = [dict(o.model_dump(mode="json"), remaining_quantity=o.remaining_quantity,
                          symbol=p.market.instrument(o.instrument_id).symbol,
                          fills=len(p.oms.fills(conn, o.order_id))) for o in orders]
        return ok(page(items, limit, offset))

    @app.get("/v1/orders/{order_id}")
    def order_get(order_id: str, principal: Principal = Depends(current)) -> Any:
        principal.require(READ)
        return ok(order_view(order_id, principal))

    @app.post("/v1/orders/{order_id}/cancel")
    def order_cancel(order_id: str, principal: Principal = Depends(current)) -> Any:
        p.execution.cancel(order_id, principal)
        sync_order_workflow(order_id)
        return ok(order_view(order_id, principal))

    @app.post("/v1/orders/{order_id}/reconcile")
    def order_reconcile(order_id: str, principal: Principal = Depends(current)) -> Any:
        p.execution.reconcile(order_id, principal)
        sync_order_workflow(order_id)
        return ok(order_view(order_id, principal))

    def sync_order_workflow(order_id: str) -> None:
        with p.db.transaction() as conn:
            order = p.oms.get(conn, order_id)
            row = p.proposals.row(conn, order.proposal_id)
        if row["workflow_id"]:
            p.workflows.sync(row["workflow_id"])

    # -- risk, TCA, surveillance -----------------------------------------------------------

    @app.get("/v1/risk/reports")
    def risk_list(principal: Principal = Depends(current)) -> Any:
        principal.require(READ)
        with p.db.transaction() as conn:
            items = [{"report_id": d["doc_id"], "created_at": d["created_at"], "var_base": d["body"]["var_base"],
                      "complete": d["body"]["complete"], "correlation_id": d["correlation_id"]}
                     for account in sorted(principal.accounts)
                     for d in list_documents(conn, "risk_report", account_id=account)]
        return ok({"items": items})

    @app.get("/v1/risk/reports/{report_id}")
    def risk_get(report_id: str, principal: Principal = Depends(current),
                 portfolio_id: Optional[str] = Query(None, max_length=40)) -> Any:
        principal.require(READ)
        with p.db.transaction() as conn:
            if report_id == "current":
                fixture = default_portfolio(principal, portfolio_id)
                report = p.risk.report(conn, portfolio_id=fixture["portfolio_id"], account_id=fixture["account_id"],
                                       market=p.market, persist=False)
                body: Dict[str, Any] = report.model_dump(mode="json")
            else:
                doc = get_document(conn, "risk_report", report_id)
                principal.require_account(doc["account_id"])
                body = doc["body"]
            active = p.policy_store.active(conn)
            reservations = p.reservations.summary(conn)
        return ok({"report": body, "limits": {"policy_version": active["policy_version"],
                                              "portfolio_limits": active["policy"]["portfolio_limits"],
                                              "pretrade": {k: v for k, v in active["policy"][
                                                  "pretrade_controls"].items() if k.startswith(("max_", "price_"))},
                                              "reservations": reservations,
                                              "note": "illustrative limits; not regulatory thresholds"},
                   "synthetic": True})

    @app.get("/v1/tca/reports")
    def tca_list(principal: Principal = Depends(current)) -> Any:
        principal.require(READ)
        with p.db.transaction() as conn:
            items = [d["body"] for account in sorted(principal.accounts) for d in p.tca.list(conn, account_id=account)]
        return ok({"items": items})

    @app.get("/v1/tca/reports/{report_id}")
    def tca_get(report_id: str, principal: Principal = Depends(current)) -> Any:
        principal.require(READ)
        with p.db.transaction() as conn:
            doc = p.tca.get(conn, report_id)
        principal.require_account(doc["account_id"])
        return ok(doc["body"])

    @app.get("/v1/execution/route-comparison")
    def route_comparison(instrument_id: str = Query(max_length=40), side: str = Query("BUY", pattern="^(BUY|SELL)$"),
                         quantity: str = Query("1000", max_length=24, pattern=r"^[0-9]+$"),
                         principal: Principal = Depends(current)) -> Any:
        """Simulated venue comparison from the sibling router (an estimate; nothing is sent)."""
        principal.require(READ)
        from datetime import timedelta
        from decimal import Decimal

        from uk_trading.domain.models import OrderLeg, OrderType, RoutingEnvelope, Side
        from uk_trading.domain.money import notional_in_settlement, round_money

        instrument = p.market.instrument(instrument_id)
        side_ = Side(side)
        limit = p.builder.default_limit(instrument, side_)
        leg = OrderLeg(leg_id="comparison", instrument_id=instrument_id, side=side_, quantity=Decimal(quantity),
                       order_type=OrderType.LIMIT, limit_price=limit, quote_unit=instrument.quote_unit,
                       settlement_currency=instrument.settlement_currency)
        venues = p.builder.eligible_venues(instrument)
        brokers_ = p.builder.eligible_brokers(instrument, OrderType.LIMIT)
        notional = round_money(notional_in_settlement(leg.quantity, limit, instrument.quote_unit,
                                                      instrument.multiplier))
        with p.db.transaction() as conn:
            now = p.runtime.now(conn)
        envelope = RoutingEnvelope(eligible_venues=venues or ["NONE"], eligible_brokers=brokers_ or ["none"],
                                   max_quantity=leg.quantity, max_notional_base=notional, max_cost_base=notional,
                                   limit_price_bound=limit, expires_at=now + timedelta(minutes=30))
        plan = p.registry.by_capability("SmartRouterAdapter").plan_route(
            leg, instrument, p.market.quote(instrument_id), envelope, now=now, fx_rates=p.market.fx_rates())
        return ok({"instrument_id": instrument_id, "side": side, "quantity": quantity, "limit_price": limit,
                   "quote_unit": instrument.quote_unit, "notional_gbp": notional, "eligible_brokers": brokers_,
                   "plan": plan, "synthetic": True})

    @app.get("/v1/surveillance/cases")
    def case_list(principal: Principal = Depends(current), status: Optional[str] = Query(None, max_length=40),
                  limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)) -> Any:
        principal.require(READ)
        with p.db.transaction() as conn:
            items = p.surveillance.list_cases(conn, account_ids=sorted(principal.accounts), status=status)
        return ok(page(items, limit, offset))

    @app.get("/v1/surveillance/cases/{case_id}")
    def case_get(case_id: str, principal: Principal = Depends(current)) -> Any:
        principal.require(READ)
        with p.db.transaction() as conn:
            case = p.surveillance.get_case(conn, case_id)
        if case.get("account_id") is not None:
            principal.require_account(case["account_id"])
        return ok(case)

    @app.post("/v1/dev/surveillance/replay-synthetic", status_code=201)
    def surveillance_replay(principal: Principal = Depends(current)) -> Any:
        """Dev-only: replay the synthetic self-match order lifecycle through the surveillance detectors.

        Opens a review case from clearly synthetic events (fixtures/scenarios/surveillance-self-match.json).
        Replaying again opens no second case. It touches no order, ledger or limit state.
        """
        principal.require(SURVEILLANCE_REVIEW)
        from uk_trading.workflows.scenarios import synthetic_self_match

        events = synthetic_self_match(p)
        account_id = events[0]["account_id"]
        principal.require_account(account_id)
        with p.db.transaction() as conn:
            opened = p.surveillance.analyse(conn, events, account_id=account_id,
                                            correlation_id="dev-surveillance-replay")
            cases = p.surveillance.list_cases(conn, account_ids=[account_id])
        return ok({"dev_only": True, "synthetic": True, "events_replayed": len(events),
                   "cases_opened": [c.case_id for c in opened], "cases_total": len(cases),
                   "note": "a case is a review flag from synthetic events, never a finding of misconduct"})

    @app.post("/v1/surveillance/cases/{case_id}/reviews", status_code=201)
    def case_review(case_id: str, body: ReviewRequest, principal: Principal = Depends(current)) -> Any:
        with p.db.transaction() as conn:
            result = p.surveillance.review(conn, principal, case_id, disposition=body.disposition, note=body.note,
                                           correlation_id=f"review:{case_id}")
        return ok(result)

    # -- controls and audit -----------------------------------------------------------------

    @app.get("/v1/controls")
    def controls(principal: Principal = Depends(current)) -> Any:
        principal.require(READ)
        with p.db.transaction() as conn:
            active = p.policy_store.active(conn)
            return ok({"kill_switch": p.kill_switch.state(conn), "policy_version": active["policy_version"],
                       "policy": active["policy"], "policy_history": p.policy_store.history(conn),
                       "reservations": p.reservations.summary(conn),
                       "kill_switch_semantics": {
                           "blocks": "new submissions and every pre-submission recheck",
                           "outstanding_orders": "left working in the simulator; cancel explicitly",
                           "resume": "risk administrator, with a reason; audited"},
                       "note": "illustrative limits; not regulatory thresholds or legal advice"})

    @app.post("/v1/controls/kill-switch")
    def kill_switch(body: KillSwitchRequest, principal: Principal = Depends(current)) -> Any:
        with p.db.transaction() as conn:
            correlation_id = p.runtime.new_id(conn, "ctl")
            state = p.kill_switch.set(conn, principal, active=body.active, reason=body.reason,
                                      correlation_id=correlation_id)
        return ok({"kill_switch": state})

    @app.get("/v1/audit/events")
    def audit_events(principal: Principal = Depends(current),
                     correlation_id: Optional[str] = Query(None, max_length=120),
                     object_type: Optional[str] = Query(None, max_length=40),
                     object_id: Optional[str] = Query(None, max_length=120),
                     action: Optional[str] = Query(None, max_length=80), after: int = Query(0, ge=0),
                     limit: int = Query(200, ge=1, le=1000)) -> Any:
        principal.require(AUDIT_READ)
        with p.db.transaction() as conn:
            events = list_audit(conn, correlation_id=correlation_id, object_type=object_type, object_id=object_id,
                                action=action, after_seq=after, limit=limit)
        items = [e.model_dump(mode="json") for e in events]
        return ok({"items": items, "next_after": items[-1]["sequence"] if items else after, "limit": limit,
                   "scope": "single-tenant demo: audit records are visible to every authenticated human role"})

    @app.get("/v1/audit/verify")
    def audit_verify(principal: Principal = Depends(current)) -> Any:
        principal.require(AUDIT_READ)
        with p.db.transaction() as conn:
            chain = verify_audit_chain([e.model_dump(mode="json") for e in list_audit(conn, limit=5000)])
            checkpoint = audit_checkpoint(conn)
        return ok({"chain": chain, "checkpoint": checkpoint,
                   "limits": "tamper-evident, not tamper-proof: detecting truncation or a recomputed chain needs "
                             "this checkpoint to be held outside the database"})

    if warm:
        import threading

        def _warm() -> None:
            for kind in ("ftse250_pairs", "eu_arbitrage_sensitivity", "equity_scan", "gilt_analytics",
                         "option_analytics", "metals_carry", "ftse100_backtest", "gbp_fx_strategy"):
                try:
                    p.research.run_sync(kind)
                except Exception:  # noqa: S112 - warming is best-effort; the desk endpoint reports real errors
                    continue

        threading.Thread(target=_warm, name="research-warm", daemon=True).start()
    return app


def to_decimal_safe(value: Any) -> Any:
    from decimal import Decimal

    return value if isinstance(value, Decimal) else Decimal(str(value))
