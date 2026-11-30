"""Event envelope, transactional outbox, idempotent consumers and audit chain."""

from __future__ import annotations

import pytest

from uk_trading.domain.errors import Conflict
from uk_trading.persistence import store
from uk_trading.persistence.db import execute, fetch_one


def _append(db, runtime, aggregate="agg-1", event_type="Thing", **kwargs):
    with db.transaction() as conn:
        return store.append_event(conn, runtime, event_type=event_type, aggregate_id=aggregate,
                                  payload={"n": 1}, correlation_id="corr-1", **kwargs)


def test_events_are_versioned_per_aggregate(db, runtime):
    first = _append(db, runtime)
    second = _append(db, runtime)
    other = _append(db, runtime, aggregate="agg-2")
    assert (first.aggregate_version, second.aggregate_version, other.aggregate_version) == (1, 2, 1)
    assert first.mode.value == "OFFLINE_SIMULATION" and first.schema_version == "1.0.0"
    assert second.recorded_at > first.recorded_at


def test_expected_version_conflict_is_detected(db, runtime):
    _append(db, runtime)
    with pytest.raises(Conflict):
        _append(db, runtime, expected_version=0)
    assert _append(db, runtime, expected_version=1).aggregate_version == 2


def test_duplicate_event_insert_is_rejected(db, runtime):
    envelope = _append(db, runtime)
    with pytest.raises(Conflict):
        with db.transaction() as conn:
            store.insert_event(conn, envelope)
    # A different event claiming the same aggregate version is also rejected (out-of-order writer).
    clash = envelope.model_copy(update={"event_id": "evt-other"})
    with pytest.raises(Conflict):
        with db.transaction() as conn:
            store.insert_event(conn, clash)


def test_event_and_state_commit_or_roll_back_together(db, runtime):
    with pytest.raises(RuntimeError):
        with db.transaction() as conn:
            store.append_event(conn, runtime, event_type="Thing", aggregate_id="agg-x", payload={},
                               correlation_id="c")
            raise RuntimeError("crash before commit")
    with db.transaction() as conn:
        assert store.aggregate_version(conn, "agg-x") == 0
        assert fetch_one(conn, "SELECT COUNT(*) AS n FROM outbox")["n"] == 0


def test_outbox_delivery_is_idempotent_per_consumer(db, runtime):
    seen = []
    dispatcher = store.OutboxDispatcher(db, runtime)
    dispatcher.register("ledger", ["Thing"], lambda conn, env: seen.append(env.event_id))
    envelope = _append(db, runtime)
    assert dispatcher.queue_depth() == 1
    assert dispatcher.dispatch_pending() == 1
    assert dispatcher.queue_depth() == 0
    # Redelivery (at-least-once) must not run the handler again.
    assert dispatcher.deliver(envelope) == 0
    assert seen == [envelope.event_id]


def test_failed_consumer_leaves_event_pending_and_rolls_back_its_work(db, runtime):
    attempts = {"n": 0}

    def flaky(conn, env):
        attempts["n"] += 1
        execute(conn, "INSERT INTO controls (name, value, version, updated_at, updated_by)"
                      " VALUES ('probe', 'x', 1, 't', 'u')")
        if attempts["n"] == 1:
            raise RuntimeError("consumer crashed mid-transaction")

    dispatcher = store.OutboxDispatcher(db, runtime)
    dispatcher.register("flaky", ["Thing"], flaky)
    _append(db, runtime)
    with pytest.raises(RuntimeError):
        dispatcher.dispatch_pending()
    assert dispatcher.queue_depth() == 1
    with db.transaction() as conn:
        assert fetch_one(conn, "SELECT 1 AS x FROM controls WHERE name = 'probe'") is None
    assert dispatcher.dispatch_pending() == 1
    with db.transaction() as conn:
        assert fetch_one(conn, "SELECT COUNT(*) AS n FROM controls WHERE name = 'probe'")["n"] == 1


def _audit(conn, runtime, action, payload=None):
    return store.append_audit(conn, runtime, actor="demo.trader", actor_role="trader", action=action,
                              object_type="proposal", object_id="p-1", outcome="OK", correlation_id="corr-1",
                              payload=payload or {})


def test_audit_chain_verifies_and_detects_alteration(db, runtime):
    with db.transaction() as conn:
        for i in range(5):
            _audit(conn, runtime, f"step.{i}", {"i": i})
        export = store.export_audit(conn)
        checkpoint = store.audit_checkpoint(conn)
    ok = store.verify_audit_chain(export)
    assert ok == {"valid": True, "records": 5, "head_hash": checkpoint["head_hash"]}

    edited = [dict(r) for r in export]
    edited[2]["outcome"] = "TAMPERED"
    assert store.verify_audit_chain(edited)["broken_at"] == 3

    payload_edit = [dict(r) for r in export]
    payload_edit[1] = dict(payload_edit[1], payload={"i": 999})
    assert store.verify_audit_chain(payload_edit)["reason"] == "payload hash mismatch"

    removed = export[:2] + export[3:]
    assert store.verify_audit_chain(removed)["valid"] is False

    # Documented limit: tail truncation is only detectable against an external checkpoint.
    truncated = store.verify_audit_chain(export[:4])
    assert truncated["valid"] is True and truncated["head_hash"] != checkpoint["head_hash"]


def test_audit_rows_cannot_be_updated_or_deleted_through_the_app_connection(db, runtime):
    with db.transaction() as conn:
        _audit(conn, runtime, "x")
    for statement in ("UPDATE audit_events SET outcome = 'edited'", "DELETE FROM audit_events",
                      "UPDATE events SET payload = '{}'", "DELETE FROM journal_entries"):
        try:
            with db.transaction() as conn:
                conn.exec_driver_sql(statement)
                changed = True
        except Exception:
            changed = False
        if "audit_events" in statement:
            assert changed is False, statement
    with db.transaction() as conn:
        assert store.list_audit(conn)[0].outcome == "OK"


def test_audit_redacts_credential_like_fields(db, runtime):
    with db.transaction() as conn:
        event = _audit(conn, runtime, "login", {"api_key": "sk-test-123", "nested": {"Authorization": "Bearer abc"},
                                                 "nonce": "nonce-1", "quantity": "10"})
    text = str(event.model_dump(mode="json"))
    assert "sk-test-123" not in text and "Bearer abc" not in text and "nonce-1" not in text
    assert event.payload["quantity"] == "10"
    assert event.payload["api_key"] == store.REDACTED


def test_runtime_ids_and_clock_survive_a_restart(db, settings):
    first = store.Runtime(settings)
    with db.transaction() as conn:
        id_a = first.new_id(conn, "ord")
        tick_a = first.tick(conn)
    restarted = store.Runtime(settings)
    with db.transaction() as conn:
        id_b = restarted.new_id(conn, "ord")
        tick_b = restarted.tick(conn)
    assert id_a != id_b and tick_b > tick_a
