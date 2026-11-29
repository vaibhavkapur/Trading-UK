"""Durable SQLite persistence adapter (with PostgreSQL-aligned relational schema)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Sequence, Union

from portfolio_engine.engine import NavSnapshot
from portfolio_engine.errors import DuplicateEventConflictError
from portfolio_engine.models import JournalEntry, LedgerEvent, event_from_dict
from portfolio_engine.money import format_utc


SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS ledger_events (
    event_id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    timestamp_utc TEXT NOT NULL,
    correlation_id TEXT NOT NULL,
    source TEXT NOT NULL,
    revision INTEGER NOT NULL,
    fingerprint TEXT NOT NULL,
    payload_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS journal_entries (
    entry_id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL,
    correlation_id TEXT NOT NULL,
    timestamp_utc TEXT NOT NULL,
    description TEXT NOT NULL,
    config_version TEXT NOT NULL,
    is_settlement_entry INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (event_id) REFERENCES ledger_events(event_id)
);

CREATE TABLE IF NOT EXISTS journal_postings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id TEXT NOT NULL,
    account TEXT NOT NULL,
    currency TEXT NOT NULL,
    debit TEXT NOT NULL,
    credit TEXT NOT NULL,
    memo TEXT NOT NULL,
    FOREIGN KEY (entry_id) REFERENCES journal_entries(entry_id)
);

CREATE TABLE IF NOT EXISTS nav_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    portfolio_id TEXT NOT NULL,
    config_version TEXT NOT NULL,
    as_of_utc TEXT NOT NULL,
    correlation_id TEXT NOT NULL,
    base_currency TEXT NOT NULL,
    nav_base TEXT NOT NULL,
    state_digest TEXT NOT NULL,
    snapshot_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_ts ON ledger_events(timestamp_utc);
CREATE INDEX IF NOT EXISTS idx_entries_ts ON journal_entries(timestamp_utc);
CREATE INDEX IF NOT EXISTS idx_postings_entry ON journal_postings(entry_id);
"""


class SQLiteLedgerStore:
    """Zero-dependency SQLite store persisting events, postings, and NAV snapshots."""

    def __init__(self, path: Union[str, Path] = ":memory:") -> None:
        self._path = str(path)
        self._conn = sqlite3.connect(self._path)
        self._conn.execute("PRAGMA foreign_keys = ON;")
        self._conn.executescript(SQLITE_DDL)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def save_event_and_entries(
        self,
        event: LedgerEvent,
        entries: Sequence[JournalEntry],
    ) -> bool:
        """Persist event and journal entries idempotently; returns False if already stored."""
        fp = event.fingerprint()
        cur = self._conn.execute(
            "SELECT fingerprint FROM ledger_events WHERE event_id = ?",
            (event.event_id,),
        )
        row = cur.fetchone()
        if row is not None:
            if row[0] != fp:
                raise DuplicateEventConflictError(
                    f"Stored event {event.event_id} has conflicting fingerprint"
                )
            return False

        payload = event.to_dict()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO ledger_events (
                    event_id, event_type, timestamp_utc, correlation_id,
                    source, revision, fingerprint, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.event_id,
                    payload["event_type"],
                    format_utc(event.timestamp),
                    event.correlation_id,
                    event.source,
                    event.revision,
                    fp,
                    json.dumps(payload, sort_keys=True),
                ),
            )
            for entry in entries:
                self._conn.execute(
                    """
                    INSERT INTO journal_entries (
                        entry_id, event_id, correlation_id, timestamp_utc,
                        description, config_version, is_settlement_entry
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        entry.entry_id,
                        entry.event_id,
                        entry.correlation_id,
                        format_utc(entry.timestamp),
                        entry.description,
                        entry.config_version,
                        1 if entry.is_settlement_entry else 0,
                    ),
                )
                for p in entry.postings:
                    self._conn.execute(
                        """
                        INSERT INTO journal_postings (
                            entry_id, account, currency, debit, credit, memo
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            entry.entry_id,
                            p.account,
                            p.currency,
                            str(p.debit),
                            str(p.credit),
                            p.memo,
                        ),
                    )
        return True

    def load_events(self) -> List[LedgerEvent]:
        """Load all persisted events ordered by UTC timestamp."""
        cur = self._conn.execute(
            "SELECT payload_json FROM ledger_events ORDER BY timestamp_utc ASC, rowid ASC"
        )
        return [event_from_dict(json.loads(row[0])) for row in cur.fetchall()]

    def save_nav_snapshot(self, snapshot: NavSnapshot) -> None:
        """Persist an immutable NAV snapshot audit record."""
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO nav_snapshots (
                    portfolio_id, config_version, as_of_utc, correlation_id,
                    base_currency, nav_base, state_digest, snapshot_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snapshot.portfolio_id,
                    snapshot.config_version,
                    format_utc(snapshot.as_of),
                    snapshot.correlation_id,
                    snapshot.base_currency,
                    str(snapshot.nav_base),
                    snapshot.state_digest,
                    json.dumps(snapshot.to_dict(), sort_keys=True),
                ),
            )

    def count_records(self) -> Dict[str, int]:
        """Return row counts across persisted tables for audit summaries."""
        counts: Dict[str, int] = {}
        for table in ("ledger_events", "journal_entries", "journal_postings", "nav_snapshots"):
            cur = self._conn.execute(f"SELECT COUNT(*) FROM {table}")
            counts[table] = int(cur.fetchone()[0])
        return counts
