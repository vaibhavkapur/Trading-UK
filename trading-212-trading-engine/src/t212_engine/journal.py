"""SQLite-backed order state journal and redacted audit log."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set

from t212_engine.domain import (
    AuditEvent,
    JournalRecord,
    OrderJournalState,
    OrderRequest,
    format_utc_timestamp,
    parse_utc_timestamp,
    to_decimal,
)
from t212_engine.security import redact_secrets


class OrderStateJournal:
    """Durable SQLite journal for order lifecycles and correlation-tagged audit events."""

    def __init__(
        self,
        database_path: str = ":memory:",
        *,
        now_utc: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self.database_path = database_path
        self._now_utc = now_utc or (lambda: datetime.now(timezone.utc))
        if database_path != ":memory:":
            Path(database_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(database_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS order_journal (
                    client_order_key TEXT PRIMARY KEY,
                    correlation_id TEXT NOT NULL,
                    config_version TEXT NOT NULL,
                    ticker TEXT NOT NULL,
                    side TEXT NOT NULL,
                    order_type TEXT NOT NULL,
                    signed_quantity TEXT NOT NULL,
                    limit_price TEXT,
                    stop_price TEXT,
                    state TEXT NOT NULL,
                    broker_order_id INTEGER,
                    attempt_count INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_error TEXT,
                    reconciliation_note TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_order_journal_broker_id
                    ON order_journal(broker_order_id);

                CREATE INDEX IF NOT EXISTS idx_order_journal_corr
                    ON order_journal(correlation_id);

                CREATE TABLE IF NOT EXISTS audit_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    correlation_id TEXT NOT NULL,
                    config_version TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    inputs_json TEXT NOT NULL,
                    outcome_json TEXT NOT NULL
                );
                """
            )

    def close(self) -> None:
        self._conn.close()

    def create_order_intent(
        self,
        *,
        client_order_key: str,
        correlation_id: str,
        config_version: str,
        request: OrderRequest,
    ) -> JournalRecord:
        now_iso = format_utc_timestamp(self._now_utc())
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO order_journal (
                    client_order_key, correlation_id, config_version, ticker, side,
                    order_type, signed_quantity, limit_price, stop_price, state,
                    broker_order_id, attempt_count, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 1, ?, ?)
                """,
                (
                    client_order_key,
                    correlation_id,
                    config_version,
                    request.ticker,
                    request.side.value,
                    request.order_type.value,
                    str(request.signed_quantity),
                    str(request.limit_price) if request.limit_price is not None else None,
                    str(request.stop_price) if request.stop_price is not None else None,
                    OrderJournalState.PENDING_SUBMIT.value,
                    now_iso,
                    now_iso,
                ),
            )
        record = self.get_order(client_order_key)
        assert record is not None
        return record

    def update_order_state(
        self,
        client_order_key: str,
        *,
        state: OrderJournalState,
        broker_order_id: Optional[int] = None,
        last_error: Optional[str] = None,
        reconciliation_note: Optional[str] = None,
    ) -> JournalRecord:
        now_iso = format_utc_timestamp(self._now_utc())
        with self._conn:
            self._conn.execute(
                """
                UPDATE order_journal
                SET state = ?,
                    broker_order_id = COALESCE(?, broker_order_id),
                    last_error = COALESCE(?, last_error),
                    reconciliation_note = COALESCE(?, reconciliation_note),
                    updated_at = ?
                WHERE client_order_key = ?
                """,
                (
                    state.value,
                    broker_order_id,
                    last_error,
                    reconciliation_note,
                    now_iso,
                    client_order_key,
                ),
            )
        record = self.get_order(client_order_key)
        assert record is not None
        return record

    def mark_broker_order_cancelled(self, broker_order_id: int, *, note: Optional[str] = None) -> None:
        now_iso = format_utc_timestamp(self._now_utc())
        with self._conn:
            self._conn.execute(
                """
                UPDATE order_journal
                SET state = ?, reconciliation_note = COALESCE(?, reconciliation_note), updated_at = ?
                WHERE broker_order_id = ?
                """,
                (OrderJournalState.CANCELLED.value, note, now_iso, broker_order_id),
            )

    def get_order(self, client_order_key: str) -> Optional[JournalRecord]:
        row = self._conn.execute(
            "SELECT * FROM order_journal WHERE client_order_key = ?",
            (client_order_key,),
        ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def get_by_broker_order_id(self, broker_order_id: int) -> Optional[JournalRecord]:
        row = self._conn.execute(
            "SELECT * FROM order_journal WHERE broker_order_id = ?",
            (broker_order_id,),
        ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def list_orders(self) -> List[JournalRecord]:
        rows = self._conn.execute(
            "SELECT * FROM order_journal ORDER BY created_at ASC, client_order_key ASC"
        ).fetchall()
        return [self._row_to_record(row) for row in rows]

    def known_broker_order_ids(self) -> Set[int]:
        rows = self._conn.execute(
            "SELECT broker_order_id FROM order_journal WHERE broker_order_id IS NOT NULL"
        ).fetchall()
        return {int(row["broker_order_id"]) for row in rows}

    def record_audit(
        self,
        *,
        correlation_id: str,
        config_version: str,
        event_type: str,
        inputs: Dict[str, Any],
        outcome: Dict[str, Any],
    ) -> AuditEvent:
        now_iso = format_utc_timestamp(self._now_utc())
        clean_inputs = redact_secrets(inputs)
        clean_outcome = redact_secrets(outcome)
        with self._conn:
            cursor = self._conn.execute(
                """
                INSERT INTO audit_events (
                    timestamp, correlation_id, config_version, event_type, inputs_json, outcome_json
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    now_iso,
                    correlation_id,
                    config_version,
                    event_type,
                    json.dumps(clean_inputs, sort_keys=True),
                    json.dumps(clean_outcome, sort_keys=True),
                ),
            )
            event_id = int(cursor.lastrowid)
        return AuditEvent(
            event_id=event_id,
            timestamp=parse_utc_timestamp(now_iso),
            correlation_id=correlation_id,
            config_version=config_version,
            event_type=event_type,
            inputs=clean_inputs,
            outcome=clean_outcome,
        )

    def list_audit_events(self, *, correlation_id: Optional[str] = None) -> List[AuditEvent]:
        if correlation_id:
            rows = self._conn.execute(
                "SELECT * FROM audit_events WHERE correlation_id = ? ORDER BY event_id ASC",
                (correlation_id,),
            ).fetchall()
        else:
            rows = self._conn.execute("SELECT * FROM audit_events ORDER BY event_id ASC").fetchall()
        return [
            AuditEvent(
                event_id=int(row["event_id"]),
                timestamp=parse_utc_timestamp(str(row["timestamp"])),
                correlation_id=str(row["correlation_id"]),
                config_version=str(row["config_version"]),
                event_type=str(row["event_type"]),
                inputs=json.loads(row["inputs_json"]),
                outcome=json.loads(row["outcome_json"]),
            )
            for row in rows
        ]

    def export_audit_jsonl(self, output_path: Path) -> int:
        events = self.list_audit_events()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        lines = [json.dumps(ev.to_dict(), sort_keys=True) for ev in events]
        output_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        return len(events)

    def _row_to_record(self, row: sqlite3.Row) -> JournalRecord:
        return JournalRecord(
            client_order_key=str(row["client_order_key"]),
            correlation_id=str(row["correlation_id"]),
            config_version=str(row["config_version"]),
            ticker=str(row["ticker"]),
            side=str(row["side"]),
            order_type=str(row["order_type"]),
            signed_quantity=to_decimal(row["signed_quantity"]),
            limit_price=to_decimal(row["limit_price"]) if row["limit_price"] is not None else None,
            stop_price=to_decimal(row["stop_price"]) if row["stop_price"] is not None else None,
            state=OrderJournalState(str(row["state"])),
            broker_order_id=int(row["broker_order_id"]) if row["broker_order_id"] is not None else None,
            attempt_count=int(row["attempt_count"]),
            created_at=parse_utc_timestamp(str(row["created_at"])),
            updated_at=parse_utc_timestamp(str(row["updated_at"])),
            last_error=row["last_error"],
            reconciliation_note=row["reconciliation_note"],
        )
