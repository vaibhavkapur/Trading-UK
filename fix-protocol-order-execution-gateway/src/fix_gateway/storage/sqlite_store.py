"""ACID SQLite persistent store for FIX sessions, message logs, OMS orders, executions, and audits."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
import threading
from typing import Any, Dict, List, Optional, Union

from fix_gateway.oms.models import ExecutionRecord, OrderRecord
from fix_gateway.storage.base import SessionStateRecord, StoredMessage


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class SqliteGatewayStore:
    """Thread-safe SQLite store (WAL mode) implementing SessionStore and OmsStore."""

    def __init__(self, db_path: Union[str, Path]) -> None:
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            if self._db_path != ":memory:":
                cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA foreign_keys=ON;")
            cur.executescript(
                """
                CREATE TABLE IF NOT EXISTS fix_sessions (
                    session_id TEXT PRIMARY KEY,
                    begin_string TEXT NOT NULL,
                    sender_comp_id TEXT NOT NULL,
                    target_comp_id TEXT NOT NULL,
                    next_in_seq INTEGER NOT NULL CHECK (next_in_seq >= 1),
                    next_out_seq INTEGER NOT NULL CHECK (next_out_seq >= 1),
                    config_version TEXT NOT NULL,
                    created_utc TEXT NOT NULL,
                    updated_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS fix_messages (
                    session_id TEXT NOT NULL,
                    direction TEXT NOT NULL CHECK (direction IN ('IN', 'OUT')),
                    msg_seq_num INTEGER NOT NULL CHECK (msg_seq_num >= 1),
                    msg_type TEXT NOT NULL,
                    sending_time TEXT NOT NULL,
                    poss_dup INTEGER NOT NULL DEFAULT 0,
                    correlation_id TEXT,
                    raw_message TEXT NOT NULL,
                    recorded_utc TEXT NOT NULL,
                    PRIMARY KEY (session_id, direction, msg_seq_num)
                );

                CREATE TABLE IF NOT EXISTS oms_orders (
                    cl_ord_id TEXT PRIMARY KEY,
                    orig_cl_ord_id TEXT,
                    order_id TEXT,
                    correlation_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    account TEXT,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    ord_type TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    order_qty TEXT NOT NULL,
                    price TEXT,
                    cum_qty TEXT NOT NULL DEFAULT '0',
                    leaves_qty TEXT NOT NULL,
                    avg_px TEXT NOT NULL DEFAULT '0',
                    ord_status TEXT NOT NULL,
                    last_exec_id TEXT,
                    reject_reason TEXT,
                    config_version TEXT NOT NULL,
                    created_utc TEXT NOT NULL,
                    updated_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS oms_cl_ord_links (
                    child_cl_ord_id TEXT PRIMARY KEY,
                    root_cl_ord_id TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS oms_executions (
                    session_id TEXT NOT NULL,
                    exec_id TEXT NOT NULL,
                    cl_ord_id TEXT NOT NULL,
                    order_id TEXT NOT NULL,
                    exec_type TEXT NOT NULL,
                    ord_status TEXT NOT NULL,
                    last_qty TEXT NOT NULL DEFAULT '0',
                    last_px TEXT NOT NULL DEFAULT '0',
                    cum_qty TEXT NOT NULL DEFAULT '0',
                    leaves_qty TEXT NOT NULL DEFAULT '0',
                    avg_px TEXT NOT NULL DEFAULT '0',
                    poss_dup INTEGER NOT NULL DEFAULT 0,
                    recorded_utc TEXT NOT NULL,
                    PRIMARY KEY (session_id, exec_id)
                );

                CREATE TABLE IF NOT EXISTS audit_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    correlation_id TEXT NOT NULL,
                    session_id TEXT,
                    event_type TEXT NOT NULL,
                    config_version TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    recorded_utc TEXT NOT NULL
                );
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---- SessionStore methods ----

    def load_or_create_session(
        self,
        session_id: str,
        begin_string: str,
        sender_comp_id: str,
        target_comp_id: str,
        config_version: str,
    ) -> SessionStateRecord:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM fix_sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
            if row is not None:
                return SessionStateRecord(
                    session_id=row["session_id"],
                    begin_string=row["begin_string"],
                    sender_comp_id=row["sender_comp_id"],
                    target_comp_id=row["target_comp_id"],
                    next_in_seq=int(row["next_in_seq"]),
                    next_out_seq=int(row["next_out_seq"]),
                    config_version=row["config_version"],
                    created_utc=row["created_utc"],
                    updated_utc=row["updated_utc"],
                )
            now = _utc_now_iso()
            self._conn.execute(
                """
                INSERT INTO fix_sessions (
                    session_id, begin_string, sender_comp_id, target_comp_id,
                    next_in_seq, next_out_seq, config_version, created_utc, updated_utc
                ) VALUES (?, ?, ?, ?, 1, 1, ?, ?, ?)
                """,
                (session_id, begin_string, sender_comp_id, target_comp_id, config_version, now, now),
            )
            self._conn.commit()
            return SessionStateRecord(
                session_id=session_id,
                begin_string=begin_string,
                sender_comp_id=sender_comp_id,
                target_comp_id=target_comp_id,
                next_in_seq=1,
                next_out_seq=1,
                config_version=config_version,
                created_utc=now,
                updated_utc=now,
            )

    def save_sequences(self, session_id: str, next_in_seq: int, next_out_seq: int) -> None:
        with self._lock:
            self._conn.execute(
                """
                UPDATE fix_sessions
                SET next_in_seq = ?, next_out_seq = ?, updated_utc = ?
                WHERE session_id = ?
                """,
                (next_in_seq, next_out_seq, _utc_now_iso(), session_id),
            )
            self._conn.commit()

    def reset_session(self, session_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM fix_messages WHERE session_id = ?", (session_id,))
            self._conn.execute(
                """
                UPDATE fix_sessions
                SET next_in_seq = 1, next_out_seq = 1, updated_utc = ?
                WHERE session_id = ?
                """,
                (_utc_now_iso(), session_id),
            )
            self._conn.commit()

    def store_message(
        self,
        session_id: str,
        direction: str,
        msg_seq_num: int,
        msg_type: str,
        sending_time: str,
        raw_message: str,
        poss_dup: bool = False,
        correlation_id: Optional[str] = None,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO fix_messages (
                    session_id, direction, msg_seq_num, msg_type, sending_time,
                    poss_dup, correlation_id, raw_message, recorded_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    direction,
                    msg_seq_num,
                    msg_type,
                    sending_time,
                    1 if poss_dup else 0,
                    correlation_id,
                    raw_message,
                    _utc_now_iso(),
                ),
            )
            self._conn.commit()

    def get_outbound_messages(
        self, session_id: str, begin_seq: int, end_seq: int
    ) -> List[StoredMessage]:
        with self._lock:
            if end_seq == 0:
                rows = self._conn.execute(
                    """
                    SELECT * FROM fix_messages
                    WHERE session_id = ? AND direction = 'OUT' AND msg_seq_num >= ?
                    ORDER BY msg_seq_num ASC
                    """,
                    (session_id, begin_seq),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT * FROM fix_messages
                    WHERE session_id = ? AND direction = 'OUT'
                      AND msg_seq_num >= ? AND msg_seq_num <= ?
                    ORDER BY msg_seq_num ASC
                    """,
                    (session_id, begin_seq, end_seq),
                ).fetchall()
            return [
                StoredMessage(
                    session_id=r["session_id"],
                    direction=r["direction"],
                    msg_seq_num=int(r["msg_seq_num"]),
                    msg_type=r["msg_type"],
                    sending_time=r["sending_time"],
                    poss_dup=bool(r["poss_dup"]),
                    correlation_id=r["correlation_id"],
                    raw_message=r["raw_message"],
                    recorded_utc=r["recorded_utc"],
                )
                for r in rows
            ]

    def record_audit_event(
        self,
        correlation_id: str,
        session_id: Optional[str],
        event_type: str,
        config_version: str,
        payload: Dict[str, Any],
        outcome: str,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO audit_events (
                    correlation_id, session_id, event_type, config_version,
                    payload_json, outcome, recorded_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    correlation_id,
                    session_id,
                    event_type,
                    config_version,
                    json.dumps(payload, sort_keys=True, default=str),
                    outcome,
                    _utc_now_iso(),
                ),
            )
            self._conn.commit()

    # ---- OmsStore methods ----

    def upsert_order(self, order: OrderRecord) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO oms_orders (
                    cl_ord_id, orig_cl_ord_id, order_id, correlation_id, session_id,
                    account, symbol, side, ord_type, currency, order_qty, price,
                    cum_qty, leaves_qty, avg_px, ord_status, last_exec_id,
                    reject_reason, config_version, created_utc, updated_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    order.cl_ord_id,
                    order.orig_cl_ord_id,
                    order.order_id,
                    order.correlation_id,
                    order.session_id,
                    order.account,
                    order.symbol,
                    order.side,
                    order.ord_type,
                    order.currency,
                    str(order.order_qty),
                    str(order.price) if order.price is not None else None,
                    str(order.cum_qty),
                    str(order.leaves_qty),
                    str(order.avg_px),
                    order.ord_status,
                    order.last_exec_id,
                    order.reject_reason,
                    order.config_version,
                    order.created_utc,
                    order.updated_utc,
                ),
            )
            self._conn.execute(
                "INSERT OR IGNORE INTO oms_cl_ord_links (child_cl_ord_id, root_cl_ord_id) VALUES (?, ?)",
                (order.cl_ord_id, order.cl_ord_id),
            )
            self._conn.commit()

    def link_cl_ord_id(self, child_cl_ord_id: str, root_cl_ord_id: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO oms_cl_ord_links (child_cl_ord_id, root_cl_ord_id) VALUES (?, ?)",
                (child_cl_ord_id, root_cl_ord_id),
            )
            self._conn.commit()

    def _row_to_order(self, row: sqlite3.Row) -> OrderRecord:
        return OrderRecord(
            cl_ord_id=row["cl_ord_id"],
            orig_cl_ord_id=row["orig_cl_ord_id"],
            order_id=row["order_id"],
            correlation_id=row["correlation_id"],
            session_id=row["session_id"],
            account=row["account"],
            symbol=row["symbol"],
            side=row["side"],
            ord_type=row["ord_type"],
            currency=row["currency"],
            order_qty=Decimal(row["order_qty"]),
            price=Decimal(row["price"]) if row["price"] is not None else None,
            cum_qty=Decimal(row["cum_qty"]),
            leaves_qty=Decimal(row["leaves_qty"]),
            avg_px=Decimal(row["avg_px"]),
            ord_status=row["ord_status"],
            last_exec_id=row["last_exec_id"],
            reject_reason=row["reject_reason"],
            config_version=row["config_version"],
            created_utc=row["created_utc"],
            updated_utc=row["updated_utc"],
        )

    def get_order_by_cl_ord_id(self, cl_ord_id: str) -> Optional[OrderRecord]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM oms_orders WHERE cl_ord_id = ?", (cl_ord_id,)
            ).fetchone()
            return self._row_to_order(row) if row is not None else None

    def get_order_by_any_cl_ord_id(self, cl_ord_id: str) -> Optional[OrderRecord]:
        with self._lock:
            direct = self.get_order_by_cl_ord_id(cl_ord_id)
            if direct is not None:
                return direct
            link = self._conn.execute(
                "SELECT root_cl_ord_id FROM oms_cl_ord_links WHERE child_cl_ord_id = ?",
                (cl_ord_id,),
            ).fetchone()
            if link is not None:
                return self.get_order_by_cl_ord_id(link["root_cl_ord_id"])
            return None

    def list_orders(self) -> List[OrderRecord]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM oms_orders ORDER BY created_utc ASC, cl_ord_id ASC"
            ).fetchall()
            return [self._row_to_order(r) for r in rows]

    def has_execution(self, session_id: str, exec_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM oms_executions WHERE session_id = ? AND exec_id = ?",
                (session_id, exec_id),
            ).fetchone()
            return row is not None

    def record_execution_if_new(self, execution: ExecutionRecord) -> bool:
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO oms_executions (
                    session_id, exec_id, cl_ord_id, order_id, exec_type, ord_status,
                    last_qty, last_px, cum_qty, leaves_qty, avg_px, poss_dup, recorded_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    execution.session_id,
                    execution.exec_id,
                    execution.cl_ord_id,
                    execution.order_id,
                    execution.exec_type,
                    execution.ord_status,
                    str(execution.last_qty),
                    str(execution.last_px),
                    str(execution.cum_qty),
                    str(execution.leaves_qty),
                    str(execution.avg_px),
                    1 if execution.poss_dup else 0,
                    execution.recorded_utc,
                ),
            )
            self._conn.commit()
            return cur.rowcount == 1

    def list_executions(self, cl_ord_id: Optional[str] = None) -> List[ExecutionRecord]:
        with self._lock:
            if cl_ord_id is not None:
                rows = self._conn.execute(
                    "SELECT * FROM oms_executions WHERE cl_ord_id = ? ORDER BY recorded_utc ASC, exec_id ASC",
                    (cl_ord_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM oms_executions ORDER BY recorded_utc ASC, exec_id ASC"
                ).fetchall()
            return [
                ExecutionRecord(
                    session_id=r["session_id"],
                    exec_id=r["exec_id"],
                    cl_ord_id=r["cl_ord_id"],
                    order_id=r["order_id"],
                    exec_type=r["exec_type"],
                    ord_status=r["ord_status"],
                    last_qty=Decimal(r["last_qty"]),
                    last_px=Decimal(r["last_px"]),
                    cum_qty=Decimal(r["cum_qty"]),
                    leaves_qty=Decimal(r["leaves_qty"]),
                    avg_px=Decimal(r["avg_px"]),
                    poss_dup=bool(r["poss_dup"]),
                    recorded_utc=r["recorded_utc"],
                )
                for r in rows
            ]

    def list_audit_events(self, correlation_id: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock:
            if correlation_id is not None:
                rows = self._conn.execute(
                    "SELECT * FROM audit_events WHERE correlation_id = ? ORDER BY event_id ASC",
                    (correlation_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM audit_events ORDER BY event_id ASC"
                ).fetchall()
            return [
                {
                    "event_id": r["event_id"],
                    "correlation_id": r["correlation_id"],
                    "session_id": r["session_id"],
                    "event_type": r["event_type"],
                    "config_version": r["config_version"],
                    "payload": json.loads(r["payload_json"]),
                    "outcome": r["outcome"],
                    "recorded_utc": r["recorded_utc"],
                }
                for r in rows
            ]
