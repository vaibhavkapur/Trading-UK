"""Structured correlation-ID audit trail (in-memory, JSONL, SQLite, and PostgreSQL schema)."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Optional

from oanda_engine.models import AuditRecord

POSTGRES_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS oanda_audit_events (
    id BIGSERIAL PRIMARY KEY,
    event_time TIMESTAMPTZ NOT NULL,
    event_type TEXT NOT NULL,
    correlation_id TEXT NOT NULL,
    config_version TEXT NOT NULL,
    account_id TEXT NOT NULL,
    outcome TEXT NOT NULL,
    details JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_oanda_audit_corr ON oanda_audit_events (correlation_id);
CREATE INDEX IF NOT EXISTS idx_oanda_audit_type ON oanda_audit_events (event_type);

CREATE TABLE IF NOT EXISTS oanda_transactions (
    transaction_id BIGINT PRIMARY KEY,
    account_id TEXT NOT NULL,
    event_time TIMESTAMPTZ NOT NULL,
    tx_type TEXT NOT NULL,
    instrument TEXT,
    units NUMERIC(20, 4),
    price NUMERIC(20, 6),
    pl_home NUMERIC(20, 4),
    financing_home NUMERIC(20, 4),
    account_balance NUMERIC(20, 4),
    client_order_id TEXT,
    raw_payload JSONB NOT NULL
);
""".strip()


class AuditStore:
    """Records inputs, config versions, decisions, and outcomes with correlation IDs."""

    def __init__(
        self,
        *,
        config_version: str,
        account_id: str,
        jsonl_path: Optional[Path] = None,
        sqlite_path: Optional[Path] = None,
    ) -> None:
        self._config_version = config_version
        self._account_id = account_id
        self._records: list[AuditRecord] = []
        self._jsonl_path = Path(jsonl_path) if jsonl_path else None
        self._sqlite_path = Path(sqlite_path) if sqlite_path else None
        if self._sqlite_path is not None:
            self._init_sqlite()

    def _init_sqlite(self) -> None:
        assert self._sqlite_path is not None
        self._sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self._sqlite_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS oanda_audit_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_time TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    correlation_id TEXT NOT NULL,
                    config_version TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    details_json TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def record(
        self,
        *,
        timestamp: datetime,
        event_type: str,
        correlation_id: str,
        outcome: str,
        details: Mapping[str, Any],
    ) -> AuditRecord:
        entry = AuditRecord(
            timestamp=timestamp,
            event_type=event_type,
            correlation_id=correlation_id,
            config_version=self._config_version,
            account_id=self._account_id,
            outcome=outcome,
            details=dict(details),
        )
        self._records.append(entry)
        serialized = entry.to_dict()

        if self._jsonl_path is not None:
            self._jsonl_path.parent.mkdir(parents=True, exist_ok=True)
            with self._jsonl_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(serialized, sort_keys=True) + "\n")

        if self._sqlite_path is not None:
            with sqlite3.connect(self._sqlite_path) as conn:
                conn.execute(
                    """
                    INSERT INTO oanda_audit_events
                        (event_time, event_type, correlation_id, config_version, account_id, outcome, details_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        serialized["timestamp"],
                        serialized["event_type"],
                        serialized["correlation_id"],
                        serialized["config_version"],
                        serialized["account_id"],
                        serialized["outcome"],
                        json.dumps(serialized["details"], sort_keys=True),
                    ),
                )
                conn.commit()

        return entry

    def list_records(self, *, correlation_id: Optional[str] = None) -> list[AuditRecord]:
        if correlation_id is None:
            return list(self._records)
        return [r for r in self._records if r.correlation_id == correlation_id]
