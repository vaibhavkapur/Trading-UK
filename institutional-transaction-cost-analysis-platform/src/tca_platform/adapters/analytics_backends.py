"""Optional DuckDB & Polars analytical adapters with clean stdlib fallbacks."""

from __future__ import annotations

from typing import Any, Dict, List

from ..domain.models import TCARunReport

try:
    import duckdb  # type: ignore
except ImportError:
    duckdb = None

try:
    import polars as pl  # type: ignore
except ImportError:
    pl = None


def backend_capabilities() -> Dict[str, bool]:
    """Report which optional high-throughput analytical backends are installed."""
    return {
        "sqlite": True,
        "duckdb": duckdb is not None,
        "polars": pl is not None,
    }


def parent_results_to_records(report: TCARunReport) -> List[Dict[str, Any]]:
    """Flatten parent TCA results into columnar-friendly dictionaries."""
    rows: List[Dict[str, Any]] = []
    for p in report.parent_results:
        is_m = p.implementation_shortfall
        rows.append(
            {
                "parent_order_id": p.parent_order_id,
                "instrument": p.instrument,
                "side": p.side.value,
                "strategy": p.strategy,
                "schedule_id": p.schedule_id,
                "broker": p.broker,
                "currency": p.currency,
                "order_size_bucket": p.order_size_bucket.value,
                "market_regime": p.benchmarks.market_regime.value,
                "fill_rate_pct": float(p.fill_rate_pct),
                "benchmark_notional_reporting": float(is_m.benchmark_notional_reporting)
                if is_m.benchmark_notional_reporting is not None
                else None,
                "delay_cost_bps": float(is_m.delay_cost_bps) if is_m.delay_cost_bps is not None else None,
                "execution_cost_bps": float(is_m.execution_cost_bps) if is_m.execution_cost_bps is not None else None,
                "explicit_fees_bps": float(is_m.explicit_fees_bps) if is_m.explicit_fees_bps is not None else None,
                "opportunity_cost_bps": float(is_m.opportunity_cost_bps)
                if is_m.opportunity_cost_bps is not None
                else None,
                "total_is_bps": float(is_m.total_is_bps) if is_m.total_is_bps is not None else None,
                "arrival_slippage_bps": float(p.arrival_slippage_bps) if p.arrival_slippage_bps is not None else None,
                "vwap_slippage_bps": float(p.vwap_slippage_bps) if p.vwap_slippage_bps is not None else None,
                "twap_slippage_bps": float(p.twap_slippage_bps) if p.twap_slippage_bps is not None else None,
                "close_slippage_bps": float(p.close_slippage_bps) if p.close_slippage_bps is not None else None,
                "status": p.status.value,
            }
        )
    return rows


def to_polars_dataframe(report: TCARunReport) -> Any:
    """Return a Polars DataFrame of parent TCA results (requires optional 'polars' extra)."""
    if pl is None:
        raise RuntimeError("Optional dependency 'polars' is not installed. Install with: pip install -e '.[analytics]'")
    return pl.DataFrame(parent_results_to_records(report))


def run_duckdb_schedule_summary(report: TCARunReport) -> List[Dict[str, Any]]:
    """Run an in-memory DuckDB SQL query over parent TCA results (requires optional 'duckdb' extra)."""
    if duckdb is None:
        raise RuntimeError("Optional dependency 'duckdb' is not installed. Install with: pip install -e '.[analytics]'")
    conn = duckdb.connect(":memory:")
    conn.execute(
        """
        CREATE TABLE parent_tca (
            parent_order_id VARCHAR,
            schedule_id VARCHAR,
            strategy VARCHAR,
            benchmark_notional_reporting DOUBLE,
            total_is_bps DOUBLE,
            status VARCHAR
        )
        """
    )
    records = parent_results_to_records(report)
    conn.executemany(
        "INSERT INTO parent_tca VALUES (?, ?, ?, ?, ?, ?)",
        [
            (
                r["parent_order_id"],
                r["schedule_id"],
                r["strategy"],
                r["benchmark_notional_reporting"],
                r["total_is_bps"],
                r["status"],
            )
            for r in records
        ],
    )
    rows = conn.execute(
        """
        SELECT
            schedule_id,
            COUNT(*) AS order_count,
            SUM(CASE WHEN total_is_bps IS NOT NULL THEN benchmark_notional_reporting ELSE 0 END) AS notional,
            SUM(total_is_bps * benchmark_notional_reporting)
                / NULLIF(SUM(CASE WHEN total_is_bps IS NOT NULL THEN benchmark_notional_reporting ELSE 0 END), 0)
                AS weighted_total_is_bps
        FROM parent_tca
        WHERE status != 'QUARANTINED'
        GROUP BY schedule_id
        ORDER BY schedule_id
        """
    ).fetchall()
    conn.close()
    return [
        {
            "schedule_id": r[0],
            "order_count": r[1],
            "notional": r[2],
            "weighted_total_is_bps": r[3],
        }
        for r in rows
    ]
