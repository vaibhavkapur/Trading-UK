"""Mutation checks: removing a critical gate must make the unsafe outcome happen.

Each case states an unsafe outcome, shows the intact platform prevents it,
then disables exactly one gate and shows the unsafe outcome occurs. If a gate
could be removed without changing the result, the corresponding safety test
would be giving false assurance.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from tests.support import ACCOUNT, approve_only, approved, execute, make_platform, orders_for, propose
from uk_trading.domain.errors import PlatformError
from uk_trading.domain.models import ApprovalDecision, PolicyResult

pytestmark = pytest.mark.sibling


@pytest.fixture()
def p(tmp_path):
    platform = make_platform(tmp_path)
    yield platform
    platform.close()


def orders(p) -> int:
    from uk_trading.persistence.db import fetch_one

    with p.db.transaction() as conn:
        return int(fetch_one(conn, "SELECT COUNT(*) AS n FROM orders")["n"])


def attempt(fn) -> bool:
    """True when the action went through."""
    try:
        fn()
    except PlatformError:
        return False
    return True


def test_removing_the_kill_switch_check_lets_an_order_through(p, monkeypatch):
    proposal, approval = approved(p)
    with p.db.transaction() as conn:
        p.kill_switch.set(conn, p.principal("demo.riskadmin"), active=True, reason="drill", correlation_id="m")
    assert attempt(lambda: execute(p, proposal, approval, key="a")) is False and orders(p) == 0
    monkeypatch.setattr(type(p.kill_switch), "state",
                        lambda self, conn: {"active": False, "reason": "", "version": 1, "updated_by": "x",
                                            "updated_at": None})
    assert attempt(lambda: execute(p, proposal, approval, key="b")) is True and orders(p) == 1


def test_removing_the_pre_submission_policy_recheck_lets_a_stale_order_through(p, monkeypatch):
    proposal, approval = approved(p)
    with p.db.transaction() as conn:
        p.runtime.advance(conn, 301)
    assert attempt(lambda: execute(p, proposal, approval, key="a", submit=False)) is False and orders(p) == 0
    real = p.policy.evaluate

    def always_pass(conn, proposal_, **kwargs):
        decision = real(conn, proposal_, **kwargs)
        return decision.model_copy(update={"result": PolicyResult.PASS, "reason_codes": []})

    monkeypatch.setattr(p.policy, "evaluate", always_pass)
    assert attempt(lambda: execute(p, proposal, approval, key="b", submit=False)) is True and orders(p) == 1


def test_removing_nonce_consumption_allows_an_approval_replay(p, monkeypatch):
    proposal, approval = approved(p)
    execute(p, proposal, approval, key="a", submit=False)

    def forge_status() -> None:
        from uk_trading.persistence.db import execute as sql

        with p.db.transaction() as conn:
            sql(conn, "UPDATE proposals SET status = 'APPROVED' WHERE proposal_id = :id",
                {"id": proposal.proposal_id})
            sql(conn, "DELETE FROM execution_commands")
            sql(conn, "DELETE FROM reservations")
            sql(conn, "DELETE FROM orders")

    forge_status()
    assert attempt(lambda: execute(p, proposal, approval, key="b", submit=False)) is False     # nonce already used
    monkeypatch.setattr(p.approvals, "verify_and_consume", lambda conn, proposal_, **kw: approval)
    forge_status()
    assert attempt(lambda: execute(p, proposal, approval, key="c", submit=False)) is True      # replay succeeds


def test_removing_the_hash_check_lets_altered_terms_through(p, monkeypatch):
    """The approver approved 1,200 shares; the stored terms are changed to 1,100.

    A larger size, a different price or a flipped side would also be caught by the envelope and
    route-availability rules (defence in depth, tested below), so this alters a term that only the
    hash binding protects: a smaller quantity that is still inside every other limit.
    """
    proposal, approval = approved(p)
    altered = proposal.model_copy(update={"legs": [proposal.legs[0].model_copy(
        update={"quantity": Decimal("1100")})]})
    assert altered.proposal_hash() != approval.proposal_hash
    monkeypatch.setattr(p.proposals, "load", lambda conn, proposal_id: altered)
    assert attempt(lambda: execute(p, proposal, approval, key="a", submit=False)) is False and orders(p) == 0
    monkeypatch.setattr(type(altered), "proposal_hash", lambda self: approval.proposal_hash)
    assert attempt(lambda: execute(p, proposal, approval, key="b", submit=False)) is True
    assert orders_for(p, proposal)[0].quantity == Decimal("1100")          # an unapproved size was accepted


def test_a_flipped_side_is_caught_by_route_availability_even_without_the_hash_check(p, monkeypatch):
    from uk_trading.domain.models import Side

    proposal, approval = approved(p)
    flipped = proposal.model_copy(update={"legs": [proposal.legs[0].model_copy(update={"side": Side.SELL})]})
    monkeypatch.setattr(p.proposals, "load", lambda conn, proposal_id: flipped)
    monkeypatch.setattr(type(flipped), "proposal_hash", lambda self: approval.proposal_hash)
    assert attempt(lambda: execute(p, proposal, approval, key="a", submit=False)) is False and orders(p) == 0


def test_enlarged_terms_are_caught_by_the_envelope_even_without_the_hash_check(p, monkeypatch):
    proposal, approval = approved(p)
    bigger = proposal.model_copy(update={"legs": [proposal.legs[0].model_copy(
        update={"quantity": Decimal("3000")})]})
    monkeypatch.setattr(p.proposals, "load", lambda conn, proposal_id: bigger)
    monkeypatch.setattr(type(bigger), "proposal_hash", lambda self: approval.proposal_hash)
    assert attempt(lambda: execute(p, proposal, approval, key="a", submit=False)) is False and orders(p) == 0


def test_removing_the_atomic_reservation_lets_exposure_exceed_the_cap(p, monkeypatch):
    from uk_trading.services.controls import load_policy_file

    policy = load_policy_file(p.settings.policy_file)
    policy["pretrade_controls"]["max_order_notional_gbp"] = "100000"
    policy["pretrade_controls"]["max_gross_notional_gbp"] = "100000"       # room for exactly one ~GBP 88k order
    with p.db.transaction() as conn:
        p.policy.activate(conn, policy, principal=p.principal("demo.riskadmin"), correlation_id="m")
    trade = [{"instrument_id": "EQ.HSBA.XLON", "side": "BUY", "quantity": "10000"}]
    first, second = approved(p, trade), approved(p, trade)     # both approved while the book was empty
    assert attempt(lambda: execute(p, *first, key="a", submit=False)) is True
    assert attempt(lambda: execute(p, *second, key="b", submit=False)) is False and orders(p) == 1
    third = None
    # Disable both layers that enforce the cap (sibling exposure check input and the atomic reservation).
    monkeypatch.setattr(p.policy, "exposure", lambda conn, account, pretrade: {
        "book_gross_notional_gbp": "0.00", "firm_gross_notional_gbp": "0.00", "book_messages_in_window": 0,
        "firm_messages_in_window": 0})
    monkeypatch.setattr(p.reservations, "reserve", lambda conn, **kw: "res-disabled")
    assert attempt(lambda: execute(p, *second, key="c", submit=False)) is True and orders(p) == 2
    with p.db.transaction() as conn:
        bucket = p.reservations.bucket(conn, f"notional:{ACCOUNT}")
    assert bucket["cap_minor"] == 10_000_000 and third is None            # two ~88k orders now sit under a 100k cap


def test_removing_the_independence_check_allows_self_approval(p, monkeypatch):
    proposal, _ = propose(p, user="demo.trader")
    trader = p.principal("demo.trader")

    def decide(principal):
        with p.db.transaction() as conn:
            return p.approvals.decide(conn, principal, proposal.proposal_id, decision=ApprovalDecision.APPROVE,
                                      proposal_hash=proposal.proposal_hash())

    assert attempt(lambda: decide(trader)) is False           # role and independence both stop it
    from uk_trading.domain.models import Role
    from uk_trading.services.security import Principal

    same_person_as_approver = Principal("demo.trader", Role.APPROVER, trader.accounts)
    assert attempt(lambda: decide(same_person_as_approver)) is False       # independence check alone stops it
    from uk_trading.persistence.db import execute as sql

    with p.db.transaction() as conn:                           # remove the check's input: pretend someone else proposed
        sql(conn, "UPDATE proposals SET proposer_id = 'someone.else' WHERE proposal_id = :id",
            {"id": proposal.proposal_id})
    assert attempt(lambda: decide(same_person_as_approver)) is True
    assert approve_only is not None
