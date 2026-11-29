"""SQLite case/alert/disposition repository and append-only JSONL audit sink."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any, Dict, List, Optional

from surveillance_engine.domain.models import (
    AlertSeverity,
    CaseStatus,
    INDICATOR_DISCLAIMER,
    IndicatorType,
    MarketContextLookup,
    MarketSnapshot,
    PRICE_QUANTUM,
    ReviewDisposition,
    ReviewerAction,
    SCORE_QUANTUM,
    SurveillanceAlert,
    SurveillanceCase,
    format_utc_timestamp,
    parse_utc_timestamp,
    to_decimal,
)


class JsonlAuditSink:
    """Append-only structured JSONL audit trail with correlation IDs."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._path.parent.mkdir(parents=True, exist_ok=True)

    def record(self, event_type: str, correlation_id: str, payload: Dict[str, Any]) -> None:
        entry = {
            "recorded_ts_utc": format_utc_timestamp(datetime.now(timezone.utc)),
            "event_type": event_type,
            "correlation_id": correlation_id,
            "payload": payload,
        }
        with self._path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")


class SqliteCaseRepository:
    """Zero-dependency SQLite persistence adapter (WAL mode) for runs, cases, and reviews."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS surveillance_runs (
                    run_id TEXT PRIMARY KEY,
                    config_version TEXT NOT NULL,
                    correlation_id TEXT NOT NULL,
                    dataset_name TEXT NOT NULL,
                    created_ts_utc TEXT NOT NULL,
                    summary_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS surveillance_cases (
                    case_id TEXT PRIMARY KEY,
                    alert_id TEXT NOT NULL UNIQUE,
                    indicator_type TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    score TEXT NOT NULL,
                    confidence TEXT NOT NULL,
                    entity_key TEXT NOT NULL,
                    instrument TEXT NOT NULL,
                    status TEXT NOT NULL,
                    disposition TEXT NOT NULL,
                    indicator_only INTEGER NOT NULL DEFAULT 1,
                    evidence_digest_sha256 TEXT NOT NULL,
                    created_ts_utc TEXT NOT NULL,
                    updated_ts_utc TEXT NOT NULL,
                    case_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS reviewer_actions (
                    action_id TEXT PRIMARY KEY,
                    case_id TEXT NOT NULL,
                    reviewer_id TEXT NOT NULL,
                    disposition TEXT NOT NULL,
                    rationale TEXT NOT NULL,
                    recorded_ts_utc TEXT NOT NULL,
                    correlation_id TEXT NOT NULL,
                    confirmed_misconduct INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY (case_id) REFERENCES surveillance_cases(case_id)
                );

                CREATE INDEX IF NOT EXISTS idx_cases_status_severity
                    ON surveillance_cases(status, severity);
                CREATE INDEX IF NOT EXISTS idx_actions_case
                    ON reviewer_actions(case_id);
                """
            )

    def save_run(self, run_record: Dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO surveillance_runs
                (run_id, config_version, correlation_id, dataset_name, created_ts_utc, summary_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    run_record["run_id"],
                    run_record["config_version"],
                    run_record["correlation_id"],
                    run_record["dataset_name"],
                    run_record["created_ts_utc"],
                    json.dumps(run_record, sort_keys=True),
                ),
            )

    def save_case(self, case: SurveillanceCase) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO surveillance_cases
                (case_id, alert_id, indicator_type, severity, score, confidence, entity_key,
                 instrument, status, disposition, indicator_only, evidence_digest_sha256,
                 created_ts_utc, updated_ts_utc, case_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    case.case_id,
                    case.alert.alert_id,
                    case.alert.indicator_type.value,
                    case.alert.severity.value,
                    str(case.alert.score),
                    str(case.alert.confidence),
                    case.alert.entity_key,
                    case.alert.instrument,
                    case.status.value,
                    case.disposition.value,
                    1 if case.indicator_only else 0,
                    case.evidence_digest_sha256,
                    format_utc_timestamp(case.created_ts_utc),
                    format_utc_timestamp(case.updated_ts_utc),
                    json.dumps(case.to_dict(), sort_keys=True),
                ),
            )
            for action in case.reviewer_actions:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO reviewer_actions
                    (action_id, case_id, reviewer_id, disposition, rationale,
                     recorded_ts_utc, correlation_id, confirmed_misconduct)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        action.action_id,
                        action.case_id,
                        action.reviewer_id,
                        action.disposition.value,
                        action.rationale,
                        format_utc_timestamp(action.recorded_ts_utc),
                        action.correlation_id,
                        1 if action.confirmed_misconduct else 0,
                    ),
                )

    def save_reviewer_action(self, case: SurveillanceCase, action: ReviewerAction) -> None:
        self.save_case(case)

    def get_case(self, case_id: str) -> Optional[SurveillanceCase]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT case_json FROM surveillance_cases WHERE case_id = ?",
                (case_id,),
            ).fetchone()
        if row is None:
            return None
        return deserialize_case(json.loads(row["case_json"]))

    def list_cases(self, status: Optional[CaseStatus] = None) -> List[SurveillanceCase]:
        with self._connect() as conn:
            if status is None:
                rows = conn.execute(
                    "SELECT case_json FROM surveillance_cases ORDER BY created_ts_utc ASC, case_id ASC"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT case_json FROM surveillance_cases WHERE status = ? ORDER BY created_ts_utc ASC, case_id ASC",
                    (status.value,),
                ).fetchall()
        return [deserialize_case(json.loads(r["case_json"])) for r in rows]


