"""Analytics & audit persistence supporting DuckDB (optional) and SQLite (stdlib fallback)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .analytics import StressScenarioResult
from .engine import AlertRecord, OrderExecutionReport
from .ledger import FillRecord, MaturityPosition
from .types import format_utc_timestamp

try:
    import duckdb  # type: ignore
except ImportError:  # pragma: no cover - optional dependency
    duckdb = None


SCHEMA_STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS simulation_runs (
        run_id VARCHAR PRIMARY KEY,
        config_version VARCHAR NOT NULL,
        valuation_date VARCHAR NOT NULL,
        backend VARCHAR NOT NULL,
        summary_json VARCHAR NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS orders (
        order_id VARCHAR PRIMARY KEY,
        run_id VARCHAR NOT NULL,
        client_order_id VARCHAR NOT NULL,
        correlation_id VARCHAR NOT NULL,
        timestamp_utc VARCHAR NOT NULL,
        kind VARCHAR NOT NULL,
        symbol VARCHAR NOT NULL,
        status VARCHAR NOT NULL,
        requested_lots INTEGER NOT NULL,
        filled_lots_primary INTEGER NOT NULL,
        filled_lots_secondary INTEGER NOT NULL,
        reason VARCHAR NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS fills (
        fill_id VARCHAR PRIMARY KEY,
        run_id VARCHAR NOT NULL,
        order_id VARCHAR NOT NULL,
        correlation_id VARCHAR NOT NULL,
        timestamp_utc VARCHAR NOT NULL,
        symbol VARCHAR NOT NULL,
        prompt_date VARCHAR NOT NULL,
        side VARCHAR NOT NULL,
        lots INTEGER NOT NULL,
        tonnes VARCHAR NOT NULL,
        price VARCHAR NOT NULL,
        notional_usd VARCHAR NOT NULL,
        leg_role VARCHAR NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS positions (
        run_id VARCHAR NOT NULL,
        symbol VARCHAR NOT NULL,
        prompt_date VARCHAR NOT NULL,
        net_lots INTEGER NOT NULL,
        net_tonnes VARCHAR NOT NULL,
        avg_entry_price VARCHAR NOT NULL,
        realized_pnl_usd VARCHAR NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS alerts (
        alert_id VARCHAR PRIMARY KEY,
        run_id VARCHAR NOT NULL,
        timestamp_utc VARCHAR NOT NULL,
        correlation_id VARCHAR NOT NULL,
        severity VARCHAR NOT NULL,
        code VARCHAR NOT NULL,
        message VARCHAR NOT NULL,
        details_json VARCHAR NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS stress_scenarios (
        run_id VARCHAR NOT NULL,
        scenario_name VARCHAR NOT NULL,
        regime VARCHAR NOT NULL,
        cu_cash_price VARCHAR NOT NULL,
        cu_3m_price VARCHAR NOT NULL,
        cu_cash_to_3m_spread VARCHAR NOT NULL,
        unrealized_pnl_usd VARCHAR NOT NULL,
        pnl_change_vs_base_usd VARCHAR NOT NULL,
        horizon_carry_usd VARCHAR NOT NULL,
        stressed_initial_margin_usd VARCHAR NOT NULL,
        margin_utilization_ratio VARCHAR NOT NULL,
        margin_breach INTEGER NOT NULL
    )
    """,
]


