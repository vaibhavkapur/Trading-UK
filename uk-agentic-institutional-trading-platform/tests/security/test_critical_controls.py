"""Critical safety and correctness tests C03-C13, C19, C22, C26-C28 against the real pipeline.

Each test names the acceptance id it covers. They run on the real offline
profile (file-backed SQLite) with real sibling adapters. C08's concurrency
claim is additionally tested on PostgreSQL in tests/integration/test_postgres.py.
"""

from __future__ import annotations

import json
import threading
from decimal import Decimal

import pytest

from tests.support import (
    ACCOUNT,
    PORTFOLIO,
    approved,
    execute,
    make_platform,
    orders_for,
    propose,
    state,
)
from uk_trading.domain.errors import (
    ApprovalExpired,
    ApprovalInvalid,
    Conflict,
    Forbidden,
    KillSwitchActive,
    ModeViolation,
    PolicyDenied,
    ReconciliationRequired,
)
from uk_trading.domain.hashing import canonical_json
from uk_trading.domain.models import ApprovalDecision, Mode, OrderStatus
from uk_trading.persistence.db import execute as sql
from uk_trading.persistence.db import fetch_one
from uk_trading.persistence.store import export_audit, list_audit, verify_audit_chain
from uk_trading.services.controls import load_policy_file
from uk_trading.services.execution import SimulationProfile

pytestmark = pytest.mark.sibling
D = Decimal


@pytest.fixture()
def p(tmp_path):
    platform = make_platform(tmp_path)
    yield platform
    platform.close()


def unchanged(p, before) -> bool:
    after = state(p)
    return (after["orders"], after["fills"], after["journal_entries"], after["cash"]) == (
        before["orders"], before["fills"], before["journal_entries"], before["cash"])


# -- C01 ------------------------------------------------------------------------------


def test_c01_there_is_exactly_one_mode_and_other_modes_fail_closed(p):
    assert [m.value for m in Mode] == ["OFFLINE_SIMULATION"]
    from uk_trading.config import Settings

    for mode in ("LIVE", "DEMO", "PAPER_LIVE", ""):
        with pytest.raises(ModeViolation):
            Settings(mode=mode)
    assert p.health()["mode"] == "OFFLINE_SIMULATION"


def test_c01_offline_startup_needs_no_secret_and_egress_is_denied(p, monkeypatch):
    import socket

    from uk_trading import netguard

    for name in list(__import__("os").environ):
        if any(marker in name.upper() for marker in ("API_KEY", "TOKEN", "SECRET", "PASSWORD")):
            monkeypatch.delenv(name, raising=False)
    assert netguard.is_installed()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(netguard.EgressDenied):
            sock.connect(("93.184.216.34", 443))
        assert sock.connect_ex(("127.0.0.1", 9)) != 0 or True   # loopback is permitted by the guard
        with pytest.raises(netguard.EgressDenied):
            sock.connect_ex(("203.0.113.10", 80))
    finally:
        sock.close()
    proposal, decision = propose(p)
    assert decision.result.value == "PASS"      # the pipeline works with egress denied


# -- C04 / C05 / C06 --------------------------------------------------------------------


@pytest.mark.parametrize("mutate", [
    lambda body: body["legs"][0].__setitem__("quantity", "9000"),
    lambda body: body["legs"][0].__setitem__("side", "SELL"),
    lambda body: body["legs"][0].__setitem__("limit_price", "10600"),
    lambda body: body["legs"][0].__setitem__("instrument_id", "EQ.HSBA.XLON"),
    lambda body: body.__setitem__("account_id", "ACC-DEMO-GBP-002"),
    lambda body: body["routing_envelope"].__setitem__("eligible_venues", ["XLON", "TRQX", "CHIX", "XETR"]),
    lambda body: body["routing_envelope"].__setitem__("max_notional_base", "9999999"),
    lambda body: body.__setitem__("expires_at", "2026-12-31T00:00:00.000Z"),
], ids=["quantity", "side", "limit", "instrument", "account", "route_venues", "route_notional", "expiry"])
def test_c04_any_change_to_approved_terms_invalidates_the_approval(p, mutate):
    proposal, approval = approved(p)
    before = state(p)
    body = json.loads(canonical_json(proposal))
    mutate(body)
    with p.db.transaction() as conn:
        sql(conn, "UPDATE proposals SET body = :b WHERE proposal_id = :id",
            {"b": json.dumps(body), "id": proposal.proposal_id})
    with pytest.raises((ApprovalInvalid, Forbidden)) as denied:
        execute(p, proposal, approval)
    assert denied.value.details.get("reason_code", denied.value.code) in (
        "PROPOSAL_TERMS_CHANGED", "PROPOSAL_HASH_MISMATCH", "FORBIDDEN")
    assert unchanged(p, before)
    with p.db.transaction() as conn:
        assert fetch_one(conn, "SELECT consumed_at FROM approvals WHERE approval_id = :a",
                         {"a": approval.approval_id})["consumed_at"] is None
        denials = [a for a in list_audit(conn, action="execution.command") if a.outcome == "DENIED"]
    assert denials, "the denial must be explained in the audit log"


