"""SQLite analytical & audit store persisting runs, parent/child TCA metrics, and correlation trails."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any, Dict, List, Optional

from ..domain.models import TCARunReport


class SQLiteTCAStore:
    """Zero-dependency SQLite repository for auditable TCA runs and SQL querying."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @property
    def db_path(self) -> Path:
        return self._db_path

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
                CREATE TABLE IF NOT EXISTS tca_runs (
                    run_id TEXT PRIMARY KEY,
                    correlation_id TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL,
                    config_version TEXT NOT NULL,
                    config_fingerprint TEXT NOT NULL,
                    input_fingerprint TEXT NOT NULL,
                    reporting_currency TEXT NOT NULL,
                    summary_json TEXT NOT NULL,
                    report_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS parent_tca_results (
                    run_id TEXT NOT NULL,
                    parent_order_id TEXT NOT NULL,
                    instrument TEXT NOT NULL,
                    side TEXT NOT NULL,
                    strategy TEXT NOT NULL,
                    schedule_id TEXT NOT NULL,
                    broker TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    order_size_bucket TEXT NOT NULL,
                    market_regime TEXT NOT NULL,
                    target_qty TEXT NOT NULL,
                    filled_qty TEXT NOT NULL,
                    unfilled_qty TEXT NOT NULL,
                    fill_rate_pct TEXT NOT NULL,
                    benchmark_notional_reporting REAL,
                    executed_notional_reporting REAL,
                    delay_cost_bps REAL,
                    execution_cost_bps REAL,
                    explicit_fees_bps REAL,
                    opportunity_cost_bps REAL,
                    total_is_bps REAL,
                    arrival_slippage_bps REAL,
                    vwap_slippage_bps REAL,
                    twap_slippage_bps REAL,
                    close_slippage_bps REAL,
                    status TEXT NOT NULL,
                    reason_codes_json TEXT NOT NULL,
                    PRIMARY KEY (run_id, parent_order_id),
                    FOREIGN KEY (run_id) REFERENCES tca_runs(run_id)
                );

                CREATE TABLE IF NOT EXISTS child_fill_metrics (
                    run_id TEXT NOT NULL,
                    fill_id TEXT NOT NULL,
                    parent_order_id TEXT NOT NULL,
                    instrument TEXT NOT NULL,
                    side TEXT NOT NULL,
                    venue TEXT NOT NULL,
                    broker TEXT NOT NULL,
                    liquidity_flag TEXT NOT NULL,
                    exec_ts TEXT NOT NULL,
                    fill_qty TEXT NOT NULL,
                    fill_price TEXT NOT NULL,
                    reporting_notional REAL,
                    effective_half_spread_bps REAL,
                    arrival_slippage_bps REAL,
                    explicit_fee_bps REAL,
                    markout_60s_bps REAL,
                    markout_300s_bps REAL,
                    status TEXT NOT NULL,
                    PRIMARY KEY (run_id, fill_id),
                    FOREIGN KEY (run_id) REFERENCES tca_runs(run_id)
                );

                CREATE TABLE IF NOT EXISTS audit_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    correlation_id TEXT NOT NULL,
                    ts_utc TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    details_json TEXT NOT NULL
                );
                """
            )

    def save_run(self, report: TCARunReport) -> None:
        def _flt(val: Any) -> Optional[float]:
            return float(val) if val is not None else None

        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO tca_runs (
                    run_id, correlation_id, created_at_utc, config_version,
                    config_fingerprint, input_fingerprint, reporting_currency,
                    summary_json, report_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    report.run_id,
                    report.correlation_id,
                    report.created_at_utc.isoformat(),
                    report.config_version,
                    report.config_fingerprint,
                    report.input_fingerprint,
                    report.reporting_currency,
                    json.dumps(report.summary_counts, sort_keys=True),
                    json.dumps(report.to_dict(), sort_keys=True),
                ),
            )
            for p in report.parent_results:
                is_obj = p.implementation_shortfall
                conn.execute(
                    """
                    INSERT OR REPLACE INTO parent_tca_results (
                        run_id, parent_order_id, instrument, side, strategy, schedule_id,
                        broker, currency, order_size_bucket, market_regime,
                        target_qty, filled_qty, unfilled_qty, fill_rate_pct,
                        benchmark_notional_reporting, executed_notional_reporting,
                        delay_cost_bps, execution_cost_bps, explicit_fees_bps,
                        opportunity_cost_bps, total_is_bps,
                        arrival_slippage_bps, vwap_slippage_bps, twap_slippage_bps,
                        close_slippage_bps, status, reason_codes_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        report.run_id,
                        p.parent_order_id,
                        p.instrument,
                        p.side.value,
                        p.strategy,
                        p.schedule_id,
                        p.broker,
                        p.currency,
                        p.order_size_bucket.value,
                        p.benchmarks.market_regime.value,
                        str(p.target_qty),
                        str(p.filled_qty),
                        str(p.unfilled_qty),
                        str(p.fill_rate_pct),
                        _flt(is_obj.benchmark_notional_reporting),
                        _flt(p.executed_notional_reporting),
                        _flt(is_obj.delay_cost_bps),
                        _flt(is_obj.execution_cost_bps),
                        _flt(is_obj.explicit_fees_bps),
                        _flt(is_obj.opportunity_cost_bps),
                        _flt(is_obj.total_is_bps),
                        _flt(p.arrival_slippage_bps),
                        _flt(p.vwap_slippage_bps),
                        _flt(p.twap_slippage_bps),
                        _flt(p.close_slippage_bps),
                        p.status.value,
                        json.dumps(list(p.reason_codes)),
                    ),
                )
                for c in p.child_metrics:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO child_fill_metrics (
                            run_id, fill_id, parent_order_id, instrument, side, venue, broker,
                            liquidity_flag, exec_ts, fill_qty, fill_price, reporting_notional,
                            effective_half_spread_bps, arrival_slippage_bps, explicit_fee_bps,
                            markout_60s_bps, markout_300s_bps, status
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            report.run_id,
                            c.fill_id,
                            c.parent_order_id,
                            c.instrument,
                            c.side.value,
                            c.venue,
                            c.broker,
                            c.liquidity_flag.value,
                            c.exec_ts.isoformat(),
                            str(c.fill_qty),
                            str(c.fill_price),
                            _flt(c.reporting_notional),
                            _flt(c.effective_half_spread_bps),
                            _flt(c.arrival_slippage_bps),
                            _flt(c.explicit_fee_bps),
                            _flt(c.markout_bps.get("60s")),
                            _flt(c.markout_bps.get("300s")),
                            c.status.value,
                        ),
                    )

    def record_audit_event(
        self,
        *,
        run_id: str,
        correlation_id: str,
        event_type: str,
        severity: str,
        details: Dict[str, Any],
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_events (run_id, correlation_id, ts_utc, event_type, severity, details_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    correlation_id,
                    datetime.now(timezone.utc).isoformat(),
                    event_type,
                    severity,
                    json.dumps(details, sort_keys=True),
                ),
            )

    def list_runs(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT run_id, correlation_id, created_at_utc, config_version,
                       config_fingerprint, input_fingerprint, reporting_currency, summary_json
                FROM tca_runs
                ORDER BY created_at_utc DESC
                """
            ).fetchall()
        return [
            {
                **dict(r),
                "summary_counts": json.loads(r["summary_json"]),
            }
            for r in rows
        ]

    def get_run_summary(self, run_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT report_json FROM tca_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        if row is None:
            return None
        return json.loads(row["report_json"])

    def query_parent_results(self, run_id: str, *, schedule_id: Optional[str] = None) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM parent_tca_results WHERE run_id = ?"
        params: List[Any] = [run_id]
        if schedule_id:
            sql += " AND schedule_id = ?"
            params.append(schedule_id)
        sql += " ORDER BY parent_order_id"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def list_audit_events(self, run_id: str) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT run_id, correlation_id, ts_utc, event_type, severity, details_json FROM audit_events WHERE run_id = ? ORDER BY id",
                (run_id,),
            ).fetchall()
        return [{**dict(r), "details": json.loads(r["details_json"])} for r in rows]
