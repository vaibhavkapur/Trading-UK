"""Optional DuckDB analytical exporter/store adapter.

Provides fast columnar queries over screening snapshots when `duckdb` is installed
(`pip install -e ".[analytics]"`). Falls back gracefully without breaking offline core.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from uk_equity_scanner.domain.models import ScreeningResult, format_utc_timestamp

try:
    import duckdb  # type: ignore
except ImportError:  # pragma: no cover - optional dependency
    duckdb = None


class DuckDBAnalyticsAdapter:
    """Optional DuckDB mirror for analytical SQL queries over screening snapshots."""

    def __init__(self, db_path: Path) -> None:
        if duckdb is None:
            raise RuntimeError(
                "duckdb is not installed. Install optional analytics extra: pip install -e '.[analytics]'"
            )
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _init_schema(self) -> None:
        conn = duckdb.connect(str(self.db_path))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS screened_rows (
                    snapshot_id VARCHAR,
                    as_of VARCHAR,
                    isin VARCHAR,
                    ticker VARCHAR,
                    mic VARCHAR,
                    sector VARCHAR,
                    segment VARCHAR,
                    exchange_currency VARCHAR,
                    price_gbp DOUBLE,
                    market_cap_gbp DOUBLE,
                    adv_value_gbp_20d DOUBLE,
                    momentum_20d DOUBLE,
                    volatility_20d DOUBLE,
                    pe_ratio DOUBLE,
                    dividend_yield_pct DOUBLE,
                    quote_age_seconds DOUBLE,
                    price_source VARCHAR,
                    fundamental_published_at VARCHAR,
                    data_licence VARCHAR
                )
                """
            )
        finally:
            conn.close()

    def write_snapshot_rows(self, result: ScreeningResult) -> int:
        conn = duckdb.connect(str(self.db_path))
        try:
            rows = []
            as_of_str = format_utc_timestamp(result.as_of)
            for item in result.results:
                fm = item.field_map()
                lin = item.lineage
                rows.append(
                    (
                        result.snapshot_id,
                        as_of_str,
                        item.instrument.isin,
                        item.instrument.ticker,
                        item.instrument.mic,
                        item.instrument.sector,
                        item.instrument.segment,
                        item.instrument.exchange_currency,
                        fm["price_gbp"],
                        fm["market_cap_gbp"],
                        fm["adv_value_gbp_20d"],
                        fm["momentum_20d"],
                        fm["volatility_20d"],
                        fm["pe_ratio"],
                        fm["dividend_yield_pct"],
                        lin.quote_age_seconds,
                        lin.price_source,
                        format_utc_timestamp(lin.fundamental_published_at)
                        if lin.fundamental_published_at
                        else None,
                        result.data_licence,
                    )
                )
            conn.executemany(
                "INSERT INTO screened_rows VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            return len(rows)
        finally:
            conn.close()

    def sector_summary(self, snapshot_id: str) -> List[Dict[str, Any]]:
        conn = duckdb.connect(str(self.db_path))
        try:
            cur = conn.execute(
                """
                SELECT sector,
                       COUNT(*) AS count,
                       ROUND(AVG(momentum_20d), 4) AS avg_momentum_20d,
                       ROUND(SUM(adv_value_gbp_20d), 2) AS total_adv_gbp
                FROM screened_rows
                WHERE snapshot_id = ?
                GROUP BY sector
                ORDER BY total_adv_gbp DESC
                """,
                [snapshot_id],
            )
            cols = [desc[0] for desc in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]
        finally:
            conn.close()
