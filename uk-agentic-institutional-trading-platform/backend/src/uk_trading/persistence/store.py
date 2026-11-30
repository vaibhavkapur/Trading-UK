"""Transactional primitives: counters, clock, ids, events/outbox, documents, audit.

Every function takes the open transaction's connection, so callers compose
state changes, event appends and audit records into one atomic unit.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy.engine import Connection

from uk_trading.config import Settings
from uk_trading.domain.errors import Conflict, NotFound, ValidationFailure
from uk_trading.domain.hashing import canonical_hash, canonical_json, utc_iso
from uk_trading.domain.models import SCHEMA_VERSION, AuditEvent, EventEnvelope
from uk_trading.persistence.db import Database, execute, fetch_all, fetch_one

GENESIS_HASH = "0" * 64
CLOCK_STEP_MS = 250


def parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


# -- counters / clock / ids -------------------------------------------------


def next_counter(conn: Connection, name: str) -> int:
    """Atomically increment and return a named counter (row-locked)."""
    execute(
        conn,
        "INSERT INTO counters (name, value) VALUES (:n, 1)"
        " ON CONFLICT (name) DO UPDATE SET value = counters.value + 1",
        {"n": name},
    )
    row = fetch_one(conn, "SELECT value FROM counters WHERE name = :n", {"n": name})
    assert row is not None
    return int(row["value"])


class Runtime:
    """Scenario clock and seeded id factory, both persisted in ``counters``.

    Persisting them makes identifiers and timestamps restart-safe and makes a
    replay from the same seed and inputs byte-identical.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._start = settings.scenario_clock
        self._seed = settings.seed

    def now(self, conn: Connection) -> datetime:
        row = fetch_one(conn, "SELECT value FROM counters WHERE name = 'clock_ticks'")
        ticks = int(row["value"]) if row else 0
        return self._start + timedelta(milliseconds=CLOCK_STEP_MS * ticks)

    def tick(self, conn: Connection) -> datetime:
        ticks = next_counter(conn, "clock_ticks")
        return self._start + timedelta(milliseconds=CLOCK_STEP_MS * ticks)

    def advance(self, conn: Connection, seconds: float) -> datetime:
        if seconds < 0:
            raise ValidationFailure("the scenario clock cannot move backwards")
        steps = int(round(seconds * 1000 / CLOCK_STEP_MS))
        execute(conn, "UPDATE counters SET value = value + :s WHERE name = 'clock_ticks'", {"s": steps})
        return self.now(conn)

    def new_id(self, conn: Connection, kind: str) -> str:
        count = next_counter(conn, f"id:{kind}")
        digest = hashlib.sha256(f"ukt|{self._seed}|{kind}|{count}".encode()).hexdigest()
        return f"{kind}-{digest[:16]}"


# -- events + transactional outbox -----------------------------------------


def aggregate_version(conn: Connection, aggregate_id: str) -> int:
    row = fetch_one(
        conn, "SELECT MAX(aggregate_version) AS v FROM events WHERE aggregate_id = :a", {"a": aggregate_id}
    )
    return int(row["v"]) if row and row["v"] is not None else 0


def append_event(
    conn: Connection,
    runtime: Runtime,
    *,
    event_type: str,
    aggregate_id: str,
    payload: Dict[str, Any],
    correlation_id: str,
    causation_id: Optional[str] = None,
    expected_version: Optional[int] = None,
    occurred_at: Optional[datetime] = None,
) -> EventEnvelope:
    """Append an event and its outbox row in the caller's transaction.

    Ordering is per aggregate (``aggregate_version``); there is no global
    order guarantee beyond the outbox sequence used for delivery.
    """
    current = aggregate_version(conn, aggregate_id)
    if expected_version is not None and expected_version != current:
        raise Conflict(
            "aggregate version conflict",
            details={"aggregate_id": aggregate_id, "expected": expected_version, "actual": current},
        )
    recorded = runtime.tick(conn)
    envelope = EventEnvelope(
        schema_version=SCHEMA_VERSION,
        event_id=runtime.new_id(conn, "evt"),
        event_type=event_type,
        aggregate_id=aggregate_id,
        aggregate_version=current + 1,
        occurred_at=occurred_at or recorded,
        recorded_at=recorded,
        correlation_id=correlation_id,
        causation_id=causation_id,
        payload=json.loads(canonical_json(payload)),
    )
    insert_event(conn, envelope)
    seq = next_counter(conn, "outbox_seq")
    execute(
        conn,
        "INSERT INTO outbox (seq, event_id, created_at) VALUES (:s, :e, :c)",
        {"s": seq, "e": envelope.event_id, "c": utc_iso(recorded)},
    )
    return envelope


