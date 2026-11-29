"""Point-in-time universe and corporate-action-aware price store.

Backed by SQLite (zero external dependencies) with strict ``as_of_date`` SQL
predicates so no future prices, future index changes, or future corporate
actions can leak into historical feature or signal calculations.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import hashlib
from pathlib import Path
import sqlite3
from typing import Dict, List, Optional, Sequence, Tuple

from ftse_quant.data.synthetic import SyntheticDataset, load_dataset_from_fixtures
from ftse_quant.models import (
    CorporateAction,
    CorporateActionType,
    DataProvenance,
    IndexMembership,
    PriceBar,
    Security,
)


class PointInTimeStore:
    """Relational point-in-time market data and index membership repository."""

    def __init__(self, db_path: str = ":memory:") -> None:
        self._db_path = db_path
        self._conn = sqlite3.connect(db_path)
        self._conn.row_factory = sqlite3.Row
        self._provenance: Optional[DataProvenance] = None
        self._create_schema()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "PointInTimeStore":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _create_schema(self) -> None:
        cur = self._conn.cursor()
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS securities (
                ticker TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                sector TEXT NOT NULL,
                isin TEXT NOT NULL,
                currency TEXT NOT NULL,
                sdrt_eligible INTEGER NOT NULL,
                listed_from TEXT,
                delisted_on TEXT
            );

            CREATE TABLE IF NOT EXISTS index_memberships (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                index_name TEXT NOT NULL,
                ticker TEXT NOT NULL,
                effective_from TEXT NOT NULL,
                effective_to TEXT,
                reason TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_membership_pit
                ON index_memberships (index_name, effective_from, effective_to);

            CREATE TABLE IF NOT EXISTS corporate_actions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticker TEXT NOT NULL,
                ex_date TEXT NOT NULL,
                action_type TEXT NOT NULL,
                ratio TEXT NOT NULL,
                cash_amount_gbp TEXT NOT NULL,
                pay_date TEXT,
                notes TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_ca_ticker_date
                ON corporate_actions (ticker, ex_date);
            CREATE INDEX IF NOT EXISTS idx_ca_date
                ON corporate_actions (ex_date);

            CREATE TABLE IF NOT EXISTS price_bars (
                ticker TEXT NOT NULL,
                trading_date TEXT NOT NULL,
                open TEXT NOT NULL,
                high TEXT NOT NULL,
                low TEXT NOT NULL,
                close TEXT NOT NULL,
                volume INTEGER NOT NULL,
                currency TEXT NOT NULL,
                PRIMARY KEY (ticker, trading_date)
            );
            CREATE INDEX IF NOT EXISTS idx_bars_date
                ON price_bars (trading_date);
            """
        )
        self._conn.commit()

    @property
    def provenance(self) -> DataProvenance:
        if self._provenance is None:
            return DataProvenance(
                source="uninitialized",
                as_of_utc="",
                revision="0",
                licence="UNKNOWN",
            )
        return self._provenance

    @classmethod
    def from_dataset(cls, dataset: SyntheticDataset, db_path: str = ":memory:") -> "PointInTimeStore":
        store = cls(db_path=db_path)
        store.load_dataset(dataset)
        return store

    @classmethod
    def from_fixtures(cls, fixtures_dir: Path, db_path: str = ":memory:") -> "PointInTimeStore":
        dataset = load_dataset_from_fixtures(Path(fixtures_dir))
        return cls.from_dataset(dataset, db_path=db_path)

    def load_dataset(self, dataset: SyntheticDataset) -> None:
        self._provenance = dataset.provenance
        cur = self._conn.cursor()
        cur.executemany(
            """
            INSERT OR REPLACE INTO securities
            (ticker, name, sector, isin, currency, sdrt_eligible, listed_from, delisted_on)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    s.ticker,
                    s.name,
                    s.sector,
                    s.isin,
                    s.currency,
                    1 if s.sdrt_eligible else 0,
                    s.listed_from.isoformat() if s.listed_from else None,
                    s.delisted_on.isoformat() if s.delisted_on else None,
                )
                for s in dataset.securities
            ],
        )
        cur.executemany(
            """
            INSERT INTO index_memberships
            (index_name, ticker, effective_from, effective_to, reason)
            VALUES (?, ?, ?, ?, ?)
            """,
            [
                (
                    m.index_name,
                    m.ticker,
                    m.effective_from.isoformat(),
                    m.effective_to.isoformat() if m.effective_to else None,
                    m.reason,
                )
                for m in dataset.memberships
            ],
        )
        cur.executemany(
            """
            INSERT INTO corporate_actions
            (ticker, ex_date, action_type, ratio, cash_amount_gbp, pay_date, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    ca.ticker,
                    ca.ex_date.isoformat(),
                    ca.action_type.value,
                    str(ca.ratio),
                    str(ca.cash_amount_gbp),
                    ca.pay_date.isoformat() if ca.pay_date else None,
                    ca.notes,
                )
                for ca in dataset.corporate_actions
            ],
        )
        cur.executemany(
            """
            INSERT OR REPLACE INTO price_bars
            (ticker, trading_date, open, high, low, close, volume, currency)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    b.ticker,
                    b.trading_date.isoformat(),
                    str(b.open),
                    str(b.high),
                    str(b.low),
                    str(b.close),
                    b.volume,
                    b.currency,
                )
                for b in dataset.price_bars
            ],
        )
        self._conn.commit()

    def get_security(self, ticker: str) -> Security:
        row = self._conn.execute(
            "SELECT * FROM securities WHERE ticker = ?", (ticker,)
        ).fetchone()
        if row is None:
            raise KeyError(f"Unknown security ticker: {ticker}")
        return Security(
            ticker=row["ticker"],
            name=row["name"],
            sector=row["sector"],
            isin=row["isin"],
            currency=row["currency"],
            sdrt_eligible=bool(row["sdrt_eligible"]),
            listed_from=date.fromisoformat(row["listed_from"]) if row["listed_from"] else None,
            delisted_on=date.fromisoformat(row["delisted_on"]) if row["delisted_on"] else None,
        )

    def list_securities(self) -> List[Security]:
        rows = self._conn.execute("SELECT * FROM securities ORDER BY ticker").fetchall()
        return [
            Security(
                ticker=r["ticker"],
                name=r["name"],
                sector=r["sector"],
                isin=r["isin"],
                currency=r["currency"],
                sdrt_eligible=bool(r["sdrt_eligible"]),
                listed_from=date.fromisoformat(r["listed_from"]) if r["listed_from"] else None,
                delisted_on=date.fromisoformat(r["delisted_on"]) if r["delisted_on"] else None,
            )
            for r in rows
        ]

    def get_universe(self, index_name: str, as_of_date: date) -> List[str]:
        """Return sorted tickers active in ``index_name`` strictly on ``as_of_date``."""
        d_str = as_of_date.isoformat()
        rows = self._conn.execute(
            """
            SELECT DISTINCT ticker
            FROM index_memberships
            WHERE index_name = ?
              AND effective_from <= ?
              AND (effective_to IS NULL OR effective_to > ?)
            ORDER BY ticker
            """,
            (index_name, d_str, d_str),
        ).fetchall()
        return [r["ticker"] for r in rows]

    def get_trading_dates(
        self, start_date: Optional[date] = None, end_date: Optional[date] = None
    ) -> List[date]:
        clauses: List[str] = []
        params: List[str] = []
        if start_date is not None:
            clauses.append("trading_date >= ?")
            params.append(start_date.isoformat())
        if end_date is not None:
            clauses.append("trading_date <= ?")
            params.append(end_date.isoformat())
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self._conn.execute(
            f"SELECT DISTINCT trading_date FROM price_bars {where_sql} ORDER BY trading_date",
            params,
        ).fetchall()
        return [date.fromisoformat(r["trading_date"]) for r in rows]

    def get_raw_bar(self, ticker: str, trading_date: date) -> Optional[PriceBar]:
        row = self._conn.execute(
            "SELECT * FROM price_bars WHERE ticker = ? AND trading_date = ?",
            (ticker, trading_date.isoformat()),
        ).fetchone()
        if row is None:
            return None
        return self._row_to_bar(row)

    def get_bars_on_date(self, trading_date: date) -> Dict[str, PriceBar]:
        rows = self._conn.execute(
            "SELECT * FROM price_bars WHERE trading_date = ?",
            (trading_date.isoformat(),),
        ).fetchall()
        return {r["ticker"]: self._row_to_bar(r) for r in rows}

    def get_latest_bar_on_or_before(self, ticker: str, as_of_date: date) -> Optional[PriceBar]:
        row = self._conn.execute(
            """
            SELECT * FROM price_bars
            WHERE ticker = ? AND trading_date <= ?
            ORDER BY trading_date DESC
            LIMIT 1
            """,
            (ticker, as_of_date.isoformat()),
        ).fetchone()
        if row is None:
            return None
        return self._row_to_bar(row)

    def get_corporate_actions_on_date(self, ex_date: date) -> List[CorporateAction]:
        rows = self._conn.execute(
            """
            SELECT * FROM corporate_actions
            WHERE ex_date = ?
            ORDER BY ticker, action_type
            """,
            (ex_date.isoformat(),),
        ).fetchall()
        return [self._row_to_ca(r) for r in rows]

    def get_corporate_actions_for_ticker(
        self, ticker: str, as_of_date: date
    ) -> List[CorporateAction]:
        rows = self._conn.execute(
            """
            SELECT * FROM corporate_actions
            WHERE ticker = ? AND ex_date <= ?
            ORDER BY ex_date ASC, action_type ASC
            """,
            (ticker, as_of_date.isoformat()),
        ).fetchall()
        return [self._row_to_ca(r) for r in rows]

    def get_adjusted_close_series(
        self,
        ticker: str,
        as_of_date: date,
        lookback_bars: Optional[int] = None,
        include_dividends: bool = True,
    ) -> List[Tuple[date, float]]:
        """Return strictly point-in-time backward-adjusted close prices up to ``as_of_date``.

        Only bars with ``trading_date <= as_of_date`` and corporate actions with
        ``ex_date <= as_of_date`` are queried, guaranteeing zero lookahead bias.

        Split adjustments divide pre-split raw prices by the cumulative split ratio
        so returns across split ex-dates are continuous. When ``include_dividends``
        is True, cash dividends apply a causal reinvestment adjustment factor
        ``(prev_close_ex_basis - dividend) / prev_close_ex_basis`` to prior closes.
        """
        d_str = as_of_date.isoformat()
        if lookback_bars is not None:
            rows = self._conn.execute(
                """
                SELECT trading_date, close
                FROM price_bars
                WHERE ticker = ? AND trading_date <= ?
                ORDER BY trading_date DESC
                LIMIT ?
                """,
                (ticker, d_str, lookback_bars + 1),
            ).fetchall()
            rows = list(reversed(rows))
        else:
            rows = self._conn.execute(
                """
                SELECT trading_date, close
                FROM price_bars
                WHERE ticker = ? AND trading_date <= ?
                ORDER BY trading_date ASC
                """,
                (ticker, d_str),
            ).fetchall()

        if not rows:
            return []

        first_date = rows[0]["trading_date"]
        ca_rows = self._conn.execute(
            """
            SELECT ex_date, action_type, ratio, cash_amount_gbp
            FROM corporate_actions
            WHERE ticker = ? AND ex_date > ? AND ex_date <= ?
            ORDER BY ex_date ASC
            """,
            (ticker, first_date, d_str),
        ).fetchall()

        splits_by_date: Dict[date, float] = {}
        divs_by_date: Dict[date, float] = {}
        for r in ca_rows:
            ex_d = date.fromisoformat(r["ex_date"])
            act = CorporateActionType(r["action_type"])
            if act == CorporateActionType.SPLIT:
                splits_by_date[ex_d] = splits_by_date.get(ex_d, 1.0) * float(r["ratio"])
            elif act == CorporateActionType.DIVIDEND and include_dividends:
                divs_by_date[ex_d] = divs_by_date.get(ex_d, 0.0) + float(r["cash_amount_gbp"])

        dates = [date.fromisoformat(r["trading_date"]) for r in rows]
        raw_closes = [float(r["close"]) for r in rows]

        n = len(dates)
        adjusted: List[Tuple[date, float]] = [(dates[0], 0.0)] * n
        cum_split = 1.0
        cum_tr = 1.0

        for idx in range(n - 1, -1, -1):
            d_cur = dates[idx]
            adj_price = raw_closes[idx] * cum_tr / cum_split
            adjusted[idx] = (d_cur, adj_price)

            if idx > 0:
                split_r = splits_by_date.get(d_cur, 1.0)
                div_amt = divs_by_date.get(d_cur, 0.0)
                if div_amt > 0.0:
                    prev_close_ex_basis = raw_closes[idx - 1] / split_r
                    if prev_close_ex_basis > div_amt:
                        tr_step = (prev_close_ex_basis - div_amt) / prev_close_ex_basis
                        cum_tr *= max(0.01, tr_step)
                cum_split *= split_r

        if lookback_bars is not None and len(adjusted) > lookback_bars:
            adjusted = adjusted[-lookback_bars:]
        return adjusted

    def dataset_hash(self) -> str:
        """Compute a deterministic SHA-256 fingerprint of all stored market data."""
        hasher = hashlib.sha256()
        for table, order_by in (
            ("securities", "ticker"),
            ("index_memberships", "index_name, ticker, effective_from"),
            ("corporate_actions", "ex_date, ticker, action_type"),
            ("price_bars", "trading_date, ticker"),
        ):
            rows = self._conn.execute(f"SELECT * FROM {table} ORDER BY {order_by}").fetchall()
            for r in rows:
                hasher.update("|".join(str(x) for x in tuple(r)).encode("utf-8"))
                hasher.update(b"\n")
        return hasher.hexdigest()[:16]

    def perturb_prices_after(self, cutoff_date: date, multiplier: Decimal) -> int:
        """Mutate prices strictly AFTER ``cutoff_date`` (used for anti-lookahead tests)."""
        rows = self._conn.execute(
            "SELECT ticker, trading_date, open, high, low, close FROM price_bars WHERE trading_date > ?",
            (cutoff_date.isoformat(),),
        ).fetchall()
        updates = []
        for r in rows:
            updates.append(
                (
                    str((Decimal(r["open"]) * multiplier).quantize(Decimal("0.0001"))),
                    str((Decimal(r["high"]) * multiplier).quantize(Decimal("0.0001"))),
                    str((Decimal(r["low"]) * multiplier).quantize(Decimal("0.0001"))),
                    str((Decimal(r["close"]) * multiplier).quantize(Decimal("0.0001"))),
                    r["ticker"],
                    r["trading_date"],
                )
            )
        self._conn.executemany(
            """
            UPDATE price_bars
            SET open = ?, high = ?, low = ?, close = ?
            WHERE ticker = ? AND trading_date = ?
            """,
            updates,
        )
        self._conn.commit()
        return len(updates)

    @staticmethod
    def _row_to_bar(row: sqlite3.Row) -> PriceBar:
        return PriceBar(
            ticker=row["ticker"],
            trading_date=date.fromisoformat(row["trading_date"]),
            open=Decimal(row["open"]),
            high=Decimal(row["high"]),
            low=Decimal(row["low"]),
            close=Decimal(row["close"]),
            volume=int(row["volume"]),
            currency=row["currency"],
        )

    @staticmethod
    def _row_to_ca(row: sqlite3.Row) -> CorporateAction:
        return CorporateAction(
            ticker=row["ticker"],
            ex_date=date.fromisoformat(row["ex_date"]),
            action_type=CorporateActionType(row["action_type"]),
            ratio=Decimal(row["ratio"]),
            cash_amount_gbp=Decimal(row["cash_amount_gbp"]),
            pay_date=date.fromisoformat(row["pay_date"]) if row["pay_date"] else None,
            notes=row["notes"],
        )