def deserialize_case(payload: Dict[str, Any]) -> SurveillanceCase:
    """Reconstruct a typed SurveillanceCase from persisted canonical JSON."""
    a = payload["alert"]
    ctx_raw = a["market_context"]
    snap_raw = ctx_raw.get("snapshot")
    snapshot: Optional[MarketSnapshot] = None
    if snap_raw is not None:
        snapshot = MarketSnapshot(
            instrument=snap_raw["instrument"],
            timestamp_utc=parse_utc_timestamp(snap_raw["timestamp_utc"]),
            bid_price=to_decimal(snap_raw["bid_price"], PRICE_QUANTUM),
            ask_price=to_decimal(snap_raw["ask_price"], PRICE_QUANTUM),
            mid_price=to_decimal(snap_raw["mid_price"], PRICE_QUANTUM),
            spread_bps=to_decimal(snap_raw["spread_bps"]),
            volatility_bps=to_decimal(snap_raw["volatility_bps"]),
            market_state=snap_raw["market_state"],
            news_flag=bool(snap_raw["news_flag"]),
            currency=snap_raw["currency"],
        )
    market_ctx = MarketContextLookup(
        snapshot=snapshot,
        age_seconds=ctx_raw.get("age_seconds"),
        is_stale=bool(ctx_raw.get("is_stale", False)),
        is_missing=bool(ctx_raw.get("is_missing", False)),
    )
    alert = SurveillanceAlert(
        alert_id=a["alert_id"],
        dedupe_key=a["dedupe_key"],
        config_version=a["config_version"],
        indicator_type=IndicatorType(a["indicator_type"]),
        severity=AlertSeverity(a["severity"]),
        score=to_decimal(a["score"], SCORE_QUANTUM),
        confidence=to_decimal(a["confidence"], SCORE_QUANTUM),
        entity_key=a["entity_key"],
        instrument=a["instrument"],
        window_start_utc=parse_utc_timestamp(a["window_start_utc"]),
        window_end_utc=parse_utc_timestamp(a["window_end_utc"]),
        created_ts_utc=parse_utc_timestamp(a["created_ts_utc"]),
        summary=a["summary"],
        metrics=a["metrics"],
        supporting_event_ids=tuple(a["supporting_event_ids"]),
        supporting_order_ids=tuple(a["supporting_order_ids"]),
        correlation_ids=tuple(a["correlation_ids"]),
        market_context=market_ctx,
        data_quality_notes=tuple(a.get("data_quality_notes", [])),
        benign_context_notes=tuple(a.get("benign_context_notes", [])),
        scenario_ids=tuple(a.get("scenario_ids", [])),
        indicator_only=bool(a.get("indicator_only", True)),
        classification_disclaimer=str(a.get("classification_disclaimer", INDICATOR_DISCLAIMER)),
    )
    actions = [
        ReviewerAction(
            action_id=act["action_id"],
            case_id=act["case_id"],
            reviewer_id=act["reviewer_id"],
            disposition=ReviewDisposition(act["disposition"]),
            rationale=act["rationale"],
            recorded_ts_utc=parse_utc_timestamp(act["recorded_ts_utc"]),
            correlation_id=act["correlation_id"],
            confirmed_misconduct=bool(act.get("confirmed_misconduct", False)),
        )
        for act in payload.get("reviewer_actions", [])
    ]
    return SurveillanceCase(
        case_id=payload["case_id"],
        alert=alert,
        status=CaseStatus(payload["status"]),
        disposition=ReviewDisposition(payload["disposition"]),
        evidence_timeline=list(payload["evidence_timeline"]),
        market_context_timeline=list(payload["market_context_timeline"]),
        evidence_digest_sha256=payload["evidence_digest_sha256"],
        created_ts_utc=parse_utc_timestamp(payload["created_ts_utc"]),
        updated_ts_utc=parse_utc_timestamp(payload["updated_ts_utc"]),
        reviewer_actions=actions,
        indicator_only=bool(payload.get("indicator_only", True)),
        classification_disclaimer=str(payload.get("classification_disclaimer", INDICATOR_DISCLAIMER)),
    )