class AnalyticsStore:
    """Stores simulation runs, fills, positions, alerts, and scenarios in DuckDB or SQLite."""

    def __init__(self, backend: str = "auto", path: str = ":memory:") -> None:
        chosen = backend.lower()
        if chosen == "auto":
            chosen = "duckdb" if duckdb is not None else "sqlite"
        if chosen == "duckdb" and duckdb is None:
            raise RuntimeError("DuckDB backend requested but duckdb package is not installed")
        if chosen not in ("duckdb", "sqlite"):
            raise ValueError(f"Unsupported storage backend: {backend!r}")

        self.backend = chosen
        self.path = path
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)

        if self.backend == "duckdb":
            self._conn = duckdb.connect(path)  # type: ignore[union-attr]
        else:
            self._conn = sqlite3.connect(path)

        self._init_schema()

    def _init_schema(self) -> None:
        for stmt in SCHEMA_STATEMENTS:
            self._conn.execute(stmt)
        if self.backend == "sqlite":
            self._conn.commit()

    def _execute(self, sql: str, params: Tuple[Any, ...] = ()) -> None:
        self._conn.execute(sql, params)

    def _fetchall(self, sql: str, params: Tuple[Any, ...] = ()) -> List[Tuple[Any, ...]]:
        cur = self._conn.execute(sql, params)
        return list(cur.fetchall())

    def persist_simulation(
        self,
        run_id: str,
        config_version: str,
        valuation_date: str,
        summary_dict: Dict[str, Any],
        reports: List[OrderExecutionReport],
        fills: List[FillRecord],
        positions: List[MaturityPosition],
        alerts: List[AlertRecord],
        scenarios: Optional[List[StressScenarioResult]] = None,
    ) -> None:
        self._execute(
            "INSERT INTO simulation_runs VALUES (?, ?, ?, ?, ?)",
            (run_id, config_version, valuation_date, self.backend, json.dumps(summary_dict)),
        )
        for rep in reports:
            self._execute(
                "INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    rep.order_id,
                    run_id,
                    rep.client_order_id,
                    rep.correlation_id,
                    format_utc_timestamp(rep.timestamp_utc),
                    rep.kind,
                    rep.symbol,
                    rep.status.value,
                    rep.requested_lots,
                    rep.filled_lots_primary,
                    rep.filled_lots_secondary,
                    rep.reason,
                ),
            )
        for fill in fills:
            self._execute(
                "INSERT INTO fills VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    fill.fill_id,
                    run_id,
                    fill.order_id,
                    fill.correlation_id,
                    format_utc_timestamp(fill.timestamp_utc),
                    fill.symbol,
                    fill.prompt_date.isoformat(),
                    fill.side.value,
                    fill.lots,
                    str(fill.tonnes),
                    str(fill.price),
                    str(fill.notional_usd),
                    fill.leg_role,
                ),
            )
        for pos in positions:
            self._execute(
                "INSERT INTO positions VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    pos.symbol,
                    pos.prompt_date.isoformat(),
                    pos.net_lots,
                    str(pos.net_tonnes),
                    str(pos.avg_entry_price.quantize(pos.net_tonnes.normalize().as_tuple().exponent and pos.avg_entry_price or pos.avg_entry_price)
                        if False else f"{pos.avg_entry_price:.2f}"),
                    str(pos.realized_pnl_usd),
                ),
            )
        for alt in alerts:
            self._execute(
                "INSERT INTO alerts VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    alt.alert_id,
                    run_id,
                    format_utc_timestamp(alt.timestamp_utc),
                    alt.correlation_id,
                    alt.severity.value,
                    alt.code,
                    alt.message,
                    json.dumps(alt.details),
                ),
            )
        for sc in scenarios or []:
            self._execute(
                "INSERT INTO stress_scenarios VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    sc.scenario_name,
                    sc.regime,
                    str(sc.cu_cash_price),
                    str(sc.cu_3m_price),
                    str(sc.cu_cash_to_3m_spread),
                    str(sc.unrealized_pnl_usd),
                    str(sc.pnl_change_vs_base_usd),
                    str(sc.horizon_carry_usd),
                    str(sc.stressed_initial_margin_usd),
                    str(sc.margin_utilization_ratio),
                    1 if sc.margin_breach else 0,
                ),
            )
        if self.backend == "sqlite":
            self._conn.commit()

    def table_counts(self, run_id: str) -> Dict[str, int]:
        tables = ["orders", "fills", "positions", "alerts", "stress_scenarios"]
        counts: Dict[str, int] = {}
        for tbl in tables:
            rows = self._fetchall(f"SELECT COUNT(*) FROM {tbl} WHERE run_id = ?", (run_id,))
            counts[tbl] = int(rows[0][0]) if rows else 0
        return counts

    def close(self) -> None:
        self._conn.close()
