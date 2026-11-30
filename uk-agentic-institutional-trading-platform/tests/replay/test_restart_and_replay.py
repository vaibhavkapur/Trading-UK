"""C13 (crash/restart and outbox replay) and C23 (replay determinism).

A restart is modelled as a brand-new ``Platform`` over the same database
file: all in-memory state is gone and only durable state remains.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from tests.support import ACCOUNT, PORTFOLIO, approved, execute, make_platform, orders_for, reopen, state
from uk_trading.domain.models import ApprovalDecision, OrderStatus
from uk_trading.persistence.db import fetch_all, fetch_one
from uk_trading.persistence.store import export_audit, verify_audit_chain
from uk_trading.services.execution import SimulationProfile
from uk_trading.workflows.scenarios import run_scenario

pytestmark = pytest.mark.sibling
D = Decimal


def journal_for_fills(p) -> int:
    with p.db.transaction() as conn:
        return int(fetch_one(conn, "SELECT COUNT(*) AS n FROM journal_entries WHERE fill_ref IS NOT NULL")["n"])


def test_c13_restart_after_approval_before_execution(tmp_path):
    p = make_platform(tmp_path)
    proposal, approval = approved(p)
    p = reopen(p)                                            # crash while the approval is waiting
    try:
        execute(p, proposal, approval)
        order = orders_for(p, proposal)[0]
        assert order.status == OrderStatus.FILLED and order.reconciled
        assert journal_for_fills(p) == 2
    finally:
        p.close()


def test_c13_restart_after_command_accepted_before_submission(tmp_path):
    p = make_platform(tmp_path)
    proposal, approval = approved(p)
    accepted = execute(p, proposal, approval, submit=False)   # durable, reserved, never sent
    assert state(p)["held_reservations"] == 2
    p = reopen(p)
    try:
        assert orders_for(p, proposal)[0].status == OrderStatus.PENDING_SUBMIT   # the command was not lost
        outcome = p.execution.recover()
        assert outcome["submitted"] == accepted["order_ids"]
        order = orders_for(p, proposal)[0]
        assert order.status == OrderStatus.FILLED and order.reconciled
        assert journal_for_fills(p) == 2 and state(p)["held_reservations"] == 0
        assert p.execution.recover() == {"submitted": [], "marked_unknown": [], "left_working": []}
        assert journal_for_fills(p) == 2                                        # recovery is idempotent
    finally:
        p.close()


def test_c13_restart_after_send_attempt_with_no_acknowledgement(tmp_path):
    p = make_platform(tmp_path)
    proposal, approval = approved(p)
    accepted = execute(p, proposal, approval, submit=False)
    with p.db.transaction() as conn:                          # the send attempt was recorded, then the process died
        p.oms.mark_submitted(conn, accepted["order_ids"][0], broker_id="ibkr", venue_id="TRQX")
    p = reopen(p)
    try:
        outcome = p.execution.recover()
        assert outcome["marked_unknown"] == accepted["order_ids"] and outcome["submitted"] == []
        order = orders_for(p, proposal)[0]
        assert order.status == OrderStatus.UNKNOWN and state(p)["held_reservations"] == 2
        with p.db.transaction() as conn:
            assert fetch_one(conn, "SELECT COUNT(*) AS n FROM venue_sim_orders")["n"] == 0   # never resent
        closed = p.execution.reconcile(order.order_id, p.principal("demo.riskadmin"))
        assert closed.status == OrderStatus.REJECTED and state(p)["held_reservations"] == 0
    finally:
        p.close()


def test_c13_restart_during_a_partial_fill(tmp_path):
    p = make_platform(tmp_path)
    proposal, approval = approved(p)
    # The venue fills the whole order, but only the acknowledgement and first fill reach us before the crash.
    p.execution.set_profile(SimulationProfile(drop_reports_after=2))
    execute(p, proposal, approval)
    order = orders_for(p, proposal)[0]
    assert order.status == OrderStatus.PARTIALLY_FILLED and journal_for_fills(p) == 1
    p = reopen(p)
    try:
        outcome = p.execution.recover()
        assert outcome == {"submitted": [], "marked_unknown": [], "left_working": []}
        assert orders_for(p, proposal)[0].status == OrderStatus.PARTIALLY_FILLED
        recovered = p.execution.reconcile(order.order_id, p.principal("demo.riskadmin"))
        assert recovered.status == OrderStatus.FILLED and recovered.reconciled
        assert journal_for_fills(p) == 2 and state(p)["held_reservations"] == 0
        with p.db.transaction() as conn:
            assert all(v == 0 for v in p.ledger.trial_balance(conn, PORTFOLIO).values())
    finally:
        p.close()


def test_c13_crash_between_fill_commit_and_outbox_delivery(tmp_path, monkeypatch):
    p = make_platform(tmp_path)
    before = state(p)
    proposal, approval = approved(p)
    # Fills commit together with their outbox rows, but no consumer runs before the "crash".
    monkeypatch.setattr(p.dispatcher, "dispatch_pending", lambda *a, **k: 0)
    execute(p, proposal, approval)
    order = orders_for(p, proposal)[0]
    with p.db.transaction() as conn:
        pending = int(fetch_one(conn, "SELECT COUNT(*) AS n FROM outbox WHERE published_at IS NULL")["n"])
        fills = len(p.oms.fills(conn, order.order_id))
    assert order.status == OrderStatus.FILLED and fills == 2
    assert journal_for_fills(p) == 0 and pending > 0          # journal not posted yet: events are waiting
    monkeypatch.undo()
    p = reopen(p)
    try:
        p.execution.recover()                                 # restart drains the outbox
        after = state(p)
        assert journal_for_fills(p) == 2 and after["held_reservations"] == 0
        with p.db.transaction() as conn:
            fill_rows = p.oms.fills(conn, order.order_id)
            assert fetch_one(conn, "SELECT COUNT(*) AS n FROM outbox WHERE published_at IS NULL")["n"] == 0
            tca = fetch_one(conn, "SELECT COUNT(*) AS n FROM documents WHERE kind = 'tca_report'")["n"]
        spent = sum((f.gross_amount + f.fee_amount for f in fill_rows), D("0"))
        assert before["cash"]["GBP"] - after["cash"]["GBP"] == spent
        assert tca == 1
        p.execution.recover()
        p.dispatcher.dispatch_pending()
        assert journal_for_fills(p) == 2                      # redelivery never double-posts
    finally:
        p.close()


def test_c13_redelivering_every_event_changes_nothing(tmp_path):
    p = make_platform(tmp_path)
    try:
        proposal, approval = approved(p)
        execute(p, proposal, approval)
        snapshot_before = state(p)
        with p.db.transaction() as conn:
            rows = fetch_all(conn, "SELECT e.* FROM events e JOIN outbox o ON o.event_id = e.event_id ORDER BY o.seq")
            cases_before = len(p.surveillance.list_cases(conn))
        from uk_trading.persistence.store import row_to_event

        handlers_run = sum(p.dispatcher.deliver(row_to_event(row)) for row in rows)
        assert handlers_run == 0                              # every (consumer, event) pair was already processed
        assert state(p) == snapshot_before
        with p.db.transaction() as conn:
            assert len(p.surveillance.list_cases(conn)) == cases_before
            assert verify_audit_chain(export_audit(conn))["valid"]
    finally:
        p.close()


def test_c13_workflow_resumes_to_a_consistent_state_after_restart(tmp_path):
    p = make_platform(tmp_path)
    scenario = p.workflows.load_scenario("golden")
    workflow = p.workflows.start(p.principal("demo.trader"), request=scenario["request"], account_id=ACCOUNT,
                                 portfolio_id=PORTFOLIO, scenario=scenario)
    workflow_id, view = workflow["workflow_id"], workflow["proposal"]
    p = reopen(p)                                             # restart while awaiting approval
    try:
        resumed = p.workflows.get(workflow_id, p.principal("demo.trader"))
        assert resumed["state"] == "AWAITING_APPROVAL" and resumed["proposal"]["proposal_hash"] == view["proposal_hash"]
        p.workflows.decide(p.principal("demo.approver"), view["proposal"]["proposal_id"],
                           decision=ApprovalDecision.APPROVE, proposal_hash=view["proposal_hash"])
        final = p.workflows.get(workflow_id, p.principal("demo.trader"))
        assert final["state"] == "RECONCILED"
    finally:
        p.close()


def test_c23_the_golden_path_replays_to_identical_canonical_results():
    """Same inputs, configuration, seed and accepted agent outputs give byte-identical evidence."""
    first = run_scenario("DEMO-A")
    second = run_scenario("DEMO-A")
    assert first["passed"] and second["passed"]
    assert first["evidence"] == second["evidence"]
    for key in ("proposal_hash", "evidence_package_hash"):
        assert first["evidence"][key] == second["evidence"][key]
    assert first["evidence"]["agent"]["run_hash"] == second["evidence"]["agent"]["run_hash"]
    assert first["evidence"]["audit"]["head_hash"] == second["evidence"]["audit"]["head_hash"]
