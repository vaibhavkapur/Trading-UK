"""Zero-config SQLite persistence implementation using the shared DDL schema."""

from __future__ import annotations

import json
import sqlite3
from decimal import Decimal
from pathlib import Path
from typing import Dict, List, Optional, Set

from compliance_agent.domain.models import (
    AuditRecord,
    CaseSummary,
    Decision,
    EvaluationResult,
    KillSwitchRecord,
    Priority,
    QueueStatus,
    ReviewerQueueItem,
    RuleCheckResult,
    RuleOutcome,
    parse_decimal,
    quantize_money,
)
from compliance_agent.storage.base import ComplianceStore


DEFAULT_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS compliance_evaluations (
    case_id TEXT PRIMARY KEY,
    correlation_id TEXT NOT NULL,
    client_order_id TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    instrument TEXT NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('PASS', 'REVIEW', 'BLOCK')),
    policy_version TEXT NOT NULL,
    policy_hash TEXT NOT NULL,
    evaluated_at_utc TEXT NOT NULL,
    order_payload_json TEXT NOT NULL,
    rule_results_json TEXT NOT NULL,
    fca_themes_json TEXT NOT NULL,
    evidence_snapshot_json TEXT NOT NULL,
    injection_detected INTEGER NOT NULL DEFAULT 0,
    summary_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_eval_client_order ON compliance_evaluations (client_order_id);
CREATE INDEX IF NOT EXISTS idx_eval_strategy ON compliance_evaluations (strategy_id);
CREATE INDEX IF NOT EXISTS idx_eval_decision ON compliance_evaluations (decision);

CREATE TABLE IF NOT EXISTS reviewer_queue (
    case_id TEXT PRIMARY KEY,
    correlation_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'UPHELD', 'OVERRIDDEN', 'ESCALATED', 'EVIDENCE_REQUESTED')),
    deterministic_decision TEXT NOT NULL CHECK (deterministic_decision IN ('PASS', 'REVIEW', 'BLOCK')),
    effective_decision TEXT NOT NULL CHECK (effective_decision IN ('PASS', 'REVIEW', 'BLOCK')),
    priority TEXT NOT NULL CHECK (priority IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
    created_at_utc TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL,
    assigned_reviewer TEXT,
    override_reason TEXT,
    policy_version TEXT NOT NULL,
    FOREIGN KEY (case_id) REFERENCES compliance_evaluations (case_id)
);