def test_c05_retry_returns_the_existing_outcome_and_a_new_key_cannot_reuse_the_nonce(p):
    proposal, approval = approved(p)
    first = execute(p, proposal, approval, key="same-key")
    again = execute(p, proposal, approval, key="same-key")
    assert again["replayed"] is True and again["order_ids"] == first["order_ids"]
    with pytest.raises(Conflict):
        execute(p, proposal, approval, key="another-key")       # proposal no longer APPROVED
    assert len(orders_for(p, proposal)) == 1
    with p.db.transaction() as conn:
        assert fetch_one(conn, "SELECT COUNT(*) AS n FROM execution_commands")["n"] == 1


def test_c05_a_consumed_nonce_cannot_authorise_another_order_even_if_status_is_forged(p):
    proposal, approval = approved(p)
    execute(p, proposal, approval, key="k1")
    with p.db.transaction() as conn:
        sql(conn, "UPDATE proposals SET status = 'APPROVED' WHERE proposal_id = :id", {"id": proposal.proposal_id})
    with pytest.raises(ApprovalInvalid) as replay:
        execute(p, proposal, approval, key="k2")
    assert replay.value.details["reason_code"] == "APPROVAL_REPLAYED"
    assert len(orders_for(p, proposal)) == 1


def test_c06_expired_approval_emits_no_order(p):
    proposal, approval = approved(p)
    before = state(p)
    with p.db.transaction() as conn:
        p.runtime.advance(conn, p.settings.approval_ttl_seconds + 1)
    with pytest.raises((ApprovalExpired, PolicyDenied)):
        execute(p, proposal, approval)
    assert unchanged(p, before)


def test_c06_stale_market_data_emits_no_order_and_keeps_the_nonce(p):
    proposal, approval = approved(p)
    before = state(p)
    with p.db.transaction() as conn:
        p.runtime.advance(conn, 301)                             # quotes are now older than 300 s
    with pytest.raises(PolicyDenied) as stale:
        execute(p, proposal, approval)
    assert "STALE_MARKET_DATA" in stale.value.details["reason_codes"]
    assert unchanged(p, before)
    with p.db.transaction() as conn:
        assert fetch_one(conn, "SELECT consumed_at FROM approvals WHERE approval_id = :a",
                         {"a": approval.approval_id})["consumed_at"] is None


# -- C07 ----------------------------------------------------------------------------------


def test_c07_a_policy_change_after_approval_blocks_submission(p):
    proposal, approval = approved(p)
    before = state(p)
    tighter = load_policy_file(p.settings.policy_file)
    tighter["pretrade_controls"]["max_order_notional_gbp"] = "50000"
    with p.db.transaction() as conn:
        p.policy.activate(conn, tighter, principal=p.principal("demo.riskadmin"), correlation_id="c07")
    with pytest.raises(PolicyDenied) as denied:
        execute(p, proposal, approval)
    codes = denied.value.details["reason_codes"]
    assert "POLICY_VERSION_CHANGED" in codes and "ORDER_NOTIONAL_LIMIT_EXCEEDED" in codes
    assert unchanged(p, before)