def insert_event(conn: Connection, envelope: EventEnvelope) -> None:
    execute(
        conn,
        "INSERT INTO events (event_id, event_type, aggregate_id, aggregate_version, occurred_at, recorded_at,"
        " correlation_id, causation_id, mode, schema_version, payload)"
        " VALUES (:event_id, :event_type, :aggregate_id, :aggregate_version, :occurred_at, :recorded_at,"
        " :correlation_id, :causation_id, :mode, :schema_version, :payload)",
        {
            "event_id": envelope.event_id,
            "event_type": envelope.event_type,
            "aggregate_id": envelope.aggregate_id,
            "aggregate_version": envelope.aggregate_version,
            "occurred_at": utc_iso(envelope.occurred_at),
            "recorded_at": utc_iso(envelope.recorded_at),
            "correlation_id": envelope.correlation_id,
            "causation_id": envelope.causation_id,
            "mode": envelope.mode.value,
            "schema_version": envelope.schema_version,
            "payload": canonical_json(envelope.payload),
        },
    )


def row_to_event(row: Dict[str, Any]) -> EventEnvelope:
    return EventEnvelope(
        schema_version=row["schema_version"],
        event_id=row["event_id"],
        event_type=row["event_type"],
        aggregate_id=row["aggregate_id"],
        aggregate_version=row["aggregate_version"],
        occurred_at=parse_ts(row["occurred_at"]),
        recorded_at=parse_ts(row["recorded_at"]),
        correlation_id=row["correlation_id"],
        causation_id=row["causation_id"],
        mode=row["mode"],
        payload=json.loads(row["payload"]),
    )


def events_for(conn: Connection, *, aggregate_id: Optional[str] = None, correlation_id: Optional[str] = None) -> List[EventEnvelope]:
    if aggregate_id is not None:
        rows = fetch_all(
            conn,
            "SELECT * FROM events WHERE aggregate_id = :a ORDER BY aggregate_version",
            {"a": aggregate_id},
        )
    elif correlation_id is not None:
        rows = fetch_all(
            conn,
            "SELECT e.* FROM events e JOIN outbox o ON o.event_id = e.event_id"
            " WHERE e.correlation_id = :c ORDER BY o.seq",
            {"c": correlation_id},
        )
    else:
        rows = fetch_all(conn, "SELECT e.* FROM events e JOIN outbox o ON o.event_id = e.event_id ORDER BY o.seq")
    return [row_to_event(row) for row in rows]


EventHandler = Callable[[Connection, EventEnvelope], None]


