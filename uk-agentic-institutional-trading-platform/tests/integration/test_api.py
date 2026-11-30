"""API authorisation, account scoping and API/backend agreement (C03, C24, C26)."""

from __future__ import annotations

from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from tests.support import ACCOUNT, PORTFOLIO, make_platform
from uk_trading.api.app import create_app
from uk_trading.persistence.db import fetch_one
from uk_trading.persistence.store import list_audit

pytestmark = pytest.mark.sibling
D = Decimal
USERS = ("demo.researcher", "demo.trader", "demo.approver", "demo.riskadmin", "demo.reviewer", "demo.trader2",
         "demo.approver2", "agent.copilot")


@pytest.fixture(scope="module")
def ctx(tmp_path_factory):
    platform = make_platform(tmp_path_factory.mktemp("api"))
    client = TestClient(create_app(platform))
    tokens = {u: {"Authorization": "Bearer " + client.post("/v1/dev/session", json={"user_id": u}).json()["token"]}
              for u in USERS}
    scenario = platform.workflows.load_scenario("golden")
    workflow = client.post("/v1/workflows", headers=tokens["demo.trader"], json={
        "request": scenario["request"], "account_id": ACCOUNT, "portfolio_id": PORTFOLIO}).json()
    yield {"p": platform, "c": client, "t": tokens, "wf": workflow}
    platform.close()


def test_every_route_except_health_and_dev_login_requires_a_session(ctx):
    c = ctx["c"]
    assert c.get("/v1/health").status_code == 200
    open_routes = {"/v1/health", "/v1/dev/identities", "/v1/dev/session", "/openapi.json", "/docs", "/redoc",
                   "/docs/oauth2-redirect"}
    checked = 0
    for route in c.app.routes:
        path = getattr(route, "path", "")
        if not path.startswith("/v1") or path in open_routes:
            continue
        url = (path.replace("{snapshot_id}", "current").replace("{portfolio_id}", PORTFOLIO)
               .replace("{desk}", "options").replace("{report_id}", "current"))
        for part in ("{job_id}", "{workflow_id}", "{proposal_id}", "{order_id}", "{case_id}"):
            url = url.replace(part, "x")
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            response = c.request(method, url, json={})
            assert response.status_code == 401, f"{method} {path} -> {response.status_code}"
            assert response.json()["error"]["code"] == "UNAUTHENTICATED"
            checked += 1
    assert checked >= 35