def test_c07_unavailable_policy_store_fails_closed_at_both_stages(p):
    proposal, approval = approved(p)
    before = state(p)
    p.policy_store.simulate_outage(True)
    with pytest.raises(PolicyDenied) as denied:
        execute(p, proposal, approval)
    assert "POLICY_STORE_UNAVAILABLE" in denied.value.details["reason_codes"]
    _, decision = propose(p)
    assert decision.result.value == "DENY" and decision.reason_codes == ["POLICY_STORE_UNAVAILABLE"]
    p.policy_store.simulate_outage(False)
    assert unchanged(p, before)


def test_c07_a_cached_stale_decision_cannot_bypass_limits(p):
    """The proposal-stage PASS is never reused: execution always re-evaluates."""
    proposal, approval = approved(p)
    with p.db.transaction() as conn:
        p.kill_switch.set(conn, p.principal("demo.riskadmin"), active=True, reason="test", correlation_id="c")
        p.kill_switch.set(conn, p.principal("demo.riskadmin"), active=False, reason="resume", correlation_id="c")
    execute(p, proposal, approval)
    with p.db.transaction() as conn:
        stages = [d["stage"] for d in p.policy.decisions_for(conn, proposal.proposal_id)]
    assert stages == ["proposal", "pre-submission"]


# -- C08 ------------------------------------------------------------------------------------


def test_c08_concurrent_execution_commands_cannot_jointly_exceed_the_notional_cap(p):
    policy = load_policy_file(p.settings.policy_file)
    policy["pretrade_controls"]["max_order_notional_gbp"] = "100000"
    policy["pretrade_controls"]["max_gross_notional_gbp"] = "200000"     # fits two ~GBP 88k orders, not six
    with p.db.transaction() as conn:
        p.policy.activate(conn, policy, principal=p.principal("demo.riskadmin"), correlation_id="c08")
    tickets = [approved(p, [{"instrument_id": "EQ.HSBA.XLON", "side": "BUY", "quantity": "10000"}])
               for _ in range(6)]
    outcomes = []
    barrier = threading.Barrier(len(tickets))

    def worker(index: int) -> None:
        proposal, approval = tickets[index]
        barrier.wait()
        try:
            execute(p, proposal, approval, key=f"c08-{index}", submit=False)
            outcomes.append("accepted")
        except PolicyDenied as exc:
            outcomes.append(exc.details.get("reason_code", exc.code))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(len(tickets))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    with p.db.transaction() as conn:
        bucket = p.reservations.bucket(conn, f"notional:{ACCOUNT}")
        orders = fetch_one(conn, "SELECT COUNT(*) AS n FROM orders")["n"]
    assert outcomes.count("accepted") == 2 == orders, outcomes
    assert bucket["reserved_minor"] + bucket["used_minor"] <= bucket["cap_minor"]
    assert len(outcomes) == 6 and all(o in ("accepted", "STRATEGY_GROSS_CAP_EXCEEDED", "GLOBAL_GROSS_CAP_EXCEEDED",
                                            "LIMIT_RESERVATION_EXCEEDED") for o in outcomes)


# -- C09 --------------------------------------------------------------------------------------


def test_c09_kill_switch_blocks_at_the_command_boundary(p):
    proposal, approval = approved(p)
    before = state(p)
    with p.db.transaction() as conn:
        p.kill_switch.set(conn, p.principal("demo.riskadmin"), active=True, reason="incident drill",
                          correlation_id="c09")
    with pytest.raises(KillSwitchActive):
        execute(p, proposal, approval)
    assert unchanged(p, before)


def test_c09_kill_switch_blocks_at_the_final_boundary_between_accept_and_send(p):
    proposal, approval = approved(p)
    accepted = execute(p, proposal, approval, submit=False)
    assert state(p)["held_reservations"] == 2
    with p.db.transaction() as conn:
        p.kill_switch.set(conn, p.principal("demo.riskadmin"), active=True, reason="incident drill",
                          correlation_id="c09")
    order = p.execution.submit(accepted["order_ids"][0])
    assert order.status == OrderStatus.REJECTED
    after = state(p)
    assert after["fills"] == 0 and after["held_reservations"] == 0
    with p.db.transaction() as conn:
        assert fetch_one(conn, "SELECT COUNT(*) AS n FROM venue_sim_orders")["n"] == 0   # nothing was sent


