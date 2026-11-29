from __future__ import annotations

import csv
from datetime import datetime
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from gbp_fx.models import (
    FXCandle,
    FXQuote,
    QuoteType,
    ReferenceRate,
    ensure_utc,
    format_utc,
    get_pair_spec,
    parse_utc,
)


class FXQuoteStore:
    """SQLite-backed FX quote/candle store with strict UTC as_of filtering and provenance.

    Explicitly separates executable bid/ask candles (`executable_candles`) from
    non-executable indicative/reference rates (`reference_rates`) at the schema
    and query-contract level.
    """

    def __init__(self, db_path: str = ":memory:") -> None:
        self._db_path = db_path
        self._conn = sqlite3.connect(db_path)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()
        self.metadata: Dict[str, object] = {}

    def close(self) -> None:
        self._conn.close()

    def _init_schema(self) -> None:
        cur = self._conn.cursor()
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS executable_candles (
                pair TEXT NOT NULL,
                timestamp_utc TEXT NOT NULL,
                bid_open TEXT,
                bid_high TEXT,
                bid_low TEXT,
                bid_close TEXT,
                ask_open TEXT,
                ask_high TEXT,
                ask_low TEXT,
                ask_close TEXT,
                quote_type TEXT NOT NULL CHECK (quote_type = 'EXECUTABLE'),
                source TEXT NOT NULL,
                revision TEXT NOT NULL,
                licence TEXT NOT NULL,
                is_missing INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (pair, timestamp_utc)
            );

            CREATE INDEX IF NOT EXISTS idx_exec_pair_ts
                ON executable_candles (pair, timestamp_utc);

            CREATE TABLE IF NOT EXISTS reference_rates (
                pair TEXT NOT NULL,
                timestamp_utc TEXT NOT NULL,
                rate TEXT NOT NULL,
                quote_type TEXT NOT NULL CHECK (quote_type = 'REFERENCE'),
                source TEXT NOT NULL,
                revision TEXT NOT NULL,
                licence TEXT NOT NULL,
                PRIMARY KEY (pair, timestamp_utc, source)
            );

            CREATE INDEX IF NOT EXISTS idx_ref_pair_ts
                ON reference_rates (pair, timestamp_utc);

            CREATE TABLE IF NOT EXISTS cross_quotes (
                pair TEXT NOT NULL,
                timestamp_utc TEXT NOT NULL,
                bid TEXT NOT NULL,
                ask TEXT NOT NULL,
                quote_type TEXT NOT NULL,
                source TEXT NOT NULL,
                revision TEXT NOT NULL,
                licence TEXT NOT NULL,
                PRIMARY KEY (pair, timestamp_utc)
            );
            """
        )
        self._conn.commit()

    def load_fixture_directory(self, fixture_dir: Path) -> Dict[str, object]:
        """Load synthetic or explicitly permitted fixtures into the store."""
        meta_path = fixture_dir / "metadata.json"
        if meta_path.exists():
            self.metadata = json.loads(meta_path.read_text(encoding="utf-8"))

        candles_path = fixture_dir / "executable_candles.csv"
        if candles_path.exists():
            candles: List[FXCandle] = []
            with candles_path.open("r", encoding="utf-8") as fh:
                for row in csv.DictReader(fh):
                    qtype = QuoteType(row["quote_type"])
                    if qtype != QuoteType.EXECUTABLE:
                        raise ValueError(
                            f"Refusing to ingest non-executable row into executable_candles: {row}"
                        )
                    is_missing = row.get("is_missing", "false").lower() == "true"
                    if is_missing:
                        zero = Decimal("0")
                        candles.append(
                            FXCandle(
                                pair=get_pair_spec(row["pair"]).symbol,
                                timestamp_utc=parse_utc(row["timestamp_utc"]),
                                bid_open=zero,
                                bid_high=zero,
                                bid_low=zero,
                                bid_close=zero,
                                ask_open=zero,
                                ask_high=zero,
                                ask_low=zero,
                                ask_close=zero,
                                quote_type=QuoteType.EXECUTABLE,
                                source=row["source"],
                                revision=row["revision"],
                                licence=row["licence"],
                                is_missing=True,
                            )
                        )
                    else:
                        candles.append(
                            FXCandle(
                                pair=get_pair_spec(row["pair"]).symbol,
                                timestamp_utc=parse_utc(row["timestamp_utc"]),
                                bid_open=Decimal(row["bid_open"]),
                                bid_high=Decimal(row["bid_high"]),
                                bid_low=Decimal(row["bid_low"]),
                                bid_close=Decimal(row["bid_close"]),
                                ask_open=Decimal(row["ask_open"]),
                                ask_high=Decimal(row["ask_high"]),
                                ask_low=Decimal(row["ask_low"]),
                                ask_close=Decimal(row["ask_close"]),
                                quote_type=QuoteType.EXECUTABLE,
                                source=row["source"],
                                revision=row["revision"],
                                licence=row["licence"],
                                is_missing=False,
                            )
                        )
            self.insert_executable_candles(candles)

        ref_path = fixture_dir / "reference_rates.csv"
        if ref_path.exists():
            refs: List[ReferenceRate] = []
            with ref_path.open("r", encoding="utf-8") as fh:
                for row in csv.DictReader(fh):
                    refs.append(
                        ReferenceRate(
                            pair=get_pair_spec(row["pair"]).symbol,
                            timestamp_utc=parse_utc(row["timestamp_utc"]),
                            rate=Decimal(row["rate"]),
                            source=row["source"],
                            revision=row["revision"],
                            licence=row["licence"],
                            quote_type=QuoteType.REFERENCE,
                        )
                    )
            self.insert_reference_rates(refs)

        cross_path = fixture_dir / "cross_quotes.csv"
        if cross_path.exists():
            with cross_path.open("r", encoding="utf-8") as fh:
                rows = [
                    (
                        get_pair_spec(r["pair"]).symbol,
                        format_utc(parse_utc(r["timestamp_utc"])),
                        r["bid"],
                        r["ask"],
                        r["quote_type"],
                        r["source"],
                        r["revision"],
                        r["licence"],
                    )
                    for r in csv.DictReader(fh)
                ]
            self._conn.executemany(
                """
                INSERT OR REPLACE INTO cross_quotes
                (pair, timestamp_utc, bid, ask, quote_type, source, revision, licence)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            self._conn.commit()

        return self.metadata

    def insert_executable_candles(self, candles: Iterable[FXCandle]) -> int:
        rows = []
        for c in candles:
            if c.quote_type != QuoteType.EXECUTABLE:
                raise ValueError(
                    f"Cannot store {c.quote_type.value} quote in executable_candles table"
                )
            rows.append(
                (
                    get_pair_spec(c.pair).symbol,
                    format_utc(c.timestamp_utc),
                    None if c.is_missing else str(c.bid_open),
                    None if c.is_missing else str(c.bid_high),
                    None if c.is_missing else str(c.bid_low),
                    None if c.is_missing else str(c.bid_close),
                    None if c.is_missing else str(c.ask_open),
                    None if c.is_missing else str(c.ask_high),
                    None if c.is_missing else str(c.ask_low),
                    None if c.is_missing else str(c.ask_close),
                    c.quote_type.value,
                    c.source,
                    c.revision,
                    c.licence,
                    1 if c.is_missing else 0,
                )
            )
        self._conn.executemany(
            """
            INSERT OR REPLACE INTO executable_candles
            (pair, timestamp_utc, bid_open, bid_high, bid_low, bid_close,
             ask_open, ask_high, ask_low, ask_close, quote_type, source, revision, licence, is_missing)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        self._conn.commit()
        return len(rows)

    def insert_reference_rates(self, rates: Iterable[ReferenceRate]) -> int:
        rows = []
        for r in rates:
            if r.quote_type != QuoteType.REFERENCE:
                raise ValueError("Reference rates table only accepts QuoteType.REFERENCE")
            rows.append(
                (
                    get_pair_spec(r.pair).symbol,
                    format_utc(r.timestamp_utc),
                    str(r.rate),
                    QuoteType.REFERENCE.value,
                    r.source,
                    r.revision,
                    r.licence,
                )
            )
        self._conn.executemany(
            """
            INSERT OR REPLACE INTO reference_rates
            (pair, timestamp_utc, rate, quote_type, source, revision, licence)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        self._conn.commit()
        return len(rows)

    def _row_to_candle(self, row: sqlite3.Row) -> FXCandle:
        is_missing = bool(row["is_missing"])
        zero = Decimal("0")
        return FXCandle(
            pair=row["pair"],
            timestamp_utc=parse_utc(row["timestamp_utc"]),
            bid_open=zero if is_missing else Decimal(row["bid_open"]),
            bid_high=zero if is_missing else Decimal(row["bid_high"]),
            bid_low=zero if is_missing else Decimal(row["bid_low"]),
            bid_close=zero if is_missing else Decimal(row["bid_close"]),
            ask_open=zero if is_missing else Decimal(row["ask_open"]),
            ask_high=zero if is_missing else Decimal(row["ask_high"]),
            ask_low=zero if is_missing else Decimal(row["ask_low"]),
            ask_close=zero if is_missing else Decimal(row["ask_close"]),
            quote_type=QuoteType(row["quote_type"]),
            source=row["source"],
            revision=row["revision"],
            licence=row["licence"],
            is_missing=is_missing,
        )

    def get_executable_candles(
        self,
        pair: str,
        start_utc: Optional[datetime] = None,
        end_utc: Optional[datetime] = None,
        as_of_utc: Optional[datetime] = None,
        include_missing: bool = False,
    ) -> List[FXCandle]:
        """Query executable bid/ask candles with strict causal `as_of_utc` ceiling."""
        canonical = get_pair_spec(pair).symbol
        clauses = ["pair = ?"]
        params: List[object] = [canonical]

        if start_utc is not None:
            clauses.append("timestamp_utc >= ?")
            params.append(format_utc(start_utc))
        if end_utc is not None:
            clauses.append("timestamp_utc <= ?")
            params.append(format_utc(end_utc))
        if as_of_utc is not None:
            clauses.append("timestamp_utc <= ?")
            params.append(format_utc(as_of_utc))
        if not include_missing:
            clauses.append("is_missing = 0")

        sql = f"""
            SELECT * FROM executable_candles
            WHERE {' AND '.join(clauses)}
            ORDER BY timestamp_utc ASC
        """
        rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_candle(r) for r in rows]

    def get_reference_rates(
        self,
        pair: str,
        start_utc: Optional[datetime] = None,
        end_utc: Optional[datetime] = None,
        as_of_utc: Optional[datetime] = None,
    ) -> List[ReferenceRate]:
        """Query non-executable indicative/reference fixing rates."""
        canonical = get_pair_spec(pair).symbol
        clauses = ["pair = ?"]
        params: List[object] = [canonical]
        if start_utc is not None:
            clauses.append("timestamp_utc >= ?")
            params.append(format_utc(start_utc))
        if end_utc is not None:
            clauses.append("timestamp_utc <= ?")
            params.append(format_utc(end_utc))
        if as_of_utc is not None:
            clauses.append("timestamp_utc <= ?")
            params.append(format_utc(as_of_utc))

        sql = f"""
            SELECT * FROM reference_rates
            WHERE {' AND '.join(clauses)}
            ORDER BY timestamp_utc ASC
        """
        rows = self._conn.execute(sql, params).fetchall()
        return [
            ReferenceRate(
                pair=r["pair"],
                timestamp_utc=parse_utc(r["timestamp_utc"]),
                rate=Decimal(r["rate"]),
                source=r["source"],
                revision=r["revision"],
                licence=r["licence"],
                quote_type=QuoteType.REFERENCE,
            )
            for r in rows
        ]

    def get_reference_as_quote(self, pair: str, as_of_utc: datetime) -> Optional[FXQuote]:
        """Return latest reference rate as an explicitly non-executable FXQuote (for audit/comparison only)."""
        rates = self.get_reference_rates(pair, as_of_utc=as_of_utc)
        if not rates:
            return None
        latest = rates[-1]
        return FXQuote(
            pair=latest.pair,
            timestamp_utc=latest.timestamp_utc,
            bid=latest.rate,
            ask=latest.rate,
            quote_type=QuoteType.REFERENCE,
            source=latest.source,
        )

    def get_cross_quotes(self, pair: str) -> List[FXQuote]:
        canonical = get_pair_spec(pair).symbol
        rows = self._conn.execute(
            """
            SELECT * FROM cross_quotes
            WHERE pair = ?
            ORDER BY timestamp_utc ASC
            """,
            (canonical,),
        ).fetchall()
        return [
            FXQuote(
                pair=r["pair"],
                timestamp_utc=parse_utc(r["timestamp_utc"]),
                bid=Decimal(r["bid"]),
                ask=Decimal(r["ask"]),
                quote_type=QuoteType(r["quote_type"]),
                source=r["source"],
            )
            for r in rows
        ]

    def list_timestamps(
        self,
        pairs: Sequence[str],
        start_utc: Optional[datetime] = None,
        end_utc: Optional[datetime] = None,
    ) -> List[datetime]:
        """Return sorted union of UTC bar timestamps across requested pairs."""
        canonical = [get_pair_spec(p).symbol for p in pairs]
        placeholders = ",".join("?" for _ in canonical)
        clauses = [f"pair IN ({placeholders})"]
        params: List[object] = list(canonical)
        if start_utc is not None:
            clauses.append("timestamp_utc >= ?")
            params.append(format_utc(start_utc))
        if end_utc is not None:
            clauses.append("timestamp_utc <= ?")
            params.append(format_utc(end_utc))
        sql = f"""
            SELECT DISTINCT timestamp_utc FROM executable_candles
            WHERE {' AND '.join(clauses)}
            ORDER BY timestamp_utc ASC
        """
        rows = self._conn.execute(sql, params).fetchall()
        return [parse_utc(r["timestamp_utc"]) for r in rows]

    def load_aligned_panel(
        self,
        pairs: Sequence[str],
        start_utc: Optional[datetime] = None,
        end_utc: Optional[datetime] = None,
    ) -> Tuple[List[datetime], Dict[str, Dict[datetime, FXCandle]]]:
        """Load timestamp-indexed executable candles (including missing markers) for replay."""
        timestamps = self.list_timestamps(pairs, start_utc=start_utc, end_utc=end_utc)
        panel: Dict[str, Dict[datetime, FXCandle]] = {}
        for pair in pairs:
            canonical = get_pair_spec(pair).symbol
            candles = self.get_executable_candles(
                canonical,
                start_utc=start_utc,
                end_utc=end_utc,
                include_missing=True,
            )
            panel[canonical] = {c.timestamp_utc: c for c in candles}
        return timestamps, panel
