"""Kill switch, policy store, atomic reservations and RBAC."""

from __future__ import annotations

import threading
from decimal import Decimal

import pytest

from uk_trading.domain.errors import Forbidden, PolicyDenied, StoreUnavailable, Unauthenticated, ValidationFailure
from uk_trading.domain.models import Role
from uk_trading.persistence.db import execute
from uk_trading.services import security
from uk_trading.services.controls import (
    KillSwitch,
    PolicyStore,
    Reservations,
    from_minor,
    load_policy_file,
    policy_version_of,
    to_minor,
)
from uk_trading.services.security import AuthService, Principal, execution_service_principal


@pytest.fixture()
def auth(settings):
    return AuthService(settings.configs / "dev-identities.yaml", secret=b"unit-test-secret")


def test_minor_unit_conversion_rounds_up():
    assert to_minor(Decimal("104120.00")) == 10412000
    assert to_minor(Decimal("0.001")) == 1
    assert from_minor(10412000) == Decimal("104120")
    with pytest.raises(ValidationFailure):
        to_minor(Decimal("-1"))


def test_kill_switch_fails_closed_when_missing_or_unreadable(db, runtime):
    switch = KillSwitch(runtime)
    with db.transaction() as conn:
        assert switch.is_active(conn) is True          # no record at all
        switch.initialise(conn)
        assert switch.is_active(conn) is False
        execute(conn, "UPDATE controls SET value = 'not json' WHERE name = 'kill_switch'")
        assert switch.is_active(conn) is True          # unreadable record
        execute(conn, "UPDATE controls SET value = '{\"active\": \"no\"}' WHERE name = 'kill_switch'")
        assert switch.is_active(conn) is True          # wrong type


def test_only_risk_admin_can_change_the_kill_switch(db, runtime, auth):
    switch = KillSwitch(runtime)
    with db.transaction() as conn:
        switch.initialise(conn)
        for user in ("demo.trader", "demo.approver", "demo.researcher", "demo.reviewer", "agent.copilot"):
            with pytest.raises(Forbidden):
                switch.set(conn, auth.principal(user), active=True, reason="test", correlation_id="c")
        with pytest.raises(ValidationFailure):
            switch.set(conn, auth.principal("demo.riskadmin"), active=True, reason="  ", correlation_id="c")
        state = switch.set(conn, auth.principal("demo.riskadmin"), active=True, reason="drill", correlation_id="c")
        assert state["active"] is True and state["updated_by"] == "demo.riskadmin"
        state = switch.set(conn, auth.principal("demo.riskadmin"), active=False, reason="resume", correlation_id="c")
        assert state["active"] is False and state["version"] == 3


def test_policy_store_fails_closed(db, runtime, settings, auth):
    store = PolicyStore(runtime)
    policy = load_policy_file(settings.policy_file)
    with db.transaction() as conn:
        with pytest.raises(StoreUnavailable):
            store.active(conn)                          # nothing activated
        version = store.activate(conn, policy, principal=None, correlation_id="c")
        assert store.active(conn)["policy_version"] == version == policy_version_of(policy)
        store.simulate_outage(True)
        with pytest.raises(StoreUnavailable):
            store.active(conn)
        store.simulate_outage(False)
        execute(conn, "UPDATE policy_versions SET body = '{\"pretrade_controls\": {}}'")
        with pytest.raises(StoreUnavailable):
            store.active(conn)                          # tampered/unreadable body


def test_policy_change_creates_a_new_version_and_requires_risk_admin(db, runtime, settings, auth):
    store = PolicyStore(runtime)
    policy = load_policy_file(settings.policy_file)
    tighter = dict(policy, pretrade_controls=dict(policy["pretrade_controls"], max_order_notional_gbp="1000"))
    with db.transaction() as conn:
        v1 = store.activate(conn, policy, principal=None, correlation_id="c")
        with pytest.raises(Forbidden):
            store.activate(conn, tighter, principal=auth.principal("demo.trader"), correlation_id="c")
        v2 = store.activate(conn, tighter, principal=auth.principal("demo.riskadmin"), correlation_id="c")
        assert v1 != v2
        assert store.active(conn)["policy"]["pretrade_controls"]["max_order_notional_gbp"] == "1000"
        assert [h["active"] for h in store.history(conn)] == [0, 1]
    with pytest.raises(ValidationFailure):
        store.activate(None, {"pretrade_controls": {"max_order_notional_gbp": "1"}}, principal=None,
                       correlation_id="c")


def test_reservation_cap_is_enforced_and_idempotent(db, runtime):
    reservations = Reservations(runtime)
    with db.transaction() as conn:
        reservations.ensure_bucket(conn, "notional:ACC", to_minor(Decimal("1000")), "pol-1")
        first = reservations.reserve(conn, bucket="notional:ACC", order_ref="ord-1", amount_minor=to_minor(Decimal("600")))
        again = reservations.reserve(conn, bucket="notional:ACC", order_ref="ord-1", amount_minor=to_minor(Decimal("600")))
        assert first == again                              # retry does not double-reserve
        assert reservations.bucket(conn, "notional:ACC")["reserved_minor"] == 60000
        with pytest.raises(PolicyDenied) as denied:
            reservations.reserve(conn, bucket="notional:ACC", order_ref="ord-2", amount_minor=to_minor(Decimal("400.01")))
        assert denied.value.details["reason_code"] == "LIMIT_RESERVATION_EXCEEDED"
        reservations.reserve(conn, bucket="notional:ACC", order_ref="ord-3", amount_minor=to_minor(Decimal("400")))
        with pytest.raises(StoreUnavailable):
            reservations.reserve(conn, bucket="notional:MISSING", order_ref="ord-4", amount_minor=1)