CREATE TABLE IF NOT EXISTS audit_history (
    audit_id TEXT PRIMARY KEY,
    case_id TEXT,
    correlation_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    reviewer_identity TEXT NOT NULL,
    previous_decision TEXT,
    new_decision TEXT,
    reason TEXT NOT NULL,
    details_json TEXT NOT NULL,
    created_at_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_case ON audit_history (case_id);
CREATE INDEX IF NOT EXISTS idx_audit_corr ON audit_history (correlation_id);

CREATE TABLE IF NOT EXISTS kill_switch_state (
    scope TEXT PRIMARY KEY,
    active INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);
"""


class SqliteComplianceStore(ComplianceStore):
    """SQLite-backed ComplianceStore suitable for offline demos, tests, and local runs."""

    def __init__(self, db_path: str = ":memory:", schema_path: Optional[Path] = None) -> None:
        self._db_path = db_path
        self._schema_path = schema_path
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self.initialize()

    def close(self) -> None:
        self._conn.close()

    def initialize(self) -> None:
        sql = (
            self._schema_path.read_text(encoding="utf-8")
            if self._schema_path and self._schema_path.exists()
            else DEFAULT_SCHEMA_SQL
        )
        with self._conn:
            self._conn.executescript(sql)

    def save_evaluation(
        self,
        result: EvaluationResult,
        summary: Optional[CaseSummary] = None,
    ) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO compliance_evaluations (
                    case_id, correlation_id, client_order_id, strategy_id, instrument,
                    decision, policy_version, policy_hash, evaluated_at_utc,
                    order_payload_json, rule_results_json, fca_themes_json,
                    evidence_snapshot_json, injection_detected, summary_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    result.case_id,
                    result.correlation_id,
                    result.client_order_id,
                    result.strategy_id,
                    result.instrument,
                    result.decision.value,
                    result.policy_version,
                    result.policy_hash,
                    result.evaluated_at_utc,
                    json.dumps(result.order_payload, sort_keys=True),
                    json.dumps([r.to_dict() for r in result.rule_results], sort_keys=True),
                    json.dumps(list(result.fca_themes)),
                    json.dumps(result.evidence_snapshot, sort_keys=True),
                    1 if result.injection_detected else 0,
                    json.dumps(summary.to_dict(), sort_keys=True) if summary else None,
                ),
            )

    def update_summary(self, case_id: str, summary: CaseSummary) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE compliance_evaluations SET summary_json = ? WHERE case_id = ?",
                (json.dumps(summary.to_dict(), sort_keys=True), case_id),
            )

    def _row_to_evaluation(self, row: sqlite3.Row) -> EvaluationResult:
        raw_rules = json.loads(row["rule_results_json"])
        rules = tuple(
            RuleCheckResult(
                rule_id=r["rule_id"],
                rule_name=r["rule_name"],
                outcome=RuleOutcome(r["outcome"]),
                severity=r["severity"],
                overridable=bool(r["overridable"]),
                fca_themes=tuple(r["fca_themes"]),
                message=r["message"],
                evidence=dict(r.get("evidence", {})),
            )
            for r in raw_rules
        )
        evidence_snapshot = json.loads(row["evidence_snapshot_json"])
        findings = tuple(evidence_snapshot.get("injection_findings", []))
        return EvaluationResult(
            case_id=row["case_id"],
            correlation_id=row["correlation_id"],
            client_order_id=row["client_order_id"],
            strategy_id=row["strategy_id"],
            instrument=row["instrument"],
            decision=Decision(row["decision"]),
            policy_version=row["policy_version"],
            policy_hash=row["policy_hash"],
            evaluated_at_utc=row["evaluated_at_utc"],
            order_payload=json.loads(row["order_payload_json"]),
            rule_results=rules,
            fca_themes=tuple(json.loads(row["fca_themes_json"])),
            evidence_snapshot=evidence_snapshot,
            injection_detected=bool(row["injection_detected"]),
            injection_findings=findings,
        )

    def _json_to_summary(self, raw_json: Optional[str]) -> Optional[CaseSummary]:
        if not raw_json:
            return None
        d = json.loads(raw_json)
        return CaseSummary(
            case_id=d["case_id"],
            correlation_id=d["correlation_id"],
            deterministic_decision=Decision(d["deterministic_decision"]),
            policy_version=d["policy_version"],
            provider_name=d["provider_name"],
            generated_at_utc=d["generated_at_utc"],
            executive_summary=d["executive_summary"],
            breached_or_flagged_rules=tuple(d["breached_or_flagged_rules"]),
            mapped_fca_themes=tuple(d["mapped_fca_themes"]),
            missing_evidence=tuple(d["missing_evidence"]),
            reviewer_questions=tuple(d["reviewer_questions"]),
            injection_warnings=tuple(d["injection_warnings"]),
            regulatory_disclaimer=d["regulatory_disclaimer"],
        )

    def get_evaluation(self, case_id: str) -> Optional[EvaluationResult]:
        cur = self._conn.execute(
            "SELECT * FROM compliance_evaluations WHERE case_id = ?", (case_id,)
        )
        row = cur.fetchone()
        return self._row_to_evaluation(row) if row else None

    def get_summary(self, case_id: str) -> Optional[CaseSummary]:
        cur = self._conn.execute(
            "SELECT summary_json FROM compliance_evaluations WHERE case_id = ?", (case_id,)
        )
        row = cur.fetchone()
        return self._json_to_summary(row["summary_json"]) if row else None

    def list_evaluations(self, limit: int = 100) -> List[EvaluationResult]:
        cur = self._conn.execute(
            "SELECT * FROM compliance_evaluations ORDER BY evaluated_at_utc ASC, rowid ASC LIMIT ?",
            (limit,),
        )
        return [self._row_to_evaluation(r) for r in cur.fetchall()]

    def get_prior_client_order_ids(self) -> Set[str]:
        cur = self._conn.execute("SELECT DISTINCT client_order_id FROM compliance_evaluations")
        return {str(r["client_order_id"]) for r in cur.fetchall()}

    def get_daily_passed_notional_gbp(self, strategy_id: str, date_prefix_utc: str) -> Decimal:
        cur = self._conn.execute(
            """
            SELECT e.decision, e.evidence_snapshot_json, q.effective_decision
            FROM compliance_evaluations e
            LEFT JOIN reviewer_queue q ON e.case_id = q.case_id
            WHERE e.strategy_id = ? AND e.evaluated_at_utc LIKE ?
            """,
            (strategy_id, f"{date_prefix_utc}%"),
        )
        total = Decimal("0.00")
        for row in cur.fetchall():
            effective = row["effective_decision"] or row["decision"]
            if effective == Decision.PASS.value:
                snapshot = json.loads(row["evidence_snapshot_json"])
                val = parse_decimal(snapshot.get("computed_order_notional_gbp"))
                if val is not None:
                    total += val
        return quantize_money(total)

    def upsert_queue_item(self, item: ReviewerQueueItem) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO reviewer_queue (
                    case_id, correlation_id, status, deterministic_decision,
                    effective_decision, priority, created_at_utc, updated_at_utc,
                    assigned_reviewer, override_reason, policy_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(case_id) DO UPDATE SET
                    status = excluded.status,
                    effective_decision = excluded.effective_decision,
                    priority = excluded.priority,
                    updated_at_utc = excluded.updated_at_utc,
                    assigned_reviewer = excluded.assigned_reviewer,
                    override_reason = excluded.override_reason,
                    policy_version = excluded.policy_version
                """,
                (
                    item.case_id,
                    item.correlation_id,
                    item.status.value,
                    item.deterministic_decision.value,
                    item.effective_decision.value,
                    item.priority.value,
                    item.created_at_utc,
                    item.updated_at_utc,
                    item.assigned_reviewer,
                    item.override_reason,
                    item.policy_version,
                ),
            )

    def _row_to_queue_item(self, row: sqlite3.Row) -> ReviewerQueueItem:
        return ReviewerQueueItem(
            case_id=row["case_id"],
            correlation_id=row["correlation_id"],
            status=QueueStatus(row["status"]),
            deterministic_decision=Decision(row["deterministic_decision"]),
            effective_decision=Decision(row["effective_decision"]),
            priority=Priority(row["priority"]),
            created_at_utc=row["created_at_utc"],
            updated_at_utc=row["updated_at_utc"],
            policy_version=row["policy_version"],
            assigned_reviewer=row["assigned_reviewer"],
            override_reason=row["override_reason"],
        )

    def get_queue_item(self, case_id: str) -> Optional[ReviewerQueueItem]:
        cur = self._conn.execute("SELECT * FROM reviewer_queue WHERE case_id = ?", (case_id,))
        row = cur.fetchone()
        return self._row_to_queue_item(row) if row else None

    def list_queue_items(self, status: Optional[str] = None) -> List[ReviewerQueueItem]:
        if status:
            cur = self._conn.execute(
                "SELECT * FROM reviewer_queue WHERE status = ? ORDER BY created_at_utc ASC, rowid ASC",
                (status,),
            )
        else:
            cur = self._conn.execute(
                "SELECT * FROM reviewer_queue ORDER BY created_at_utc ASC, rowid ASC"
            )
        return [self._row_to_queue_item(r) for r in cur.fetchall()]

    def append_audit(self, record: AuditRecord) -> None:
        if not record.policy_version or not record.policy_version.strip():
            raise ValueError("AuditRecord requires non-empty policy_version")
        if not record.reviewer_identity or not record.reviewer_identity.strip():
            raise ValueError("AuditRecord requires non-empty reviewer_identity")
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO audit_history (
                    audit_id, case_id, correlation_id, event_type,
                    policy_version, reviewer_identity, previous_decision,
                    new_decision, reason, details_json, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.audit_id,
                    record.case_id,
                    record.correlation_id,
                    record.event_type,
                    record.policy_version,
                    record.reviewer_identity,
                    record.previous_decision,
                    record.new_decision,
                    record.reason,
                    json.dumps(record.details, sort_keys=True),
                    record.created_at_utc,
                ),
            )

    def _row_to_audit(self, row: sqlite3.Row) -> AuditRecord:
        return AuditRecord(
            audit_id=row["audit_id"],
            case_id=row["case_id"],
            correlation_id=row["correlation_id"],
            event_type=row["event_type"],
            policy_version=row["policy_version"],
            reviewer_identity=row["reviewer_identity"],
            previous_decision=row["previous_decision"],
            new_decision=row["new_decision"],
            reason=row["reason"],
            details=json.loads(row["details_json"]),
            created_at_utc=row["created_at_utc"],
        )

    def list_audit_records(
        self,
        case_id: Optional[str] = None,
        correlation_id: Optional[str] = None,
    ) -> List[AuditRecord]:
        clauses: List[str] = []
        params: List[str] = []
        if case_id:
            clauses.append("case_id = ?")
            params.append(case_id)
        if correlation_id:
            clauses.append("correlation_id = ?")
            params.append(correlation_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        cur = self._conn.execute(
            f"SELECT * FROM audit_history {where} ORDER BY created_at_utc ASC, rowid ASC",
            tuple(params),
        )
        return [self._row_to_audit(r) for r in cur.fetchall()]

    def set_kill_switch(self, record: KillSwitchRecord) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO kill_switch_state (
                    scope, active, reason, updated_by, policy_version, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(scope) DO UPDATE SET
                    active = excluded.active,
                    reason = excluded.reason,
                    updated_by = excluded.updated_by,
                    policy_version = excluded.policy_version,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (
                    record.scope,
                    1 if record.active else 0,
                    record.reason,
                    record.updated_by,
                    record.policy_version,
                    record.updated_at_utc,
                ),
            )

    def get_active_kill_switches(self) -> Dict[str, str]:
        cur = self._conn.execute("SELECT scope, reason FROM kill_switch_state WHERE active = 1")
        return {str(r["scope"]): str(r["reason"]) for r in cur.fetchall()}

    def list_kill_switches(self) -> List[KillSwitchRecord]:
        cur = self._conn.execute("SELECT * FROM kill_switch_state ORDER BY scope ASC")
        return [
            KillSwitchRecord(
                scope=r["scope"],
                active=bool(r["active"]),
                reason=r["reason"],
                updated_by=r["updated_by"],
                policy_version=r["policy_version"],
                updated_at_utc=r["updated_at_utc"],
            )
            for r in cur.fetchall()
        ]