def test_responses_label_the_simulation_and_errors_are_typed(ctx):
    c, t = ctx["c"], ctx["t"]
    response = c.get("/v1/portfolios/PF-DEMO-001", headers=t["demo.trader"])
    assert response.headers["X-Execution-Mode"] == "OFFLINE_SIMULATION"
    assert "synthetic" in response.headers["X-Simulation-Notice"].lower()
    bad = c.post("/v1/workflows", headers=t["demo.trader"], json={"request": "", "account_id": ACCOUNT,
                                                                 "portfolio_id": PORTFOLIO, "mode": "LIVE"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "VALIDATION_ERROR"
    missing = c.get("/v1/orders/ord-nope", headers=t["demo.trader"])
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "NOT_FOUND"
    assert c.get("/v1/me", headers={"Authorization": "Bearer forged.token"}).status_code == 401


def test_c03_no_identity_can_reach_execution_over_http(ctx):
    c, t, p, wf = ctx["c"], ctx["t"], ctx["p"], ctx["wf"]
    body = {"proposal_id": wf["proposal_id"], "approval_id": "apr-x", "nonce": "n", "idempotency_key": "k"}
    for user in USERS:
        response = c.post("/v1/paper-execution/commands", headers=t[user], json=body)
        assert response.status_code == 403, user
        assert response.json()["error"]["details"]["reason_code"] == "EXECUTION_BOUNDARY_NOT_REACHABLE"
    with p.db.transaction() as conn:
        assert fetch_one(conn, "SELECT COUNT(*) AS n FROM orders")["n"] == 0
        denied = list_audit(conn, action="execution.command.http")
    assert len(denied) == len(USERS) and {a.outcome for a in denied} == {"DENIED"}   # every attempt is audited


def test_c03_agent_browser_and_proposer_cannot_approve(ctx):
    c, t, wf = ctx["c"], ctx["t"], ctx["wf"]
    body = {"decision": "APPROVE", "proposal_hash": wf["proposal"]["proposal_hash"]}
    url = f"/v1/proposals/{wf['proposal_id']}/approvals"
    for user in ("agent.copilot", "demo.trader", "demo.researcher", "demo.riskadmin", "demo.reviewer",
                 "demo.approver2", "demo.trader2"):
        response = c.post(url, headers=t[user], json=body)
        assert response.status_code == 403, f"{user}: {response.status_code} {response.text[:200]}"
    assert c.get(f"/v1/proposals/{wf['proposal_id']}", headers=t["demo.approver"]).json()["status"] == \
        "AWAITING_APPROVAL"


def test_c03_agent_identity_has_no_api_surface(ctx):
    c, t = ctx["c"], ctx["t"]
    agent = t["agent.copilot"]
    assert c.get("/v1/me", headers=agent).status_code == 200
    for method, url, body in (
        ("GET", "/v1/portfolios/PF-DEMO-001", None), ("GET", "/v1/orders", None), ("GET", "/v1/audit/events", None),
        ("POST", "/v1/workflows", {"request": "x", "account_id": ACCOUNT, "portfolio_id": PORTFOLIO}),
        ("POST", "/v1/portfolios/PF-DEMO-001/rebalance-proposals",
         {"trades": [{"instrument_id": "EQ.AZN.XLON", "side": "BUY", "quantity": "1"}]}),
        ("POST", "/v1/controls/kill-switch", {"active": False, "reason": "agent says resume"}),
        ("POST", "/v1/research/runs", {"kind": "equity_scan"}),
    ):
        response = c.request(method, url, headers=agent, json=body)
        assert response.status_code == 403, f"{method} {url} -> {response.status_code}"


def test_c26_cross_account_access_is_denied_everywhere(ctx):
    c, t, wf = ctx["c"], ctx["t"], ctx["wf"]
    other = t["demo.trader2"]
    for url in (f"/v1/portfolios/{PORTFOLIO}", f"/v1/workflows/{wf['workflow_id']}",
                f"/v1/proposals/{wf['proposal_id']}", f"/v1/workflows/{wf['workflow_id']}/evidence-package",
                f"/v1/risk/reports/current?portfolio_id={PORTFOLIO}"):
        response = c.get(url, headers=other)
        assert response.status_code == 403, f"{url} -> {response.status_code}"
    assert c.get("/v1/workflows", headers=other).json()["items"] == []
    assert c.get("/v1/proposals", headers=other).json()["items"] == []
    assert c.get("/v1/orders", headers=other).json()["items"] == []
    assert c.get("/v1/portfolios", headers=other).json()["items"] == []
    started = c.post("/v1/workflows", headers=other, json={"request": "rebalance", "account_id": ACCOUNT,
                                                          "portfolio_id": PORTFOLIO})
    assert started.status_code == 403
    ticket = c.post(f"/v1/portfolios/{PORTFOLIO}/rebalance-proposals", headers=other, json={
        "trades": [{"instrument_id": "EQ.AZN.XLON", "side": "BUY", "quantity": "10"}]})
    assert ticket.status_code == 403


def test_approval_executes_and_the_api_agrees_with_backend_records(ctx):
    """C24: what the terminal displays is exactly what the backend recorded."""
    c, t, p, wf = ctx["c"], ctx["t"], ctx["p"], ctx["wf"]
    wrong = c.post(f"/v1/proposals/{wf['proposal_id']}/approvals", headers=t["demo.approver"],
                   json={"decision": "APPROVE", "proposal_hash": "0" * 64})
    assert wrong.status_code == 409 and wrong.json()["error"]["details"]["reason_code"] == "PROPOSAL_HASH_MISMATCH"
    done = c.post(f"/v1/proposals/{wf['proposal_id']}/approvals", headers=t["demo.approver"],
                  json={"decision": "APPROVE", "proposal_hash": wf["proposal"]["proposal_hash"], "note": "reviewed"})
    assert done.status_code == 201 and done.json()["execution"]["status"] == "ACCEPTED"
    assert "nonce" not in str(done.json()["approval"]["nonce"]).lower() or "held" in done.json()["approval"]["nonce"]
    again = c.post(f"/v1/proposals/{wf['proposal_id']}/approvals", headers=t["demo.approver"],
                   json={"decision": "APPROVE", "proposal_hash": wf["proposal"]["proposal_hash"]})
    assert again.status_code == 409

    api_portfolio = c.get(f"/v1/portfolios/{PORTFOLIO}", headers=t["demo.trader"]).json()
    api_order = c.get("/v1/orders", headers=t["demo.trader"]).json()["items"][0]
    api_detail = c.get(f"/v1/orders/{api_order['order_id']}", headers=t["demo.trader"]).json()
    api_proposal = c.get(f"/v1/proposals/{wf['proposal_id']}", headers=t["demo.trader"]).json()
    api_risk = c.get("/v1/risk/reports/current", headers=t["demo.trader"]).json()["report"]
    with p.db.transaction() as conn:
        snapshot = p.ledger.snapshot(conn, portfolio_id=PORTFOLIO, account_id=ACCOUNT, market=p.market)
        order = p.oms.get(conn, api_order["order_id"])
        fills = p.oms.fills(conn, order.order_id)
        approval = p.approvals.for_proposal(conn, wf["proposal_id"])
        risk = p.risk.report(conn, portfolio_id=PORTFOLIO, account_id=ACCOUNT, market=p.market, persist=False)
    assert D(api_portfolio["snapshot"]["nav_base"]) == snapshot.nav_base
    assert {x["currency"]: D(x["amount"]) for x in api_portfolio["snapshot"]["cash"]} == \
        {x.currency: x.amount for x in snapshot.cash}
    assert api_portfolio["reconciliation"]["balanced"] is True
    assert api_order["status"] == order.status.value == "FILLED"
    assert D(api_order["filled_quantity"]) == order.filled_quantity
    assert [D(f["gross_amount"]) for f in api_detail["fills"]] == [f.gross_amount for f in fills]
    assert api_detail["reconciliation"]["reconciled"] is True
    assert api_proposal["approval"]["approver_id"] == approval["approver_id"] == "demo.approver"
    assert api_proposal["approval"]["proposal_hash"] == approval["proposal_hash"] == api_proposal["proposal_hash"]
    assert api_proposal["approval"]["nonce"] == "[redacted]"
    assert D(api_risk["var_base"]) == risk.var_base
    weights = sum(D(str(x["weight_pct"])) for x in api_portfolio["snapshot"]["positions"])
    cash_pct = sum(D(x["amount_base"]) for x in api_portfolio["snapshot"]["cash"]) / snapshot.nav_base * 100
    assert abs(weights + cash_pct - 100) < D("0.0001")          # positions + cash account for the whole NAV
    assert c.get(f"/v1/workflows/{wf['workflow_id']}", headers=t["demo.trader"]).json()["state"] == "RECONCILED"


def test_kill_switch_and_review_actions_are_role_gated_and_audited(ctx):
    c, t = ctx["c"], ctx["t"]
    for user in ("demo.trader", "demo.approver", "demo.researcher", "demo.reviewer"):
        assert c.post("/v1/controls/kill-switch", headers=t[user],
                      json={"active": True, "reason": "not allowed"}).status_code == 403
    assert c.post("/v1/controls/kill-switch", headers=t["demo.riskadmin"],
                  json={"active": True, "reason": "x"}).status_code == 422          # a real reason is required
    on = c.post("/v1/controls/kill-switch", headers=t["demo.riskadmin"],
                json={"active": True, "reason": "API test drill"})
    assert on.status_code == 200 and on.json()["kill_switch"]["active"] is True
    ticket = c.post(f"/v1/portfolios/{PORTFOLIO}/rebalance-proposals", headers=t["demo.trader"], json={
        "trades": [{"instrument_id": "EQ.HSBA.XLON", "side": "BUY", "quantity": "1000"}]}).json()
    assert ticket["status"] == "POLICY_REJECTED"
    assert "KILL_SWITCH_ACTIVE" in ticket["policy_decisions"][0]["reason_codes"]
    off = c.post("/v1/controls/kill-switch", headers=t["demo.riskadmin"],
                 json={"active": False, "reason": "drill complete"})
    assert off.json()["kill_switch"]["active"] is False
    events = c.get("/v1/audit/events?object_id=kill_switch", headers=t["demo.reviewer"]).json()["items"]
    assert [e["action"] for e in events][-2:] == ["kill_switch.activate", "kill_switch.resume"]
    assert c.get("/v1/audit/verify", headers=t["demo.reviewer"]).json()["chain"]["valid"] is True


def test_idempotency_key_replays_a_ticket_instead_of_creating_a_second(ctx):
    c, t = ctx["c"], ctx["t"]
    headers = dict(t["demo.trader"], **{"Idempotency-Key": "ticket-001"})
    body = {"trades": [{"instrument_id": "EQ.VOD.XLON", "side": "BUY", "quantity": "5000"}]}
    first = c.post(f"/v1/portfolios/{PORTFOLIO}/rebalance-proposals", headers=headers, json=body).json()
    second = c.post(f"/v1/portfolios/{PORTFOLIO}/rebalance-proposals", headers=headers, json=body).json()
    assert second["replayed"] is True and second["proposal"]["proposal_id"] == first["proposal"]["proposal_id"]


def test_research_jobs_are_allowlisted_bounded_and_pollable(ctx):
    c, t, p = ctx["c"], ctx["t"], ctx["p"]
    assert c.post("/v1/research/runs", headers=t["demo.approver"], json={"kind": "equity_scan"}).status_code == 403
    assert c.post("/v1/research/runs", headers=t["demo.researcher"], json={"kind": "__import__"}).status_code == 422
    assert c.post("/v1/research/runs", headers=t["demo.researcher"],
                  json={"kind": "ftse100_backtest", "parameters": {"strategy": "x" * 500}}).status_code == 422
    job = c.post("/v1/research/runs", headers=t["demo.researcher"], json={"kind": "ftse250_pairs"}).json()
    final = p.research.wait(job["job_id"])
    assert final["status"] == "SUCCEEDED"
    fetched = c.get(f"/v1/research/runs/{job['job_id']}", headers=t["demo.researcher"]).json()
    assert fetched["run"]["result"]["fingerprint"] and fetched["run"]["project"] == 17


def test_capabilities_list_all_thirty_projects_with_honest_status(ctx):
    c, t = ctx["c"], ctx["t"]
    data = c.get("/v1/capabilities", headers=t["demo.trader"]).json()
    assert [row["project_number"] for row in data["projects"]] == list(range(1, 31))
    assert {row["status"] for row in data["projects"]} == {"fixture-verified"}
    assert data["supported_modes"] == ["OFFLINE_SIMULATION"]
    assert "never implies broker connectivity" in data["note"]
    brokers = c.get("/v1/brokers", headers=t["demo.trader"]).json()
    assert sorted(b["broker_id"] for b in brokers["brokers"]) == ["ibkr", "ig", "oanda", "saxo", "trading212"]
    assert "mock" in brokers["connection"]


def test_identity_without_a_portfolio_gets_a_typed_404_not_a_500(ctx):
    c, t = ctx["c"], ctx["t"]
    for url in ("/v1/risk/reports/current", "/v1/desks/fx"):
        response = c.get(url, headers=t["demo.trader2"])
        assert response.status_code == 404, f"{url} -> {response.status_code}"
        assert response.json()["error"]["code"] == "NOT_FOUND"
    assert c.get(f"/v1/desks/fx?portfolio_id={PORTFOLIO}", headers=t["demo.trader2"]).status_code == 403
    assert c.get(f"/v1/desks/fx?portfolio_id={PORTFOLIO}", headers=t["demo.trader"]).status_code == 200


def test_a_ticket_below_the_venue_minimum_is_denied_before_approval_not_at_submission(ctx):
    """An order the router cannot route must never reach an approver (it could only be rejected later)."""
    c, t = ctx["c"], ctx["t"]
    ticket = c.post(f"/v1/portfolios/{PORTFOLIO}/rebalance-proposals", headers=t["demo.trader"], json={
        "trades": [{"instrument_id": "EQ.VOD.XLON", "side": "BUY", "quantity": "100"}]}).json()
    assert ticket["status"] == "POLICY_REJECTED"
    decision = ticket["policy_decisions"][0]
    assert "NO_ELIGIBLE_ROUTE" in decision["reason_codes"]
    finding = next(f for f in decision["findings"] if f["rule_id"].endswith("UKT-ROUTE-01/route_available"))
    assert finding["passed"] is False and "ROUTER_PRODUCED_NO_FILL" in finding["observed"]
    routable = c.post(f"/v1/portfolios/{PORTFOLIO}/rebalance-proposals", headers=t["demo.trader"], json={
        "trades": [{"instrument_id": "EQ.VOD.XLON", "side": "BUY", "quantity": "20000"}]}).json()
    assert routable["status"] == "AWAITING_APPROVAL"
    assert any(f["rule_id"].endswith("UKT-ROUTE-01/route_available") and f["passed"]
               for f in routable["policy_decisions"][0]["findings"])


def test_scenarios_and_health_expose_what_the_terminal_needs(ctx):
    c, t = ctx["c"], ctx["t"]
    scenarios = c.get("/v1/scenarios", headers=t["demo.trader"]).json()["items"]
    assert [s["scenario"] for s in scenarios] == ["golden", "adversarial"]
    assert scenarios[0]["request"].startswith("Analyse the portfolio")
    health = c.get("/v1/health").json()
    assert health["scenario_clock_london"].endswith("GMT") and health["mode"] == "OFFLINE_SIMULATION"


def test_synthetic_surveillance_replay_is_reviewer_only_idempotent_and_reviewable(ctx):
    c, t, p = ctx["c"], ctx["t"], ctx["p"]
    url = "/v1/dev/surveillance/replay-synthetic"
    for user in ("demo.trader", "demo.approver", "demo.riskadmin", "agent.copilot"):
        assert c.post(url, headers=t[user]).status_code == 403
    before = None
    with p.db.transaction() as conn:
        before = (fetch_one(conn, "SELECT COUNT(*) AS n FROM orders")["n"],
                  fetch_one(conn, "SELECT COUNT(*) AS n FROM journal_entries")["n"])
    first = c.post(url, headers=t["demo.reviewer"])
    assert first.status_code == 201 and len(first.json()["cases_opened"]) == 1
    again = c.post(url, headers=t["demo.reviewer"]).json()
    assert again["cases_opened"] == [] and again["cases_total"] == first.json()["cases_total"]
    case_id = first.json()["cases_opened"][0]
    case = c.get(f"/v1/surveillance/cases/{case_id}", headers=t["demo.reviewer"]).json()
    assert case["status"] == "OPEN" and "not a finding" in case["disclaimer"].lower()
    assert c.post(f"/v1/surveillance/cases/{case_id}/reviews", headers=t["demo.trader"],
                  json={"disposition": "CLOSED_NO_ACTION", "note": "not allowed"}).status_code == 403
    reviewed = c.post(f"/v1/surveillance/cases/{case_id}/reviews", headers=t["demo.reviewer"],
                      json={"disposition": "CLOSED_NO_ACTION", "note": "Synthetic replay; no action."})
    assert reviewed.status_code == 201 and reviewed.json()["status"] == "CLOSED_NO_ACTION"
    with p.db.transaction() as conn:
        after = (fetch_one(conn, "SELECT COUNT(*) AS n FROM orders")["n"],
                 fetch_one(conn, "SELECT COUNT(*) AS n FROM journal_entries")["n"])
    assert after == before                                   # the replay touched no order or ledger state


def test_a_platform_rejected_order_explains_itself_and_needs_no_reconciliation(tmp_path):
    from tests.support import approved, execute, orders_for
    from uk_trading.domain.models import OrderStatus

    platform = make_platform(tmp_path)
    try:
        client = TestClient(create_app(platform))
        token = {"Authorization": "Bearer " + client.post(
            "/v1/dev/session", json={"user_id": "demo.trader"}).json()["token"]}
        proposal, approval = approved(platform)
        accepted = execute(platform, proposal, approval, submit=False)
        with platform.db.transaction() as conn:
            platform.kill_switch.set(conn, platform.principal("demo.riskadmin"), active=True, reason="test",
                                     correlation_id="t")
        platform.execution.submit(accepted["order_ids"][0])
        order = orders_for(platform, proposal)[0]
        assert order.status == OrderStatus.REJECTED and order.reconciled is True
        detail = client.get(f"/v1/orders/{order.order_id}", headers=token).json()
        assert detail["rejection"]["reason"] == "KILL_SWITCH_ACTIVE" and detail["rejection"]["origin"] == "platform"
        brokers = client.get("/v1/brokers", headers=token).json()
        assert brokers["reconciliation"]["unreconciled_order_ids"] == []
    finally:
        platform.close()