def test_consume_and_release_follow_verified_outcomes(db, runtime):
    reservations = Reservations(runtime)
    with db.transaction() as conn:
        reservations.ensure_bucket(conn, "notional:ACC", 100000, "pol-1")
        reservations.ensure_bucket(conn, "cash:PF:GBP", 100000, "pol-1")
        reservations.reserve(conn, bucket="notional:ACC", order_ref="ord-1", amount_minor=50000)
        reservations.reserve(conn, bucket="cash:PF:GBP", order_ref="ord-1", amount_minor=50000)
        reservations.consume(conn, order_ref="ord-1", bucket="notional:ACC", amount_minor=20000)
        reservations.consume(conn, order_ref="ord-1", bucket="cash:PF:GBP", amount_minor=20000)
        notional = reservations.bucket(conn, "notional:ACC")
        cash = reservations.bucket(conn, "cash:PF:GBP")
        assert (notional["reserved_minor"], notional["used_minor"]) == (30000, 20000)   # cumulative bucket
        assert (cash["reserved_minor"], cash["used_minor"]) == (30000, 0)               # balance bucket
        assert reservations.release(conn, order_ref="ord-1") == 60000
        assert reservations.bucket(conn, "notional:ACC")["reserved_minor"] == 0
        assert reservations.bucket(conn, "notional:ACC")["used_minor"] == 20000
        assert reservations.release(conn, order_ref="ord-1") == 0                       # idempotent


def test_concurrent_reservations_never_exceed_the_cap(db, runtime):
    """C08 (SQLite profile): 24 threads race for a cap that fits exactly 10."""
    reservations = Reservations(runtime)
    with db.transaction() as conn:
        reservations.ensure_bucket(conn, "notional:ACC", 1000, "pol-1")
    outcomes = []
    barrier = threading.Barrier(24)

    def worker(index: int) -> None:
        barrier.wait()
        try:
            with db.transaction() as conn:
                reservations.reserve(conn, bucket="notional:ACC", order_ref=f"ord-{index}", amount_minor=100)
            outcomes.append("ok")
        except PolicyDenied:
            outcomes.append("denied")

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(24)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    with db.transaction() as conn:
        bucket = reservations.bucket(conn, "notional:ACC")
    assert outcomes.count("ok") == 10 and outcomes.count("denied") == 14
    assert bucket["reserved_minor"] == 1000 == bucket["cap_minor"]


def test_tokens_authenticate_and_reject_tampering(auth):
    token = auth.issue("demo.trader", now=1000.0)
    assert auth.authenticate(token, now=1001.0).user_id == "demo.trader"
    with pytest.raises(Unauthenticated):
        auth.authenticate(token, now=1000.0 + security.SESSION_TTL_SECONDS + 1)
    with pytest.raises(Unauthenticated):
        auth.authenticate(token[:-2] + ("AA" if not token.endswith("AA") else "BB"), now=1001.0)
    with pytest.raises(Unauthenticated):
        auth.authenticate(None)
    with pytest.raises(Unauthenticated):
        auth.authenticate("garbage")
    other = AuthService(auth_path(auth), secret=b"another-secret")
    with pytest.raises(Unauthenticated):
        other.authenticate(token, now=1001.0)
    with pytest.raises(Unauthenticated):
        auth.issue("svc.paper-execution")              # no such configured identity


def auth_path(auth):
    from uk_trading.config import PLATFORM_ROOT
    return PLATFORM_ROOT / "configs" / "dev-identities.yaml"


def test_role_permission_matrix(auth):
    trader, approver, agent = (auth.principal(u) for u in ("demo.trader", "demo.approver", "agent.copilot"))
    assert trader.has(security.PROPOSAL_CREATE) and not trader.has(security.PROPOSAL_APPROVE)
    assert approver.has(security.PROPOSAL_APPROVE) and not approver.has(security.PROPOSAL_CREATE)
    for principal in auth.users.values():
        assert not principal.has(security.EXECUTION_COMMAND), principal.user_id
    for permission in (security.PROPOSAL_APPROVE, security.EXECUTION_COMMAND, security.KILL_SWITCH,
                       security.POLICY_UPDATE, security.PROPOSAL_CREATE, security.ORDER_CANCEL):
        assert not agent.has(permission)
    service = execution_service_principal(frozenset({"ACC-DEMO-GBP-001"}))
    assert service.has(security.EXECUTION_COMMAND) and not service.has(security.PROPOSAL_APPROVE)
    assert service.role == Role.EXECUTION_SERVICE and not service.is_human


def test_account_scope_is_enforced(auth):
    trader = auth.principal("demo.trader")
    trader.require_account("ACC-DEMO-GBP-001")
    with pytest.raises(Forbidden):
        trader.require_account("ACC-DEMO-GBP-002")
    with pytest.raises(Forbidden):
        Principal("x", Role.TRADER, frozenset()).require_account("ACC-DEMO-GBP-001")