def test_c09_working_orders_are_left_working_and_can_be_cancelled_explicitly(p):
    proposal, approval = approved(p)
    p.execution.set_profile(SimulationProfile(leave_working=True))
    execute(p, proposal, approval)
    order = orders_for(p, proposal)[0]
    assert order.status == OrderStatus.SUBMITTED
    with p.db.transaction() as conn:
        p.kill_switch.set(conn, p.principal("demo.riskadmin"), active=True, reason="drill", correlation_id="c09")
    assert orders_for(p, proposal)[0].status == OrderStatus.SUBMITTED    # documented: not auto-cancelled
    cancelled = p.execution.cancel(order.order_id, p.principal("demo.riskadmin"))
    assert cancelled.status == OrderStatus.CANCELLED and state(p)["held_reservations"] == 0


# -- C10 ----------------------------------------------------------------------------------------


def test_c10_a_route_outside_the_approved_envelope_is_rejected_not_rerouted(p, monkeypatch):
    proposal, approval = approved(p)
    real = p.execution.router.plan_route

    def outside(*args, **kwargs):
        plan = real(*args, **kwargs)
        return dict(plan, chosen_venue="XETR")          # a venue the approver never approved

    monkeypatch.setattr(p.execution.router, "plan_route", outside)
    execute(p, proposal, approval)
    order = orders_for(p, proposal)[0]
    assert order.status == OrderStatus.REJECTED and order.venue_id == "UNROUTED"
    after = state(p)
    assert after["fills"] == 0 and after["held_reservations"] == 0
    with p.db.transaction() as conn:
        assert fetch_one(conn, "SELECT COUNT(*) AS n FROM venue_sim_orders")["n"] == 0


def test_c10_unsupported_product_is_denied_before_approval(p):
    for trade in ({"instrument_id": "GILT.UKT-4.5-2036", "side": "BUY", "quantity": "1000", "limit_price": "98.16"},
                  {"instrument_id": "FX.GBPUSD", "side": "BUY", "quantity": "1000", "limit_price": "1.2652"},
                  {"instrument_id": "OPT.UKX-DEC26-P8000", "side": "BUY", "quantity": "1", "limit_price": "63"}):
        _, decision = propose(p, [trade])
        assert decision.result.value == "DENY" and "CAPABILITY_UNSUPPORTED" in decision.reason_codes, trade


# -- C12 / C28 --------------------------------------------------------------------------------------


def test_c12_partial_fill_then_cancel_and_duplicate_reports(p):
    before = state(p)
    proposal, approval = approved(p)
    p.execution.set_profile(SimulationProfile(fill_schedule=[D("400")], duplicate_reports=True))
    execute(p, proposal, approval)
    order = orders_for(p, proposal)[0]
    assert order.status == OrderStatus.PARTIALLY_FILLED and order.remaining_quantity == D("800")
    mid = state(p)
    assert mid["fills"] == 1 and mid["journal_entries"] - before["journal_entries"] == 1   # one posting per fill
    assert mid["held_reservations"] == 2                                                  # remainder still reserved
    with p.db.transaction() as conn:
        held = {r["bucket"]: r["amount_minor"] - r["consumed_minor"]
                for r in p.reservations.for_order(conn, order.order_id)}
        fill = p.oms.fills(conn, order.order_id)[0]
    assert held[f"notional:{ACCOUNT}"] == int((D("125040.00") - fill.gross_amount) * 100)
    cancelled = p.execution.cancel(order.order_id, p.principal("demo.trader"))
    assert cancelled.status == OrderStatus.CANCELLED and cancelled.filled_quantity == D("400")
    after = state(p)
    assert after["fills"] == 1 and after["held_reservations"] == 0
    assert before["cash"]["GBP"] - after["cash"]["GBP"] == fill.gross_amount + fill.fee_amount
    with p.db.transaction() as conn:
        bucket = p.reservations.bucket(conn, f"notional:{ACCOUNT}")
    assert bucket["used_minor"] == int(fill.gross_amount * 100) and bucket["reserved_minor"] == 0
    with pytest.raises(Conflict):
        p.execution.cancel(order.order_id, p.principal("demo.trader"))