class OutboxDispatcher:
    """At-least-once delivery from the outbox to idempotent consumers.

    Each (consumer, event) pair is processed in its own transaction together
    with an inbox row, so a redelivered event is skipped rather than applied
    twice. This is application-level idempotency, not exactly-once delivery.
    """

    def __init__(self, db: Database, runtime: Runtime) -> None:
        self.db = db
        self.runtime = runtime
        self._consumers: List[tuple] = []

    def register(self, consumer: str, event_types: List[str], handler: EventHandler) -> None:
        if any(name == consumer for name, _, _ in self._consumers):
            raise ValidationFailure(f"consumer {consumer!r} is already registered")
        self._consumers.append((consumer, frozenset(event_types), handler))

    def pending(self) -> List[EventEnvelope]:
        with self.db.transaction() as conn:
            rows = fetch_all(
                conn,
                "SELECT e.* FROM outbox o JOIN events e ON e.event_id = o.event_id"
                " WHERE o.published_at IS NULL ORDER BY o.seq",
            )
        return [row_to_event(row) for row in rows]

    def deliver(self, envelope: EventEnvelope) -> int:
        """Deliver one event to every interested consumer; returns handlers run."""
        ran = 0
        for consumer, event_types, handler in self._consumers:
            if envelope.event_type not in event_types:
                continue
            with self.db.transaction() as conn:
                seen = fetch_one(
                    conn,
                    "SELECT 1 AS x FROM inbox WHERE consumer = :c AND event_id = :e",
                    {"c": consumer, "e": envelope.event_id},
                )
                if seen:
                    continue
                handler(conn, envelope)
                execute(
                    conn,
                    "INSERT INTO inbox (consumer, event_id, processed_at) VALUES (:c, :e, :t)",
                    {"c": consumer, "e": envelope.event_id, "t": utc_iso(self.runtime.now(conn))},
                )
                ran += 1
        return ran

    def dispatch_pending(self, max_rounds: int = 50) -> int:
        """Drain the outbox, including events emitted by handlers themselves."""
        delivered = 0
        for _ in range(max_rounds):
            batch = self.pending()
            if not batch:
                return delivered
            for envelope in batch:
                self.deliver(envelope)
                with self.db.transaction() as conn:
                    execute(
                        conn,
                        "UPDATE outbox SET published_at = :t WHERE event_id = :e AND published_at IS NULL",
                        {"t": utc_iso(self.runtime.now(conn)), "e": envelope.event_id},
                    )
                delivered += 1
        raise Conflict("outbox did not drain; a consumer keeps emitting events")

    def queue_depth(self) -> int:
        with self.db.transaction() as conn:
            row = fetch_one(conn, "SELECT COUNT(*) AS n FROM outbox WHERE published_at IS NULL")
        return int(row["n"]) if row else 0


# -- documents --------------------------------------------------------------


def put_document(
    conn: Connection,
    runtime: Runtime,
    *,
    kind: str,
    doc_id: str,
    body: Any,
    account_id: Optional[str] = None,
    correlation_id: Optional[str] = None,
    version: int = 1,
) -> None:
    execute(
        conn,
        "INSERT INTO documents (kind, doc_id, version, account_id, correlation_id, created_at, body)"
        " VALUES (:k, :d, :v, :a, :c, :t, :b)",
        {
            "k": kind,
            "d": doc_id,
            "v": version,
            "a": account_id,
            "c": correlation_id,
            "t": utc_iso(runtime.now(conn)),
            "b": canonical_json(body),
        },
    )


def get_document(conn: Connection, kind: str, doc_id: str) -> Dict[str, Any]:
    row = fetch_one(
        conn,
        "SELECT * FROM documents WHERE kind = :k AND doc_id = :d ORDER BY version DESC",
        {"k": kind, "d": doc_id},
    )
    if row is None:
        raise NotFound(f"{kind} {doc_id!r} not found")
    return {
        "kind": row["kind"],
        "doc_id": row["doc_id"],
        "version": row["version"],
        "account_id": row["account_id"],
        "correlation_id": row["correlation_id"],
        "created_at": row["created_at"],
        "body": json.loads(row["body"]),
    }


