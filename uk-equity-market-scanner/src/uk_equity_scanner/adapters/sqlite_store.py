"""SQLite WAL persistence store for scheduled snapshots, deduplicated alerts, and audit logs."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from uk_equity_scanner.domain.models import (
    AlertEvent,
    ScreeningResult,
    format_utc_timestamp,
)


class SQLiteScannerStore:
    """SQLite store with WAL mode and UNIQUE dedupe constraints for alerts."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS snapshots (
                    snapshot_id TEXT PRIMARY KEY,
                    correlation_id TEXT NOT NULL,
                    config_version TEXT NOT NULL,
                    as_of TEXT NOT NULL,
                    dsl TEXT NOT NULL,
                    sort_by TEXT NOT NULL,
                    sort_dir TEXT NOT NULL,
                    data_licence TEXT NOT NULL,
                    universe_active_count INTEGER NOT NULL,
                    fresh_eligible_count INTEGER NOT NULL,
                    matched_count INTEGER NOT NULL,
                    returned_count INTEGER NOT NULL,
                    excluded_stale_count INTEGER NOT NULL,
                    excluded_inactive_count INTEGER NOT NULL,
                    excluded_invalid_count INTEGER NOT NULL,
                    future_filings_blocked_count INTEGER NOT NULL,
                    result_digest TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_snapshots_as_of ON snapshots(as_of);

                CREATE TABLE IF NOT EXISTS alerts (
                    alert_id TEXT PRIMARY KEY,
                    dedupe_key TEXT NOT NULL UNIQUE,
                    rule_id TEXT NOT NULL,
                    rule_name TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    isin TEXT NOT NULL,
                    ticker TEXT NOT NULL,
                    window_bucket TEXT NOT NULL,
                    as_of TEXT NOT NULL,
                    correlation_id TEXT NOT NULL,
                    config_version TEXT NOT NULL,
                    price_gbp TEXT,
                    quote_timestamp TEXT,
                    price_source TEXT,
                    metrics_json TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_alerts_rule_isin ON alerts(rule_id, isin);
                CREATE INDEX IF NOT EXISTS idx_alerts_as_of ON alerts(as_of);
                """
            )

    def save_snapshot(self, result: ScreeningResult) -> None:
        payload = json.dumps(result.to_dict(), sort_keys=True)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO snapshots (
                    snapshot_id, correlation_id, config_version, as_of, dsl,
                    sort_by, sort_dir, data_licence,
                    universe_active_count, fresh_eligible_count, matched_count,
                    returned_count, excluded_stale_count, excluded_inactive_count,
                    excluded_invalid_count, future_filings_blocked_count,
                    result_digest, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    result.snapshot_id,
                    result.correlation_id,
                    result.config_version,
                    format_utc_timestamp(result.as_of),
                    result.dsl,
                    result.sort_by,
                    result.sort_dir,
                    result.data_licence,
                    result.universe_active_count,
                    result.fresh_eligible_count,
                    result.matched_count,
                    result.returned_count,
                    result.excluded_stale_count,
                    result.excluded_inactive_count,
                    result.excluded_invalid_count,
                    result.future_filings_blocked_count,
                    result.result_digest,
                    payload,
                ),
            )

    def get_snapshot(self, snapshot_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM snapshots WHERE snapshot_id = ?",
                (snapshot_id,),
            ).fetchone()
        if row is None:
            return None
        return json.loads(row["payload_json"])

    def list_snapshots(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT snapshot_id, correlation_id, config_version, as_of, dsl,
                       sort_by, sort_dir, data_licence, matched_count,
                       excluded_stale_count, future_filings_blocked_count, result_digest
                FROM snapshots
                ORDER BY as_of DESC, snapshot_id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def record_alert_if_new(self, alert: AlertEvent) -> bool:
        """Atomically insert alert if dedupe_key is unseen; returns True iff inserted."""
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO alerts (
                    alert_id, dedupe_key, rule_id, rule_name, severity,
                    isin, ticker, window_bucket, as_of, correlation_id,
                    config_version, price_gbp, quote_timestamp, price_source,
                    metrics_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    alert.alert_id,
                    alert.dedupe_key,
                    alert.rule_id,
                    alert.rule_name,
                    alert.severity,
                    alert.isin,
                    alert.ticker,
                    alert.window_bucket,
                    format_utc_timestamp(alert.as_of),
                    alert.correlation_id,
                    alert.config_version,
                    alert.price_gbp,
                    alert.quote_timestamp,
                    alert.price_source,
                    json.dumps(alert.metrics_snapshot, sort_keys=True),
                ),
            )
            return cur.rowcount == 1

    def list_alerts(
        self,
        *,
        rule_id: Optional[str] = None,
        isin: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        clauses = []
        params: List[Any] = []
        if rule_id:
            clauses.append("rule_id = ?")
            params.append(rule_id)
        if isin:
            clauses.append("isin = ?")
            params.append(isin.upper())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT alert_id, dedupe_key, rule_id, rule_name, severity,
                       isin, ticker, window_bucket, as_of, correlation_id,
                       config_version, price_gbp, quote_timestamp, price_source,
                       metrics_json
                FROM alerts
                {where}
                ORDER BY as_of DESC, alert_id ASC
                LIMIT ?
                """,
                params,
            ).fetchall()
        results: List[Dict[str, Any]] = []
        for row in rows:
            d = dict(row)
            d["metrics_snapshot"] = json.loads(d.pop("metrics_json"))
            results.append(d)
        return results


class JsonlAuditLogger:
    """Append-only JSONL audit log capturing inputs, config versions, and correlation IDs."""

    def __init__(self, log_path: Path) -> None:
        self.log_path = Path(log_path)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)

    def log_event(
        self,
        *,
        event_type: str,
        correlation_id: str,
        config_version: str,
        as_of: datetime,
        payload: Dict[str, Any],
    ) -> None:
        record = {
            "event_type": event_type,
            "correlation_id": correlation_id,
            "config_version": config_version,
            "as_of": format_utc_timestamp(as_of),
            "payload": payload,
        }
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, sort_keys=True) + "\n")
