"""Point-in-time market data store backed by DuckDB (if installed) or SQLite.

Separates persistence and SQL querying from statistical and execution domain logic.
"""

from __future__ import annotations

import csv
from datetime import date
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..models import (
    BorrowQuote,
    CorporateAction,
    CorporateActionType,
    DatasetProvenance,
    Instrument,
    LocateStatus,
    MarketBar,
    MembershipInterval,
)


def _try_import_duckdb() -> Any:
    try:
        import duckdb  # type: ignore
        return duckdb
    except ImportError:
        return None


class MarketDataStore:
    """Point-in-time market data catalog supporting DuckDB or SQLite backend."""

    def __init__(
        self,
        provenance: DatasetProvenance,
        instruments: Sequence[Instrument],
        memberships: Sequence[MembershipInterval],
        corporate_actions: Sequence[CorporateAction],
        bars: Sequence[MarketBar],
        borrow_quotes: Sequence[BorrowQuote],
        scenario_markers: Optional[Dict[str, str]] = None,
        prefer_duckdb: bool = True,
    ) -> None:
        self.provenance = provenance
        self.scenario_markers = dict(scenario_markers or {})
        self._instruments: Dict[str, Instrument] = {i.symbol: i for i in instruments}
        self._memberships: List[MembershipInterval] = list(memberships)
        self._corporate_actions: List[CorporateAction] = list(corporate_actions)

        self._bars_by_key: Dict[Tuple[date, str], MarketBar] = {}
        self._bars_by_symbol: Dict[str, List[MarketBar]] = {}
        self._dates_set = set()
        for bar in bars:
            self._bars_by_key[(bar.trade_date, bar.symbol)] = bar
            self._bars_by_symbol.setdefault(bar.symbol, []).append(bar)
            self._dates_set.add(bar.trade_date)
        for sym_bars in self._bars_by_symbol.values():
            sym_bars.sort(key=lambda b: b.trade_date)
        self._trading_dates: List[date] = sorted(self._dates_set)

        self._borrow_by_key: Dict[Tuple[date, str], BorrowQuote] = {
            (q.trade_date, q.symbol): q for q in borrow_quotes
        }

        # Populate SQL analytical table (DuckDB if available, else SQLite in-memory)
        duckdb_mod = _try_import_duckdb() if prefer_duckdb else None
        if duckdb_mod is not None:
            self.sql_backend = "duckdb"
            self._conn = duckdb_mod.connect(database=":memory:")
        else:
            self.sql_backend = "sqlite3"
            self._conn = sqlite3.connect(":memory:")

        self._init_sql_tables(bars, memberships, borrow_quotes)

    def _init_sql_tables(
        self,
        bars: Sequence[MarketBar],
        memberships: Sequence[MembershipInterval],
        borrow_quotes: Sequence[BorrowQuote],
    ) -> None:
        cur = self._conn.cursor()
        cur.execute(
            """
            CREATE TABLE market_bars (
                trade_date TEXT,
                symbol TEXT,
                raw_close DOUBLE,
                adj_close DOUBLE,
                adv_20d_gbp DOUBLE,
                bid_ask_spread_bps DOUBLE,
                is_stale INTEGER
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE memberships (
                symbol TEXT,
                index_name TEXT,
                effective_date TEXT,
                exit_date TEXT
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE borrow_quotes (
                trade_date TEXT,
                symbol TEXT,
                locate_status TEXT,
                available_shares INTEGER,
                borrow_fee_bps DOUBLE
            )
            """
        )
        cur.executemany(
            "INSERT INTO market_bars VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    b.trade_date.isoformat(),
                    b.symbol,
                    float(b.raw_close_gbp),
                    float(b.adj_close_gbp),
                    float(b.adv_20d_gbp),
                    float(b.bid_ask_spread_bps),
                    1 if b.is_stale else 0,
                )
                for b in bars
            ],
        )
        cur.executemany(
            "INSERT INTO memberships VALUES (?, ?, ?, ?)",
            [
                (
                    m.symbol,
                    m.index_name,
                    m.effective_date.isoformat(),
                    m.exit_date.isoformat() if m.exit_date else None,
                )
                for m in memberships
            ],
        )
        cur.executemany(
            "INSERT INTO borrow_quotes VALUES (?, ?, ?, ?, ?)",
            [
                (
                    q.trade_date.isoformat(),
                    q.symbol,
                    q.locate_status.value,
                    q.available_shares,
                    float(q.borrow_fee_bps),
                )
                for q in borrow_quotes
            ],
        )
        if self.sql_backend == "sqlite3":
            self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    @classmethod
    def from_fixture_dir(cls, fixture_dir: Path, prefer_duckdb: bool = True) -> "MarketDataStore":
        """Load a persisted fixture directory into a MarketDataStore."""
        prov_data = json.loads((fixture_dir / "provenance.json").read_text(encoding="utf-8"))
        p = prov_data["provenance"]
        provenance = DatasetProvenance(
            dataset_id=p["dataset_id"],
            source=p["source"],
            as_of_timestamp=p["as_of_timestamp"],
            revision=p["revision"],
            licence=p["licence"],
            currency=p["currency"],
            quote_unit_raw=p["quote_unit_raw"],
            timezone=p["timezone"],
            bar_timestamp_semantics=p["bar_timestamp_semantics"],
            price_adjustment_convention=p["price_adjustment_convention"],
            is_synthetic=bool(p["is_synthetic"]),
            seed=p.get("seed"),
            notes=p.get("notes", ""),
        )

        instruments: List[Instrument] = []
        with (fixture_dir / "instruments.csv").open("r", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                instruments.append(
                    Instrument(
                        symbol=row["symbol"],
                        isin=row["isin"],
                        name=row["name"],
                        sector=row["sector"],
                        currency=row["currency"],
                        quote_unit=row["quote_unit"],
                        exchange=row["exchange"],
                        stamp_duty_exempt=row["stamp_duty_exempt"].lower() == "true",
                    )
                )

        memberships: List[MembershipInterval] = []
        with (fixture_dir / "memberships.csv").open("r", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                memberships.append(
                    MembershipInterval(
                        symbol=row["symbol"],
                        index_name=row["index_name"],
                        effective_date=date.fromisoformat(row["effective_date"]),
                        exit_date=date.fromisoformat(row["exit_date"]) if row["exit_date"] else None,
                    )
                )

        corporate_actions: List[CorporateAction] = []
        with (fixture_dir / "corporate_actions.csv").open("r", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                corporate_actions.append(
                    CorporateAction(
                        symbol=row["symbol"],
                        ex_date=date.fromisoformat(row["ex_date"]),
                        action_type=CorporateActionType(row["action_type"]),
                        ratio=Decimal(row["ratio"]),
                        cash_dividend_gbp=Decimal(row["cash_dividend_gbp"]),
                        notes=row.get("notes", ""),
                    )
                )

        bars: List[MarketBar] = []
        with (fixture_dir / "market_bars.csv").open("r", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                bars.append(
                    MarketBar(
                        trade_date=date.fromisoformat(row["trade_date"]),
                        as_of_ts=row["as_of_ts"],
                        symbol=row["symbol"],
                        raw_open_gbp=Decimal(row["raw_open_gbp"]),
                        raw_close_gbp=Decimal(row["raw_close_gbp"]),
                        adj_open_gbp=Decimal(row["adj_open_gbp"]),
                        adj_close_gbp=Decimal(row["adj_close_gbp"]),
                        volume_shares=int(row["volume_shares"]),
                        adv_20d_gbp=Decimal(row["adv_20d_gbp"]),
                        bid_ask_spread_bps=Decimal(row["bid_ask_spread_bps"]),
                        is_stale=row["is_stale"].lower() == "true",
                        stale_days=int(row["stale_days"]),
                    )
                )

        borrow_quotes: List[BorrowQuote] = []
        with (fixture_dir / "borrow_quotes.csv").open("r", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                borrow_quotes.append(
                    BorrowQuote(
                        trade_date=date.fromisoformat(row["trade_date"]),
                        symbol=row["symbol"],
                        locate_status=LocateStatus(row["locate_status"]),
                        available_shares=int(row["available_shares"]),
                        borrow_fee_bps=Decimal(row["borrow_fee_bps"]),
                    )
                )

        return cls(
            provenance=provenance,
            instruments=instruments,
            memberships=memberships,
            corporate_actions=corporate_actions,
            bars=bars,
            borrow_quotes=borrow_quotes,
            scenario_markers=prov_data.get("scenario_markers", {}),
            prefer_duckdb=prefer_duckdb,
        )

    @property
    def trading_dates(self) -> List[date]:
        return list(self._trading_dates)

    @property
    def symbols(self) -> List[str]:
        return sorted(self._instruments.keys())

    def get_instrument(self, symbol: str) -> Instrument:
        return self._instruments[symbol]

    def get_bar(self, trade_date: date, symbol: str) -> Optional[MarketBar]:
        return self._bars_by_key.get((trade_date, symbol))

    def get_borrow(self, trade_date: date, symbol: str) -> Optional[BorrowQuote]:
        return self._borrow_by_key.get((trade_date, symbol))

    def get_corporate_actions(self, symbol: Optional[str] = None) -> List[CorporateAction]:
        if symbol is None:
            return list(self._corporate_actions)
        return [ca for ca in self._corporate_actions if ca.symbol == symbol]

    def is_index_member(self, symbol: str, as_of: date) -> bool:
        """Point-in-time index constituency check (strictly no survivorship bias)."""
        for m in self._memberships:
            if m.symbol != symbol:
                continue
            if m.effective_date <= as_of and (m.exit_date is None or as_of <= m.exit_date):
                return True
        return False

    def point_in_time_members_sql(self, as_of: date) -> List[str]:
        """Query index constituents as of `as_of` using the SQL store (DuckDB/SQLite)."""
        as_of_iso = as_of.isoformat()
        cur = self._conn.cursor()
        cur.execute(
            """
            SELECT DISTINCT symbol
            FROM memberships
            WHERE effective_date <= ?
              AND (exit_date IS NULL OR exit_date >= ?)
            ORDER BY symbol
            """,
            (as_of_iso, as_of_iso),
        )
        return [row[0] for row in cur.fetchall()]

    def get_aligned_adjusted_closes(
        self,
        leg_a: str,
        leg_b: str,
        start_date: date,
        end_date: date,
    ) -> Tuple[List[date], List[float], List[float]]:
        """Return strictly bounded [start_date, end_date] aligned adjusted closes."""
        dates_out: List[date] = []
        px_a: List[float] = []
        px_b: List[float] = []
        for d in self._trading_dates:
            if d < start_date:
                continue
            if d > end_date:
                break
            bar_a = self._bars_by_key.get((d, leg_a))
            bar_b = self._bars_by_key.get((d, leg_b))
            if bar_a is None or bar_b is None:
                continue
            if bar_a.is_stale or bar_b.is_stale:
                continue
            dates_out.append(d)
            px_a.append(float(bar_a.adj_close_gbp))
            px_b.append(float(bar_b.adj_close_gbp))
        return dates_out, px_a, px_b

    def slice_until(self, cutoff_date: date) -> "MarketDataStore":
        """Return a strictly truncated copy with NO data after cutoff_date.

        Used in lookahead-leakage verification tests.
        """
        bars = [b for b in self._bars_by_key.values() if b.trade_date <= cutoff_date]
        borrows = [q for q in self._borrow_by_key.values() if q.trade_date <= cutoff_date]
        actions = [ca for ca in self._corporate_actions if ca.ex_date <= cutoff_date]
        return MarketDataStore(
            provenance=self.provenance,
            instruments=list(self._instruments.values()),
            memberships=self._memberships,
            corporate_actions=actions,
            bars=bars,
            borrow_quotes=borrows,
            scenario_markers=self.scenario_markers,
            prefer_duckdb=(self.sql_backend == "duckdb"),
        )
