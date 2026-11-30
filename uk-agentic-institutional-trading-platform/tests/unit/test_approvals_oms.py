"""Hash-bound one-use approvals (C04, C05, C06) and OMS report handling (C12)."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from tests.helpers import CLOCK, make_instrument, make_order, make_proposal
from uk_trading.domain.errors import (
    ApprovalExpired,
    ApprovalInvalid,
    Conflict,
    Forbidden,
    ReconciliationRequired,
    ValidationFailure,
)
from uk_trading.domain.models import ApprovalDecision, ExecutionReport, OrderStatus, Role, Side
from uk_trading.persistence.db import execute, fetch_one
from uk_trading.persistence.store import list_audit
from uk_trading.services.approvals import (
    PROPOSAL_AWAITING_APPROVAL,
    PROPOSAL_EXPIRED,
    ApprovalService,
    ProposalRepository,
)
from uk_trading.services.oms import APPLIED, DUPLICATE, OrderManagementSystem, assert_transition
from uk_trading.services.security import AuthService

AZN = make_instrument(instrument_id="EQ.AZN.XLON", symbol="AZN", tick_size=Decimal("2"),
                      venue_ids={"XLON": "AZN.L", "ibkr": "AZN"})


@pytest.fixture()
def auth(settings):
    return AuthService(settings.configs / "dev-identities.yaml", secret=b"unit")


@pytest.fixture()
def services(settings, runtime):
    proposals = ProposalRepository(runtime)
    return proposals, ApprovalService(settings, runtime, proposals)


def _save(db, proposals, proposal=None):
    proposal = proposal or make_proposal(AZN)
    with db.transaction() as conn:
        proposals.save(conn, proposal, workflow_id=None, status=PROPOSAL_AWAITING_APPROVAL)
    return proposal


def _approve(db, approvals, auth, proposal, user="demo.approver", decision=ApprovalDecision.APPROVE, hash_=None):
    with db.transaction() as conn:
        return approvals.decide(conn, auth.principal(user), proposal.proposal_id, decision=decision,
                                proposal_hash=hash_ or proposal.proposal_hash())


def test_independent_approver_binds_exact_hash(db, services, auth):
    proposals, approvals = services
    proposal = _save(db, proposals)
    approval = _approve(db, approvals, auth, proposal)
    assert approval.proposal_hash == proposal.proposal_hash()
    assert approval.approver_id == "demo.approver" and approval.approver_role == Role.APPROVER
    with db.transaction() as conn:
        assert proposals.row(conn, proposal.proposal_id)["status"] == "APPROVED"
        actions = [(a.action, a.outcome) for a in list_audit(conn)]
    assert ("proposal.approval", "APPROVE") in actions


def test_proposer_cannot_approve_own_proposal_and_wrong_roles_are_denied(db, services, auth):
    proposals, approvals = services
    proposal = _save(db, proposals, make_proposal(AZN, proposer_id="demo.approver"))
    with pytest.raises(Forbidden) as self_approval:
        _approve(db, approvals, auth, proposal)
    assert self_approval.value.details["reason_code"] == "SELF_APPROVAL_FORBIDDEN"
    other = _save(db, proposals, make_proposal(AZN, proposal_id="prop-test-2"))
    for user in ("demo.trader", "demo.researcher", "demo.riskadmin", "demo.reviewer", "agent.copilot"):
        with pytest.raises(Forbidden):
            _approve(db, approvals, auth, other, user=user)
    with pytest.raises(Forbidden):          # approver scoped to a different account
        _approve(db, approvals, auth, other, user="demo.approver2")


@pytest.mark.parametrize("change", [
    {"account_id": "ACC-DEMO-GBP-002"},
    {"expires_at": CLOCK + timedelta(hours=5)},
    {"policy_version": "pol-other"},
    {"snapshot_hash": "1" * 64},
])
def test_any_changed_term_changes_the_hash(change):
    base = make_proposal(AZN)
    assert base.model_copy(update=change).proposal_hash() != base.proposal_hash()


@pytest.mark.parametrize("leg_change", [
    {"quantity": Decimal("1501")}, {"side": Side.SELL}, {"limit_price": Decimal("10416")},
    {"instrument_id": "EQ.HSBA.XLON"},
])
def test_changed_leg_or_route_bounds_change_the_hash(leg_change):
    base = make_proposal(AZN)
    leg = base.legs[0].model_copy(update=leg_change)
    assert base.model_copy(update={"legs": [leg]}).proposal_hash() != base.proposal_hash()
    envelope = base.routing_envelope.model_copy(update={"eligible_venues": ["XLON", "TRQX"]})
    assert base.model_copy(update={"routing_envelope": envelope}).proposal_hash() != base.proposal_hash()


def test_approval_of_different_terms_is_rejected(db, services, auth):
    proposals, approvals = services
    proposal = _save(db, proposals)
    altered = proposal.model_copy(update={"estimated_notional_base": Decimal("1")})
    with pytest.raises(ApprovalInvalid) as mismatch:
        _approve(db, approvals, auth, proposal, hash_=altered.proposal_hash())
    assert mismatch.value.details["reason_code"] == "PROPOSAL_HASH_MISMATCH"


def test_tampered_stored_terms_invalidate_the_approval_at_execution(db, services, auth, runtime):
    proposals, approvals = services
    proposal = _save(db, proposals)
    approval = _approve(db, approvals, auth, proposal)
    bigger = proposal.model_copy(update={"legs": [proposal.legs[0].model_copy(update={"quantity": Decimal("9000")})]})
    with db.transaction() as conn:
        from uk_trading.domain.hashing import canonical_json
        execute(conn, "UPDATE proposals SET body = :b WHERE proposal_id = :id",
                {"b": canonical_json(bigger), "id": proposal.proposal_id})
    with pytest.raises(ApprovalInvalid) as changed:
        with db.transaction() as conn:
            proposals.load(conn, proposal.proposal_id)
    assert changed.value.details["reason_code"] == "PROPOSAL_TERMS_CHANGED"
    # Even if the stored hash is rewritten too, the approval still covers the old terms.
    with pytest.raises(ApprovalInvalid) as stale:
        with db.transaction() as conn:
            approvals.verify_and_consume(conn, bigger, approval_id=approval.approval_id, nonce=approval.nonce,
                                         command_id="cmd-1")
    assert stale.value.details["reason_code"] == "PROPOSAL_HASH_MISMATCH"


def test_nonce_is_single_use(db, services, auth):
    proposals, approvals = services
    proposal = _save(db, proposals)
    approval = _approve(db, approvals, auth, proposal)
    with db.transaction() as conn:
        approvals.verify_and_consume(conn, proposal, approval_id=approval.approval_id, nonce=approval.nonce,
                                     command_id="cmd-1")
    with pytest.raises(ApprovalInvalid) as replay:
        with db.transaction() as conn:
            approvals.verify_and_consume(conn, proposal, approval_id=approval.approval_id, nonce=approval.nonce,
                                         command_id="cmd-2")
    assert replay.value.details["reason_code"] == "APPROVAL_REPLAYED"
    assert replay.value.details["consumed_by_command"] == "cmd-1"


def test_wrong_nonce_rejection_and_second_decision_conflict(db, services, auth):
    proposals, approvals = services
    proposal = _save(db, proposals)
    approval = _approve(db, approvals, auth, proposal)
    with pytest.raises(ApprovalInvalid):
        with db.transaction() as conn:
            approvals.verify_and_consume(conn, proposal, approval_id=approval.approval_id, nonce="guess",
                                         command_id="cmd-1")
    with pytest.raises(Conflict):
        _approve(db, approvals, auth, proposal)


def test_rejected_proposal_cannot_be_executed(db, services, auth):
    proposals, approvals = services
    proposal = _save(db, proposals)
    rejection = _approve(db, approvals, auth, proposal, decision=ApprovalDecision.REJECT)
    with pytest.raises(ApprovalInvalid) as not_approved:
        with db.transaction() as conn:
            approvals.verify_and_consume(conn, proposal, approval_id=rejection.approval_id, nonce=rejection.nonce,
                                         command_id="cmd-1")
    assert not_approved.value.details["reason_code"] == "NOT_APPROVED"


def test_expired_proposal_and_expired_approval(db, services, auth, runtime):
    proposals, approvals = services
    short = _save(db, proposals, make_proposal(AZN, proposal_id="prop-short", expires_in_seconds=60))
    with db.transaction() as conn:
        runtime.advance(conn, 61)
    with pytest.raises(ApprovalExpired):
        _approve(db, approvals, auth, short)
    with db.transaction() as conn:
        assert proposals.row(conn, "prop-short")["status"] in (PROPOSAL_AWAITING_APPROVAL, PROPOSAL_EXPIRED)
    live = _save(db, proposals, make_proposal(AZN, proposal_id="prop-live", created_at=CLOCK + timedelta(seconds=61),
                                              expires_in_seconds=7200))
    approval = _approve(db, approvals, auth, live)
    with db.transaction() as conn:
        runtime.advance(conn, 901)          # approval TTL is 900 s
    with pytest.raises(ApprovalExpired):
        with db.transaction() as conn:
            approvals.verify_and_consume(conn, live, approval_id=approval.approval_id, nonce=approval.nonce,
                                         command_id="cmd-1")
    with db.transaction() as conn:
        assert fetch_one(conn, "SELECT consumed_at FROM approvals WHERE approval_id = :a",
                         {"a": approval.approval_id})["consumed_at"] is None


# -- OMS ------------------------------------------------------------------------


def _report(order, seq, exec_type, last_qty="0", price=None, cum="0", **kw):
    return ExecutionReport(
        exec_id=kw.pop("exec_id", f"exec-{order.client_order_id}-{seq}"), order_id=order.order_id,
        client_order_id=order.client_order_id, broker_id="ibkr", venue_id="XLON", sequence=seq,
        exec_type=exec_type, last_quantity=Decimal(last_qty), last_price=Decimal(price) if price else None,
        cumulative_quantity=Decimal(cum), leaves_quantity=order.quantity - Decimal(cum), quote_unit="GBX",
        fee_amount=Decimal(kw.pop("fee", "0")), fee_currency="GBP", settlement_currency="GBP",
        executed_at=CLOCK, source="unit-test", **kw,
    )


@pytest.fixture()
def oms_order(db, runtime, services):
    proposals, _ = services
    _save(db, proposals)
    oms = OrderManagementSystem(runtime)
    order = make_order(AZN, broker_id="ibkr", venue_id="XLON", quantity="1500", limit_price="10414")
    with db.transaction() as conn:
        oms.create(conn, order)
        oms.mark_submitted(conn, order.order_id, broker_id="ibkr", venue_id="XLON")
    return oms, order


def test_partial_then_full_fill_with_exact_gbp_amounts(db, oms_order):
    oms, order = oms_order
    with db.transaction() as conn:
        assert oms.apply_execution_report(conn, _report(order, 1, "NEW"), AZN) == APPLIED
        assert oms.apply_execution_report(conn, _report(order, 2, "PARTIAL_FILL", "600", "10412", "600", fee="5.00"), AZN) == APPLIED
        assert oms.get(conn, order.order_id).status == OrderStatus.PARTIALLY_FILLED
        assert oms.get(conn, order.order_id).remaining_quantity == Decimal("900")
        assert oms.apply_execution_report(conn, _report(order, 3, "FILL", "900", "10414", "1500", fee="7.50"), AZN) == APPLIED
        final = oms.get(conn, order.order_id)
        fills = oms.fills(conn, order.order_id)
    assert final.status == OrderStatus.FILLED and final.filled_quantity == Decimal("1500")
    assert [f.gross_amount for f in fills] == [Decimal("62472.00"), Decimal("93726.00")]   # GBX -> GBP
    assert sum(f.gross_amount for f in fills) == Decimal("156198.00")


def test_duplicate_execution_report_creates_no_second_fill(db, oms_order):
    oms, order = oms_order
    partial = _report(order, 2, "PARTIAL_FILL", "600", "10412", "600")
    with db.transaction() as conn:
        oms.apply_execution_report(conn, _report(order, 1, "NEW"), AZN)
        assert oms.apply_execution_report(conn, partial, AZN) == APPLIED
        assert oms.apply_execution_report(conn, partial, AZN) == DUPLICATE
        assert oms.apply_execution_report(conn, partial, AZN) == DUPLICATE
        assert len(oms.fills(conn, order.order_id)) == 1
        assert oms.get(conn, order.order_id).filled_quantity == Decimal("600")
        assert oms.counts(conn)["fills"] == 1


def test_out_of_order_or_inconsistent_reports_require_reconciliation(db, oms_order):
    oms, order = oms_order
    with db.transaction() as conn:
        oms.apply_execution_report(conn, _report(order, 1, "NEW"), AZN)
    # The final fill arrives before the partial fill: cumulative does not match recorded state.
    with pytest.raises(ReconciliationRequired):
        with db.transaction() as conn:
            oms.apply_execution_report(conn, _report(order, 3, "FILL", "900", "10414", "1500"), AZN)
    # Overfill.
    with pytest.raises(ReconciliationRequired):
        with db.transaction() as conn:
            oms.apply_execution_report(conn, _report(order, 2, "FILL", "1600", "10412", "1600"), AZN)
    # Fill through the limit price.
    with pytest.raises(ReconciliationRequired):
        with db.transaction() as conn:
            oms.apply_execution_report(conn, _report(order, 2, "PARTIAL_FILL", "600", "10416", "600"), AZN)
    # A different report reusing a sequence number.
    with pytest.raises(ReconciliationRequired):
        with db.transaction() as conn:
            oms.apply_execution_report(conn, _report(order, 1, "NEW", exec_id="exec-other"), AZN)
    with pytest.raises(ValidationFailure):
        with db.transaction() as conn:
            oms.apply_execution_report(
                conn, _report(order, 2, "PARTIAL_FILL", "600", "104.12", "600").model_copy(update={"quote_unit": "GBP"}), AZN)
    with db.transaction() as conn:
        assert oms.fills(conn, order.order_id) == []
        assert oms.get(conn, order.order_id).status == OrderStatus.SUBMITTED


def test_partial_fill_then_cancel_keeps_filled_quantity(db, oms_order):
    oms, order = oms_order
    with db.transaction() as conn:
        oms.apply_execution_report(conn, _report(order, 1, "NEW"), AZN)
        oms.apply_execution_report(conn, _report(order, 2, "PARTIAL_FILL", "600", "10412", "600"), AZN)
        oms.apply_execution_report(conn, _report(order, 3, "CANCELLED", cum="600"), AZN)
        final = oms.get(conn, order.order_id)
    assert final.status == OrderStatus.CANCELLED and final.filled_quantity == Decimal("600")
    with pytest.raises(ReconciliationRequired):     # nothing may be applied to a terminal order
        with db.transaction() as conn:
            oms.apply_execution_report(conn, _report(order, 4, "FILL", "900", "10414", "1500"), AZN)


def test_unknown_is_not_terminal_and_blocks_reconciled_flag(db, oms_order):
    oms, order = oms_order
    with db.transaction() as conn:
        unknown = oms.mark_unknown(conn, order.order_id, reason="ambiguous acknowledgement")
        assert unknown.status == OrderStatus.UNKNOWN
        with pytest.raises(ReconciliationRequired):
            oms.mark_reconciled(conn, order.order_id, observation={})
        oms.apply_execution_report(conn, _report(order, 1, "NEW"), AZN)        # verified broker status
        assert oms.get(conn, order.order_id).status == OrderStatus.SUBMITTED
        oms.apply_execution_report(conn, _report(order, 2, "FILL", "1500", "10414", "1500"), AZN)
        assert oms.mark_reconciled(conn, order.order_id, observation={"cumulative_quantity": "1500"}).reconciled


def test_illegal_transitions_are_rejected():
    assert_transition(OrderStatus.SUBMITTED, OrderStatus.UNKNOWN)
    for source in (OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED):
        for target in OrderStatus:
            with pytest.raises(Conflict):
                assert_transition(source, target)
    with pytest.raises(Conflict):
        assert_transition(OrderStatus.PENDING_SUBMIT, OrderStatus.FILLED)


def test_client_order_id_is_unique(db, oms_order, runtime):
    oms, order = oms_order
    with pytest.raises(Conflict):
        with db.transaction() as conn:
            oms.create(conn, order.model_copy(update={"order_id": "ord-other", "leg_id": "leg-2"}))
