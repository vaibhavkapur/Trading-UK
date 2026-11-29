"""Optional PostgreSQL adapter implementing ComplianceStore via psycopg."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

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
from compliance_agent.storage.sqlite_store import DEFAULT_SCHEMA_SQL


class PostgresComplianceStore(ComplianceStore):
    """PostgreSQL store using psycopg v3 (installed via `pip install .[postgres]`).

    Credentials must be provided via environment variable (e.g., COMPLIANCE_DATABASE_URL),
    never committed to config files or Git.
    """

    def __init__(self, dsn: str, schema_path: Optional[Path] = None) -> None:
        try:
            import psycopg  # type: ignore
            from psycopg.rows import dict_row  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "psycopg is required for PostgresComplianceStore. Install optional extra `[postgres]` "
                "or use the default SQLite offline store."
            ) from exc

        self._schema_path = schema_path
        self._conn: Any = psycopg.connect(dsn, row_factory=dict_row)
        self.initialize()

    def close(self) -> None:
        self._conn.close()

    def initialize(self) -> None:
        sql = (
            self._schema_path.read_text(encoding="utf-8")
            if self._schema_path and self._schema_path.exists()
            else DEFAULT_SCHEMA_SQL
        )
        with self._conn.transaction():
            for stmt in [s.strip() for s in sql.split(";") if s.strip()]:
                self._conn.execute(stmt)

    def save_evaluation(
        self,
        result: EvaluationResult,
        summary: Optional[CaseSummary] = None,
    ) -> None:
        with self._conn.transaction():
            self._conn.execute(
                """
                INSERT INTO compliance_evaluations (
                    case_id, correlation_id, client_order_id, strategy_id, instrument,
                    decision, policy_version, policy_hash, evaluated_at_utc,
                    order_payload_json, rule_results_json, fca_themes_json,
                    evidence_snapshot_json, injection_detected, summary_json
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
        with self._conn.transaction():
            self._conn.execute(
                "UPDATE compliance_evaluations SET summary_json = %s WHERE case_id = %s",
                (json.dumps(summary.to_dict(), sort_keys=True), case_id),
            )

    def _row_to_evaluation(self, row: Dict[str, Any]) -> EvaluationResult:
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
            injection_findings=tuple(evidence_snapshot.get("injection_findings", [])),
        )

    def get_evaluation(self, case_id: str) -> Optional[EvaluationResult]:
        row = self._conn.execute(
            "SELECT * FROM compliance_evaluations WHERE case_id = %s", (case_id,)
        ).fetchone()
        return self._row_to_evaluation(row) if row else None

    def get_summary(self, case_id: str) -> Optional[CaseSummary]:
        row = self._conn.execute(
            "SELECT summary_json FROM compliance_evaluations WHERE case_id = %s", (case_id,)
        ).fetchone()
        if not row or not row["summary_json"]:
            return None
        d = json.loads(row["summary_json"])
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

    def list_evaluations(self, limit: int = 100) -> List[EvaluationResult]:
        rows = self._conn.execute(
            "SELECT * FROM compliance_evaluations ORDER BY evaluated_at_utc ASC LIMIT %s",
            (limit,),
        ).fetchall()
        return [self._row_to_evaluation(r) for r in rows]

    def get_prior_client_order_ids(self) -> Set[str]:
        rows = self._conn.execute(
            "SELECT DISTINCT client_order_id FROM compliance_evaluations"
        ).fetchall()
        return {str(r["client_order_id"]) for r in rows}

    def get_daily_passed_notional_gbp(self, strategy_id: str, date_prefix_utc: str) -> Decimal:
        rows = self._conn.execute(
            """
            SELECT e.decision, e.evidence_snapshot_json, q.effective_decision
            FROM compliance_evaluations e
            LEFT JOIN reviewer_queue q ON e.case_id = q.case_id
            WHERE e.strategy_id = %s AND e.evaluated_at_utc LIKE %s
            """,
            (strategy_id, f"{date_prefix_utc}%"),
        ).fetchall()
        total = Decimal("0.00")
        for row in rows:
            effective = row["effective_decision"] or row["decision"]
            if effective == Decision.PASS.value:
                snapshot = json.loads(row["evidence_snapshot_json"])
                val = parse_decimal(snapshot.get("computed_order_notional_gbp"))
                if val is not None:
                    total += val
        return quantize_money(total)

    def upsert_queue_item(self, item: ReviewerQueueItem) -> None:
        with self._conn.transaction():
            self._conn.execute(
                """
                INSERT INTO reviewer_queue (
                    case_id, correlation_id, status, deterministic_decision,
                    effective_decision, priority, created_at_utc, updated_at_utc,
                    assigned_reviewer, override_reason, policy_version
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT(case_id) DO UPDATE SET
                    status = EXCLUDED.status,
                    effective_decision = EXCLUDED.effective_decision,
                    priority = EXCLUDED.priority,
                    updated_at_utc = EXCLUDED.updated_at_utc,
                    assigned_reviewer = EXCLUDED.assigned_reviewer,
                    override_reason = EXCLUDED.override_reason,
                    policy_version = EXCLUDED.policy_version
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

    def _row_to_queue_item(self, row: Dict[str, Any]) -> ReviewerQueueItem:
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
        row = self._conn.execute(
            "SELECT * FROM reviewer_queue WHERE case_id = %s", (case_id,)
        ).fetchone()
        return self._row_to_queue_item(row) if row else None

    def list_queue_items(self, status: Optional[str] = None) -> List[ReviewerQueueItem]:
        if status:
            rows = self._conn.execute(
                "SELECT * FROM reviewer_queue WHERE status = %s ORDER BY created_at_utc ASC",
                (status,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM reviewer_queue ORDER BY created_at_utc ASC"
            ).fetchall()
        return [self._row_to_queue_item(r) for r in rows]

    def append_audit(self, record: AuditRecord) -> None:
        if not record.policy_version or not record.policy_version.strip():
            raise ValueError("AuditRecord requires non-empty policy_version")
        if not record.reviewer_identity or not record.reviewer_identity.strip():
            raise ValueError("AuditRecord requires non-empty reviewer_identity")
        with self._conn.transaction():
            self._conn.execute(
                """
                INSERT INTO audit_history (
                    audit_id, case_id, correlation_id, event_type,
                    policy_version, reviewer_identity, previous_decision,
                    new_decision, reason, details_json, created_at_utc
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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

    def list_audit_records(
        self,
        case_id: Optional[str] = None,
        correlation_id: Optional[str] = None,
    ) -> List[AuditRecord]:
        clauses: List[str] = []
        params: List[str] = []
        if case_id:
            clauses.append("case_id = %s")
            params.append(case_id)
        if correlation_id:
            clauses.append("correlation_id = %s")
            params.append(correlation_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._conn.execute(
            f"SELECT * FROM audit_history {where} ORDER BY created_at_utc ASC",
            tuple(params),
        ).fetchall()
        return [
            AuditRecord(
                audit_id=r["audit_id"],
                case_id=r["case_id"],
                correlation_id=r["correlation_id"],
                event_type=r["event_type"],
                policy_version=r["policy_version"],
                reviewer_identity=r["reviewer_identity"],
                previous_decision=r["previous_decision"],
                new_decision=r["new_decision"],
                reason=r["reason"],
                details=json.loads(r["details_json"]),
                created_at_utc=r["created_at_utc"],
            )
            for r in rows
        ]

    def set_kill_switch(self, record: KillSwitchRecord) -> None:
        with self._conn.transaction():
            self._conn.execute(
                """
                INSERT INTO kill_switch_state (
                    scope, active, reason, updated_by, policy_version, updated_at_utc
                ) VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT(scope) DO UPDATE SET
                    active = EXCLUDED.active,
                    reason = EXCLUDED.reason,
                    updated_by = EXCLUDED.updated_by,
                    policy_version = EXCLUDED.policy_version,
                    updated_at_utc = EXCLUDED.updated_at_utc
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
        rows = self._conn.execute(
            "SELECT scope, reason FROM kill_switch_state WHERE active = 1"
        ).fetchall()
        return {str(r["scope"]): str(r["reason"]) for r in rows}

    def list_kill_switches(self) -> List[KillSwitchRecord]:
        rows = self._conn.execute(
            "SELECT * FROM kill_switch_state ORDER BY scope ASC"
        ).fetchall()
        return [
            KillSwitchRecord(
                scope=r["scope"],
                active=bool(r["active"]),
                reason=r["reason"],
                updated_by=r["updated_by"],
                policy_version=r["policy_version"],
                updated_at_utc=r["updated_at_utc"],
            )
            for r in rows
        ]
