"""Transaction and concurrency guarantees on a real PostgreSQL instance.

SQLite serialises writers, so it cannot show row-level concurrency behaviour.
These tests run only when ``UKT_TEST_POSTGRES_URL`` is set (``make
integration-test`` starts a pinned throwaway container) and are reported as
skipped otherwise -- never silently counted as passed.
"""

from __future__ import annotations

import os
import threading
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text

from tests.support import ACCOUNT, PORTFOLIO, approved, execute, make_platform, orders_for, state
from uk_trading.domain.errors import Conflict, PlatformError, PolicyDenied
from uk_trading.domain.models import OrderStatus
from uk_trading.persistence import store
from uk_trading.persistence.db import Database, fetch_one
from uk_trading.services.controls import Reservations, load_policy_file

URL = os.environ.get("UKT_TEST_POSTGRES_URL")
pytestmark = [pytest.mark.postgres, pytest.mark.sibling,
              pytest.mark.skipif(not URL, reason="UKT_TEST_POSTGRES_URL not set; PostgreSQL tests not run")]
D = Decimal


@pytest.fixture()
def pg_url():
    """A fresh database per test inside the throwaway container."""
    name = "ukt_" + uuid.uuid4().hex[:12]
    admin = create_engine(URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    base, _, _ = URL.rpartition("/")
    yield f"{base}/{name}"
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    admin.dispose()


@pytest.fixture()
def p(tmp_path, pg_url):
    platform = make_platform(tmp_path, database_url=pg_url)
    yield platform
    platform.close()


def test_migrations_apply_and_append_only_triggers_exist(pg_url):
    db = Database(pg_url)
    try:
        assert db.migrate() == ["0001_initial", "0002_append_only"]
        assert db.migrate() == []
        assert db.dialect == "postgresql"
        with db.transaction() as conn:
            version = conn.execute(text("SHOW server_version")).scalar()
            triggers = conn.execute(text("SELECT COUNT(*) FROM pg_trigger WHERE tgname LIKE '%append_only'")).scalar()
        assert version.startswith("16") and triggers == 3
    finally:
        db.dispose()


def test_audit_rows_are_append_only_and_the_chain_verifies(p):
    with p.db.transaction() as conn:
        export = store.export_audit(conn)
    assert store.verify_audit_chain(export)["valid"] and len(export) >= 2
    for statement in ("UPDATE audit_events SET outcome = 'edited'", "DELETE FROM audit_events",
                      "UPDATE events SET payload = '{}'", "DELETE FROM journal_entries"):
        with pytest.raises(PlatformError):
            with p.db.transaction() as conn:
                conn.execute(text(statement))
    with p.db.transaction() as conn:
        assert store.export_audit(conn) == export


def test_c08_row_level_concurrent_reservations_never_exceed_the_cap(p):
    reservations = Reservations(p.runtime)
    with p.db.transaction() as conn:
        reservations.ensure_bucket(conn, "notional:CONCURRENCY", 1000, "pol-test")
    outcomes = []
    workers = 32
    barrier = threading.Barrier(workers)

    def worker(index: int) -> None:
        barrier.wait()
        try:
            with p.db.transaction() as conn:
                reservations.reserve(conn, bucket="notional:CONCURRENCY", order_ref=f"ord-{index}", amount_minor=100)
            outcomes.append("ok")
        except PolicyDenied:
            outcomes.append("denied")
        except PlatformError as exc:
            outcomes.append(exc.code)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    with p.db.transaction() as conn:
        bucket = reservations.bucket(conn, "notional:CONCURRENCY")
        rows = fetch_one(conn, "SELECT COUNT(*) AS n, COALESCE(SUM(amount_minor), 0) AS total FROM reservations"
                               " WHERE bucket = 'notional:CONCURRENCY'")
    assert outcomes.count("ok") == 10, outcomes
    assert set(outcomes) <= {"ok", "denied"}
    assert bucket["reserved_minor"] == 1000 == rows["total"] and rows["n"] == 10


def test_c08_concurrent_execution_commands_respect_the_notional_cap(p):
    policy = load_policy_file(p.settings.policy_file)
    policy["pretrade_controls"]["max_order_notional_gbp"] = "100000"
    policy["pretrade_controls"]["max_gross_notional_gbp"] = "200000"
    with p.db.transaction() as conn:
        p.policy.activate(conn, policy, principal=p.principal("demo.riskadmin"), correlation_id="pg-c08")
    tickets = [approved(p, [{"instrument_id": "EQ.HSBA.XLON", "side": "BUY", "quantity": "10000"}])
               for _ in range(6)]
    outcomes = []
    barrier = threading.Barrier(len(tickets))

    def worker(index: int) -> None:
        proposal, approval = tickets[index]
        barrier.wait()
        try:
            execute(p, proposal, approval, key=f"pg-{index}", submit=False)
            outcomes.append("accepted")
        except PolicyDenied as exc:
            outcomes.append(exc.details.get("reason_code", exc.code))
        except Conflict:
            outcomes.append("conflict-retryable")

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(len(tickets))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    with p.db.transaction() as conn:
        bucket = p.reservations.bucket(conn, f"notional:{ACCOUNT}")
        orders = fetch_one(conn, "SELECT COUNT(*) AS n FROM orders")["n"]
        held = fetch_one(conn, "SELECT COUNT(*) AS n FROM reservations WHERE bucket = :b",
                         {"b": f"notional:{ACCOUNT}"})["n"]
    accepted = outcomes.count("accepted")
    assert 1 <= accepted <= 2, outcomes                         # the cap fits two; contention may retry one
    assert orders == accepted == held
    assert bucket["reserved_minor"] + bucket["used_minor"] <= bucket["cap_minor"]


def test_c05_concurrent_replays_of_one_approval_create_one_order(p):
    proposal, approval = approved(p)
    outcomes = []
    barrier = threading.Barrier(8)

    def worker(index: int) -> None:
        barrier.wait()
        try:
            execute(p, proposal, approval, key=f"replay-{index}", submit=False)
            outcomes.append("accepted")
        except PlatformError as exc:
            outcomes.append(exc.code)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert outcomes.count("accepted") == 1, outcomes
    assert len(orders_for(p, proposal)) == 1
    with p.db.transaction() as conn:
        assert fetch_one(conn, "SELECT COUNT(*) AS n FROM execution_commands")["n"] == 1
        assert fetch_one(conn, "SELECT consumed_by_command FROM approvals WHERE approval_id = :a",
                         {"a": approval.approval_id})["consumed_by_command"] is not None


def test_full_pipeline_and_restart_on_postgres(tmp_path, pg_url):
    from tests.support import reopen

    p = make_platform(tmp_path, database_url=pg_url)
    before = state(p)
    proposal, approval = approved(p)
    accepted = execute(p, proposal, approval, submit=False)
    p = reopen(p)                                              # restart between accept and send
    try:
        assert p.execution.recover()["submitted"] == accepted["order_ids"]
        order = orders_for(p, proposal)[0]
        after = state(p)
        assert order.status == OrderStatus.FILLED and order.reconciled
        assert after["fills"] == 2 and after["journal_entries"] - before["journal_entries"] == 2
        assert after["held_reservations"] == 0
        with p.db.transaction() as conn:
            assert all(v == 0 for v in p.ledger.trial_balance(conn, PORTFOLIO).values())
            assert store.verify_audit_chain(store.export_audit(conn))["valid"]
            fills = p.oms.fills(conn, order.order_id)
        assert before["cash"]["GBP"] - after["cash"]["GBP"] == sum(
            (f.gross_amount + f.fee_amount for f in fills), D("0"))
    finally:
        p.close()


def test_rollback_leaves_no_partial_state(p):
    before = state(p)
    proposal, approval = approved(p)
    with p.db.transaction() as conn:
        p.kill_switch.set(conn, p.principal("demo.riskadmin"), active=True, reason="pg test", correlation_id="pg")
    with pytest.raises(PlatformError):
        execute(p, proposal, approval)
    with p.db.transaction() as conn:
        assert fetch_one(conn, "SELECT COUNT(*) AS n FROM orders")["n"] == 0
        assert fetch_one(conn, "SELECT COUNT(*) AS n FROM reservations")["n"] == 0
        assert fetch_one(conn, "SELECT consumed_at FROM approvals WHERE approval_id = :a",
                         {"a": approval.approval_id})["consumed_at"] is None
    assert state(p)["cash"] == before["cash"]
