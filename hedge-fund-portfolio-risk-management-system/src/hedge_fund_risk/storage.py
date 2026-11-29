"""Local SQLite persistence adapter for risk reports and separate breach acknowledgements.

Separated from domain logic as a clean persistence boundary. Optionally supports
DuckDB analytical inspection when duckdb is installed.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

from .limits import acknowledge_breach
from .models import (
    BreachAcknowledgement,
    BreachRecord,
    BreachStatus,
    DailyRiskReport,
    LimitSeverity,
)
from .report import report_to_json


class RiskAuditStore:
    """SQLite-backed audit store for daily risk runs and breach escalation workflow."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS risk_reports (
                    correlation_id TEXT PRIMARY KEY,
                    fund_id TEXT NOT NULL,
                    as_of_date TEXT NOT NULL,
                    generated_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    status_reason TEXT NOT NULL,
                    config_version TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    nav_gbp TEXT NOT NULL,
                    report_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS breaches (
                    breach_id TEXT PRIMARY KEY,
                    correlation_id TEXT NOT NULL,
                    as_of_date TEXT NOT NULL,
                    limit_id TEXT NOT NULL,
                    limit_name TEXT NOT NULL,
                    metric TEXT NOT NULL,
                    observed_value REAL NOT NULL,
                    threshold REAL NOT NULL,
                    severity TEXT NOT NULL,
                    escalation_owner TEXT NOT NULL,
                    sla_minutes INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (correlation_id) REFERENCES risk_reports (correlation_id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS breach_acknowledgements (
                    breach_id TEXT PRIMARY KEY,
                    acknowledged_by TEXT NOT NULL,
                    acknowledged_at TEXT NOT NULL,
                    rationale TEXT NOT NULL,
                    action_plan TEXT NOT NULL,
                    FOREIGN KEY (breach_id) REFERENCES breaches (breach_id)
                )
                """
            )

    def save_report(self, report: DailyRiskReport) -> None:
        """Persist a daily risk report and any generated OPEN breach records."""
        payload_json = report_to_json(report)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO risk_reports (
                    correlation_id, fund_id, as_of_date, generated_at,
                    status, status_reason, config_version, config_hash,
                    nav_gbp, report_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    report.correlation_id,
                    report.fund_id,
                    report.as_of_date,
                    report.generated_at,
                    report.status.value,
                    report.status_reason,
                    report.config_version,
                    report.config_hash,
                    str(report.snapshot.nav_gbp),
                    payload_json,
                ),
            )
            for br in report.breaches:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO breaches (
                        breach_id, correlation_id, as_of_date, limit_id,
                        limit_name, metric, observed_value, threshold,
                        severity, escalation_owner, sla_minutes, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        br.breach_id,
                        br.correlation_id,
                        br.as_of_date,
                        br.limit_id,
                        br.limit_name,
                        br.metric,
                        br.observed_value,
                        br.threshold,
                        br.severity.value,
                        br.escalation_owner,
                        br.sla_minutes,
                        br.status.value,
                        br.created_at,
                    ),
                )

    def get_report_json(self, correlation_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT report_json FROM risk_reports WHERE correlation_id = ?",
                (correlation_id,),
            ).fetchone()
        return json.loads(row["report_json"]) if row else None

    def list_reports(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT correlation_id, fund_id, as_of_date, generated_at, status,
                       status_reason, config_version, nav_gbp
                FROM risk_reports
                ORDER BY generated_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_breach(self, breach_id: str) -> Optional[BreachRecord]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM breaches WHERE breach_id = ?", (breach_id,)
            ).fetchone()
            if row is None:
                return None
            ack_row = conn.execute(
                "SELECT * FROM breach_acknowledgements WHERE breach_id = ?", (breach_id,)
            ).fetchone()

        ack = (
            BreachAcknowledgement(
                breach_id=ack_row["breach_id"],
                acknowledged_by=ack_row["acknowledged_by"],
                acknowledged_at=ack_row["acknowledged_at"],
                rationale=ack_row["rationale"],
                action_plan=ack_row["action_plan"],
            )
            if ack_row
            else None
        )
        return BreachRecord(
            breach_id=row["breach_id"],
            correlation_id=row["correlation_id"],
            as_of_date=row["as_of_date"],
            limit_id=row["limit_id"],
            limit_name=row["limit_name"],
            metric=row["metric"],
            observed_value=float(row["observed_value"]),
            threshold=float(row["threshold"]),
            severity=LimitSeverity(row["severity"]),
            escalation_owner=row["escalation_owner"],
            sla_minutes=int(row["sla_minutes"]),
            status=BreachStatus(row["status"]),
            created_at=row["created_at"],
            acknowledgement=ack,
        )

    def list_breaches(self, status: Optional[str] = None) -> List[BreachRecord]:
        query = "SELECT breach_id FROM breaches"
        params: tuple = ()
        if status is not None:
            query += " WHERE status = ?"
            params = (status,)
        query += " ORDER BY created_at DESC"
        with self._connect() as conn:
            ids = [r["breach_id"] for r in conn.execute(query, params).fetchall()]
        result: List[BreachRecord] = []
        for bid in ids:
            rec = self.get_breach(bid)
            if rec is not None:
                result.append(rec)
        return result

    def record_breach_acknowledgement(
        self,
        breach_id: str,
        acknowledged_by: str,
        rationale: str,
        action_plan: str,
        acknowledged_at: Optional[str] = None,
    ) -> BreachRecord:
        """Separately acknowledge a persisted breach with immutable audit trail."""
        existing = self.get_breach(breach_id)
        if existing is None:
            raise KeyError(f"Breach {breach_id} not found in audit store")
        updated = acknowledge_breach(
            existing,
            acknowledged_by=acknowledged_by,
            rationale=rationale,
            action_plan=action_plan,
            acknowledged_at=acknowledged_at,
        )
        assert updated.acknowledgement is not None
        with self._connect() as conn:
            conn.execute(
                "UPDATE breaches SET status = ? WHERE breach_id = ?",
                (updated.status.value, updated.breach_id),
            )
            conn.execute(
                """
                INSERT INTO breach_acknowledgements (
                    breach_id, acknowledged_by, acknowledged_at, rationale, action_plan
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    updated.acknowledgement.breach_id,
                    updated.acknowledgement.acknowledged_by,
                    updated.acknowledgement.acknowledged_at,
                    updated.acknowledgement.rationale,
                    updated.acknowledgement.action_plan,
                ),
            )
        return updated