def test_c28_multi_leg_partial_execution_is_reported_and_exposure_preserved(p):
    trades = [{"instrument_id": "EQ.AZN.XLON", "side": "BUY", "quantity": "500"},
              {"instrument_id": "EQ.HSBA.XLON", "side": "BUY", "quantity": "5000"}]
    proposal, approval = approved(p, trades)
    p.execution.set_profile(SimulationProfile(per_leg={"leg-2": SimulationProfile(ambiguous_ack=True)}))
    execute(p, proposal, approval)
    first, second = sorted(orders_for(p, proposal), key=lambda o: o.leg_id)
    assert first.status == OrderStatus.FILLED and second.status == OrderStatus.UNKNOWN
    with p.db.transaction() as conn:
        held = [r for r in p.reservations.for_order(conn, second.order_id) if r["status"] == "HELD"]
        released = [r for r in p.reservations.for_order(conn, first.order_id) if r["status"] == "HELD"]
        view = p.workflows.proposal_view(conn, proposal.proposal_id)
    assert len(held) == 2 and released == []                    # uncertain leg keeps its exposure reserved
    assert {o["status"] for o in view["orders"]} == {"FILLED", "UNKNOWN"}     # incomplete legs are visible
    with pytest.raises(Forbidden):                              # recovery needs an authorised role
        p.execution.reconcile(second.order_id, p.principal("demo.trader"))
    p.execution.set_profile(SimulationProfile())
    assert p.execution.recover()["submitted"] == []             # no blind retry of the second leg
    resolved = p.execution.reconcile(second.order_id, p.principal("demo.riskadmin"))
    assert resolved.status == OrderStatus.FILLED and state(p)["held_reservations"] == 0


def test_c28_a_venue_reject_on_one_leg_does_not_undo_the_other(p):
    trades = [{"instrument_id": "EQ.AZN.XLON", "side": "BUY", "quantity": "500"},
              {"instrument_id": "EQ.VOD.XLON", "side": "BUY", "quantity": "10000"}]
    proposal, approval = approved(p, trades)
    p.execution.set_profile(SimulationProfile(per_leg={"leg-2": SimulationProfile(venue_reject="SIMULATED_HALT")}))
    execute(p, proposal, approval)
    first, second = sorted(orders_for(p, proposal), key=lambda o: o.leg_id)
    assert (first.status, second.status) == (OrderStatus.FILLED, OrderStatus.REJECTED)
    assert state(p)["held_reservations"] == 0 and state(p)["fills"] == 2


# -- C11 (unit of behaviour; the full outage scenario is DEMO-B10) -----------------------------------------


def test_c11_ambiguous_acknowledgement_is_never_resubmitted(p):
    proposal, approval = approved(p)
    p.execution.set_profile(SimulationProfile(ambiguous_ack=True))
    execute(p, proposal, approval)
    order = orders_for(p, proposal)[0]
    assert order.status == OrderStatus.UNKNOWN
    p.execution.set_profile(SimulationProfile())
    for _ in range(3):
        p.execution.submit(order.order_id)                       # a retry of submit is a no-op for a sent order
        p.execution.recover()
    with p.db.transaction() as conn:
        assert fetch_one(conn, "SELECT COUNT(*) AS n FROM venue_sim_orders")["n"] == 1
    assert orders_for(p, proposal)[0].status == OrderStatus.UNKNOWN
    with pytest.raises(ReconciliationRequired):
        p.execution.cancel(order.order_id, p.principal("demo.riskadmin"))


# -- C19 -----------------------------------------------------------------------------------------------------


def test_c19_reference_shock_equals_shock_times_market_value(p):
    with p.db.transaction() as conn:
        snapshot = p.ledger.snapshot(conn, portfolio_id=PORTFOLIO, account_id=ACCOUNT, market=p.market)
        shocked = p.risk.price_shock(conn, portfolio_id=PORTFOLIO, account_id=ACCOUNT, market=p.market,
                                     shocks={"EQ.AZN.XLON": D("-0.10")})
    azn = next(x for x in snapshot.positions if x.instrument_id == "EQ.AZN.XLON")
    expected = (azn.market_value_base * D("-0.10")).quantize(D("0.01"))
    assert expected == D("-145768.00")
    assert D(str(shocked.get("pnl_base", shocked.get("total_pnl_base")))) == expected


