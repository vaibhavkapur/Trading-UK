"""Append-only SQLite execution and audit journal with correlation ID tracking."""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, List, Optional

from ib_engine.clock import Clock, SystemClock, format_utc
from ib_engine.models import ExecutionReport, OrderRecord, ReconciliationReport


class ExecutionJournal:
    """SQLite-backed audit log and deduplicated execution store."""

    def __init__(
        self,
        db_path: str = ":memory:",
        *,
        config_version: str = "1.0.0",
        clock: Optional[Clock] = None,
    ) -> None:
        self._db_path = db_path
        self._config_version = config_version
        self._clock = clock or SystemClock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS audit_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    correlation_id TEXT NOT NULL,
                    config_version TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_audit_corr ON audit_events(correlation_id);
                CREATE INDEX IF NOT EXISTS idx_audit_type ON audit_events(event_type);

                CREATE TABLE IF NOT EXISTS executions (
                    exec_id TEXT PRIMARY KEY,
                    order_id INTEGER NOT NULL,
                    perm_id INTEGER NOT NULL,
                    con_id INTEGER NOT NULL,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    shares TEXT NOT NULL,
                    price_quote TEXT NOT NULL,
                    price_settlement TEXT NOT NULL,
                    quote_currency TEXT NOT NULL,
                    settlement_currency TEXT NOT NULL,
                    commission TEXT NOT NULL,
                    tax TEXT NOT NULL,
                    commission_currency TEXT NOT NULL,
                    order_ref TEXT NOT NULL,
                    timestamp TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS order_snapshots (
                    intent_id TEXT PRIMARY KEY,
                    order_id INTEGER,
                    correlation_id TEXT NOT NULL,
                    config_version TEXT NOT NULL,
                    status TEXT NOT NULL,
                    filled_qty TEXT NOT NULL,
                    remaining_qty TEXT NOT NULL,
                    cancelled_qty TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS reconciliations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    correlation_id TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    matched INTEGER NOT NULL,
                    payload_json TEXT NOT NULL
                );
                """
            )

    def close(self) -> None:
        self._conn.close()

    def record_event(
        self,
        event_type: str,
        payload: Dict[str, Any],
        *,
        correlation_id: str = "system",
    ) -> int:
        ts = format_utc(self._clock.now())
        with self._conn:
            cur = self._conn.execute(
                """
                INSERT INTO audit_events (timestamp, correlation_id, config_version, event_type, payload_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (ts, correlation_id, self._config_version, event_type, json.dumps(payload, sort_keys=True)),
            )
            return int(cur.lastrowid)

    def has_execution(self, exec_id: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM executions WHERE exec_id = ?",
            (exec_id,),
        ).fetchone()
        return row is not None

    def record_execution(self, execution: ExecutionReport) -> bool:
        """Persist an execution idempotently by exec_id. Returns True if newly inserted."""
        try:
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO executions (
                        exec_id, order_id, perm_id, con_id, symbol, side,
                        shares, price_quote, price_settlement, quote_currency,
                        settlement_currency, commission, tax, commission_currency,
                        order_ref, timestamp
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        execution.exec_id,
                        execution.order_id,
                        execution.perm_id,
                        execution.con_id,
                        execution.symbol,
                        execution.side.value,
                        str(execution.shares),
                        str(execution.price_quote),
                        str(execution.price_settlement),
                        execution.quote_currency,
                        execution.settlement_currency,
                        str(execution.commission),
                        str(execution.tax),
                        execution.commission_currency,
                        execution.order_ref,
                        format_utc(execution.timestamp),
                    ),
                )
            return True
        except sqlite3.IntegrityError:
            return False

    def update_execution_fees(self, exec_id: str, commission: str, tax: str, currency: str) -> None:
        with self._conn:
            self._conn.execute(
                """
                UPDATE executions
                SET commission = ?, tax = ?, commission_currency = ?
                WHERE exec_id = ?
                """,
                (commission, tax, currency, exec_id),
            )

    def upsert_order(self, order: OrderRecord) -> None:
        updated_at = format_utc(order.updated_at or self._clock.now())
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO order_snapshots (
                    intent_id, order_id, correlation_id, config_version,
                    status, filled_qty, remaining_qty, cancelled_qty, payload_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(intent_id) DO UPDATE SET
                    order_id = excluded.order_id,
                    status = excluded.status,
                    filled_qty = excluded.filled_qty,
                    remaining_qty = excluded.remaining_qty,
                    cancelled_qty = excluded.cancelled_qty,
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at
                """,
                (
                    order.intent_id,
                    order.order_id,
                    order.correlation_id,
                    order.config_version,
                    order.status.value,
                    str(order.filled_qty),
                    str(order.remaining_qty),
                    str(order.cancelled_qty),
                    json.dumps(order.to_dict(), sort_keys=True),
                    updated_at,
                ),
            )

    def record_reconciliation(self, report: ReconciliationReport) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO reconciliations (correlation_id, timestamp, matched, payload_json)
                VALUES (?, ?, ?, ?)
                """,
                (
                    report.correlation_id,
                    format_utc(report.timestamp),
                    1 if report.matched else 0,
                    json.dumps(report.to_dict(), sort_keys=True),
                ),
            )

    def list_events(
        self,
        *,
        correlation_id: Optional[str] = None,
        event_type: Optional[str] = None,
        limit: int = 200,
    ) -> List[Dict[str, Any]]:
        query = "SELECT id, timestamp, correlation_id, config_version, event_type, payload_json FROM audit_events"
        clauses: List[str] = []
        params: List[Any] = []
        if correlation_id:
            clauses.append("correlation_id = ?")
            params.append(correlation_id)
        if event_type:
            clauses.append("event_type = ?")
            params.append(event_type)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY id ASC LIMIT ?"
        params.append(limit)
        rows = self._conn.execute(query, params).fetchall()
        return [
            {
                "id": row["id"],
                "timestamp": row["timestamp"],
                "correlation_id": row["correlation_id"],
                "config_version": row["config_version"],
                "event_type": row["event_type"],
                "payload": json.loads(row["payload_json"]),
            }
            for row in rows
        ]

    def list_executions(self) -> List[Dict[str, Any]]:
        rows = self._conn.execute("SELECT * FROM executions ORDER BY timestamp ASC, exec_id ASC").fetchall()
        return [dict(row) for row in rows]

    def latest_reconciliation(self) -> Optional[Dict[str, Any]]:
        row = self._conn.execute(
            "SELECT payload_json FROM reconciliations ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return json.loads(row["payload_json"]) if row else None