def list_documents(
    conn: Connection,
    kind: str,
    *,
    account_id: Optional[str] = None,
    correlation_id: Optional[str] = None,
    limit: int = 200,
) -> List[Dict[str, Any]]:
    clauses = ["kind = :k"]
    params: Dict[str, Any] = {"k": kind, "lim": max(1, min(limit, 1000))}
    if account_id is not None:
        clauses.append("account_id = :a")
        params["a"] = account_id
    if correlation_id is not None:
        clauses.append("correlation_id = :c")
        params["c"] = correlation_id
    rows = fetch_all(
        conn,
        f"SELECT * FROM documents WHERE {' AND '.join(clauses)} ORDER BY created_at, doc_id LIMIT :lim",  # noqa: S608 - fixed clauses
        params,
    )
    return [
        {
            "kind": r["kind"],
            "doc_id": r["doc_id"],
            "version": r["version"],
            "account_id": r["account_id"],
            "correlation_id": r["correlation_id"],
            "created_at": r["created_at"],
            "body": json.loads(r["body"]),
        }
        for r in rows
    ]


# -- audit (append-only, hash chained) ---------------------------------------

_REDACT_KEYS = ("password", "secret", "token", "api_key", "apikey", "authorization", "credential", "nonce")
REDACTED = "[REDACTED]"