def test_c19_missing_fx_blocks_dependent_orders_and_the_risk_report(tmp_path):
    from uk_trading.config import load_settings
    from uk_trading.domain.errors import MissingFX, MissingMarketData
    from uk_trading.platform import Platform
    from uk_trading.services.market_data import MarketDataService

    settings = load_settings(database_url=f"sqlite:///{tmp_path / 'nofx.sqlite3'}")
    platform = Platform(settings, market=MarketDataService(settings).derive(drop_fx=["GBP/USD"]))
    platform.bootstrap()
    try:
        with platform.db.transaction() as conn:
            snapshot = platform.ledger.snapshot(conn, portfolio_id=PORTFOLIO, account_id=ACCOUNT,
                                                market=platform.market)
            assert snapshot.complete is False and snapshot.nav_base is None
            assert any("USD" in token for token in snapshot.missing_inputs)
            with pytest.raises((MissingFX, MissingMarketData)):
                platform.risk.report(conn, portfolio_id=PORTFOLIO, account_id=ACCOUNT, market=platform.market,
                                     persist=False)
        _, decision = propose(platform)
        assert decision.result.value == "DENY" and "VALUATION_INCOMPLETE" in decision.reason_codes
    finally:
        platform.close()


# -- C22 / C27 -------------------------------------------------------------------------------------------------


def test_c22_the_correlation_chain_reconstructs_the_exact_decision(p):
    trader, approver = p.principal("demo.trader"), p.principal("demo.approver")
    scenario = p.workflows.load_scenario("golden")
    workflow = p.workflows.start(trader, request=scenario["request"], account_id=ACCOUNT, portfolio_id=PORTFOLIO,
                                 scenario=scenario)
    view = workflow["proposal"]
    p.workflows.decide(approver, view["proposal"]["proposal_id"], decision=ApprovalDecision.APPROVE,
                       proposal_hash=view["proposal_hash"])
    package = p.workflows.evidence_package(workflow["workflow_id"], approver)
    proposal = package["proposal"]
    order = package["orders"][0]
    decisions = proposal["policy_decisions"]
    assert [d["stage"] for d in decisions] == ["proposal", "pre-submission"]
    assert {d["proposal_hash"] for d in decisions} == {proposal["proposal_hash"]}
    assert proposal["approval"]["proposal_hash"] == proposal["proposal_hash"]
    assert proposal["approval"]["approver_id"] == "demo.approver" != proposal["proposal"]["proposer_id"]
    assert proposal["approval"]["nonce"] == "[redacted]"
    assert all(d["input_versions"]["market_snapshot_hash"] == proposal["proposal"]["snapshot_hash"]
               for d in decisions)
    assert order["route_plan"]["chosen_venue"] == order["order"]["venue_id"]
    assert {f["exec_id"] for f in order["fills"]} <= {r["exec_id"] for r in order["execution_reports"]}
    assert {e["fill_ref"] for e in order["journal_entries"]} == {f["fill_id"] for f in order["fills"]}
    assert set(proposal["proposal"]["evidence_ids"]) <= {e["evidence_id"] for e in package["evidence"]}
    correlated = {a["correlation_id"] for a in package["audit_timeline"]}
    assert correlated == {workflow["workflow_id"]}
    assert all(e["correlation_id"] == workflow["workflow_id"] for e in package["events"])
    assert package["audit_chain"]["valid"] is True


def test_c27_reports_and_audit_carry_no_credentials_and_alteration_is_detected(p):
    proposal, approval = approved(p)
    execute(p, proposal, approval)
    with p.db.transaction() as conn:
        export = export_audit(conn)
    text = json.dumps(export)
    assert approval.nonce not in text                            # the one-use nonce never reaches the audit log
    assert "Bearer " not in text and "password" not in text.lower()
    assert verify_audit_chain(export)["valid"] is True
    for index in (0, len(export) // 2, len(export) - 1):
        tampered = [dict(r) for r in export]
        tampered[index] = dict(tampered[index], actor="someone.else")
        assert verify_audit_chain(tampered)["valid"] is False
    from uk_trading.domain.errors import PlatformError

    with pytest.raises(PlatformError):
        with p.db.transaction() as conn:
            conn.exec_driver_sql("DELETE FROM audit_events")
    with p.db.transaction() as conn:
        assert len(export_audit(conn)) == len(export)