def redact(value: Any) -> Any:
    """Remove credential-like values before anything is logged or exported."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if any(marker in str(key).lower() for marker in _REDACT_KEYS):
                out[str(key)] = REDACTED
            else:
                out[str(key)] = redact(item)
        return out
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    return value


def _integrity_hash(prev_hash: str, core: Dict[str, Any]) -> str:
    return hashlib.sha256((prev_hash + canonical_json(core)).encode("utf-8")).hexdigest()


def append_audit(
    conn: Connection,
    runtime: Runtime,
    *,
    actor: str,
    actor_role: str,
    action: str,
    object_type: str,
    object_id: str,
    outcome: str,
    correlation_id: str,
    payload: Optional[Dict[str, Any]] = None,
    causation_id: Optional[str] = None,
    object_version: int = 1,
) -> AuditEvent:
    seq = next_counter(conn, "audit_seq")
    prev = fetch_one(conn, "SELECT integrity_hash FROM audit_events WHERE seq = :s", {"s": seq - 1})
    prev_hash = prev["integrity_hash"] if prev else GENESIS_HASH
    safe_payload = json.loads(canonical_json(redact(payload or {})))
    timestamp = runtime.now(conn)
    event_id = runtime.new_id(conn, "aud")
    core = {
        "sequence": seq,
        "event_id": event_id,
        "correlation_id": correlation_id,
        "causation_id": causation_id,
        "actor": actor,
        "actor_role": actor_role,
        "action": action,
        "object_type": object_type,
        "object_id": object_id,
        "object_version": object_version,
        "outcome": outcome,
        "timestamp": utc_iso(timestamp),
        "payload_hash": canonical_hash(safe_payload),
    }
    integrity = _integrity_hash(prev_hash, core)
    execute(
        conn,
        "INSERT INTO audit_events (seq, event_id, correlation_id, causation_id, actor, actor_role, action,"
        " object_type, object_id, object_version, outcome, timestamp, payload_hash, payload, prev_hash,"
        " integrity_hash) VALUES (:sequence, :event_id, :correlation_id, :causation_id, :actor, :actor_role,"
        " :action, :object_type, :object_id, :object_version, :outcome, :timestamp, :payload_hash, :payload,"
        " :prev_hash, :integrity_hash)",
        dict(core, payload=canonical_json(safe_payload), prev_hash=prev_hash, integrity_hash=integrity),
    )
    return AuditEvent(
        sequence=seq,
        event_id=event_id,
        correlation_id=correlation_id,
        causation_id=causation_id,
        actor=actor,
        actor_role=actor_role,
        action=action,
        object_type=object_type,
        object_id=object_id,
        object_version=object_version,
        outcome=outcome,
        timestamp=timestamp,
        payload_hash=core["payload_hash"],
        payload=safe_payload,
        prev_hash=prev_hash,
        integrity_hash=integrity,
    )


def _row_to_audit(row: Dict[str, Any]) -> AuditEvent:
    return AuditEvent(
        sequence=row["seq"],
        event_id=row["event_id"],
        correlation_id=row["correlation_id"],
        causation_id=row["causation_id"],
        actor=row["actor"],
        actor_role=row["actor_role"],
        action=row["action"],
        object_type=row["object_type"],
        object_id=row["object_id"],
        object_version=row["object_version"],
        outcome=row["outcome"],
        timestamp=parse_ts(row["timestamp"]),
        payload_hash=row["payload_hash"],
        payload=json.loads(row["payload"]),
        prev_hash=row["prev_hash"],
        integrity_hash=row["integrity_hash"],
    )


def list_audit(
    conn: Connection,
    *,
    correlation_id: Optional[str] = None,
    object_type: Optional[str] = None,
    object_id: Optional[str] = None,
    action: Optional[str] = None,
    after_seq: int = 0,
    limit: int = 500,
) -> List[AuditEvent]:
    clauses = ["seq > :after"]
    params: Dict[str, Any] = {"after": after_seq, "lim": max(1, min(limit, 5000))}
    for column, value in (
        ("correlation_id", correlation_id),
        ("object_type", object_type),
        ("object_id", object_id),
        ("action", action),
    ):
        if value is not None:
            clauses.append(f"{column} = :{column}")
            params[column] = value
    rows = fetch_all(
        conn,
        f"SELECT * FROM audit_events WHERE {' AND '.join(clauses)} ORDER BY seq LIMIT :lim",  # noqa: S608 - fixed columns
        params,
    )
    return [_row_to_audit(row) for row in rows]


def verify_audit_chain(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Verify a full audit export (ordered rows as dictionaries).

    Detects edited fields, edited payloads, removed or reordered rows. It
    cannot detect truncation of the tail or a wholesale re-computed chain --
    that needs an externally held checkpoint (see ``audit_checkpoint``).
    """
    prev_hash = GENESIS_HASH
    expected_seq = 1
    for record in records:
        seq = int(record["sequence"])
        if seq != expected_seq:
            return {"valid": False, "broken_at": seq, "reason": "sequence gap or reordering"}
        if record["prev_hash"] != prev_hash:
            return {"valid": False, "broken_at": seq, "reason": "prev_hash mismatch"}
        if canonical_hash(record["payload"]) != record["payload_hash"]:
            return {"valid": False, "broken_at": seq, "reason": "payload hash mismatch"}
        timestamp = record["timestamp"]
        core = {
            "sequence": seq,
            "event_id": record["event_id"],
            "correlation_id": record["correlation_id"],
            "causation_id": record["causation_id"],
            "actor": record["actor"],
            "actor_role": record["actor_role"],
            "action": record["action"],
            "object_type": record["object_type"],
            "object_id": record["object_id"],
            "object_version": record["object_version"],
            "outcome": record["outcome"],
            "timestamp": utc_iso(timestamp if isinstance(timestamp, datetime) else parse_ts(str(timestamp))),
            "payload_hash": record["payload_hash"],
        }
        if _integrity_hash(prev_hash, core) != record["integrity_hash"]:
            return {"valid": False, "broken_at": seq, "reason": "integrity hash mismatch"}
        prev_hash = record["integrity_hash"]
        expected_seq += 1
    return {"valid": True, "records": expected_seq - 1, "head_hash": prev_hash}


def export_audit(conn: Connection) -> List[Dict[str, Any]]:
    return [event.model_dump(mode="json") for event in list_audit(conn, limit=5000)]


def audit_checkpoint(conn: Connection) -> Dict[str, Any]:
    """Head of the chain, for export to independent storage."""
    row = fetch_one(conn, "SELECT seq, integrity_hash FROM audit_events ORDER BY seq DESC LIMIT 1")
    if row is None:
        return {"sequence": 0, "head_hash": GENESIS_HASH}
    return {"sequence": int(row["seq"]), "head_hash": row["integrity_hash"]}
