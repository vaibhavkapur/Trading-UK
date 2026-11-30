"""Durable GBP-base journal on top of the sibling accounting engine (project 24).

The flagship persists journal entries (append-only, unique ``posting_id``);
the sibling ledger, FIFO lot book and FX graph do the accounting through
``PortfolioLedgerAdapter``. A fill is posted exactly once at the application
level: the idempotency key is ``fill:<fill_id>``.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any, Dict, List, Optional

from sqlalchemy.engine import Connection

from uk_trading.domain.errors import NotFound
from uk_trading.domain.hashing import canonical_json, utc_iso
from uk_trading.domain.models import Fill, Instrument, JournalEntry, PortfolioSnapshot
from uk_trading.persistence.db import execute, fetch_all, fetch_one
from uk_trading.persistence.store import Runtime, append_event, next_counter, parse_ts, put_document
from uk_trading.services.market_data import MarketDataService

ZERO = Decimal("0")


class LedgerService:
    def __init__(self, runtime: Runtime, adapter: Any) -> None:
        self.runtime = runtime
        self.adapter = adapter

    # -- journal -------------------------------------------------------------

    def _insert(self, conn: Connection, portfolio_id: str, entry: JournalEntry) -> bool:
        if fetch_one(conn, "SELECT 1 AS x FROM journal_entries WHERE posting_id = :p", {"p": entry.posting_id}):
            return False
        execute(
            conn,
            "INSERT INTO journal_entries (entry_id, posting_id, portfolio_id, seq, effective_time, fill_ref, body)"
            " VALUES (:e, :p, :pf, :s, :t, :f, :b)",
            {
                "e": entry.entry_id,
                "p": entry.posting_id,
                "pf": portfolio_id,
                "s": next_counter(conn, "journal_seq"),
                "t": utc_iso(entry.effective_time),
                "f": entry.fill_ref,
                "b": canonical_json(entry),
            },
        )
        return True

    def entries(self, conn: Connection, portfolio_id: str) -> List[JournalEntry]:
        rows = fetch_all(conn, "SELECT body FROM journal_entries WHERE portfolio_id = :p ORDER BY seq",
                         {"p": portfolio_id})
        return [JournalEntry.model_validate(json.loads(row["body"])) for row in rows]

    def entry_count(self, conn: Connection, portfolio_id: Optional[str] = None) -> int:
        if portfolio_id is None:
            row = fetch_one(conn, "SELECT COUNT(*) AS n FROM journal_entries")
        else:
            row = fetch_one(conn, "SELECT COUNT(*) AS n FROM journal_entries WHERE portfolio_id = :p",
                            {"p": portfolio_id})
        return int(row["n"]) if row else 0

    def seed(self, conn: Connection, portfolio: Dict[str, Any], instruments: Dict[str, Instrument],
             *, correlation_id: str) -> int:
        """Post balanced opening entries for a seed portfolio (idempotent)."""
        portfolio_id = portfolio["portfolio_id"]
        entries = self.adapter.opening_entries(
            portfolio, effective_time=parse_ts(portfolio["seed_effective_time"]), instruments=instruments,
        )
        posted = sum(1 for entry in entries if self._insert(conn, portfolio_id, entry))
        if posted:
            append_event(
                conn, self.runtime, event_type="PortfolioSeeded", aggregate_id=portfolio_id,
                payload={"entries": posted, "account_id": portfolio["account_id"]},
                correlation_id=correlation_id,
            )
        return posted

    def post_fill(self, conn: Connection, fill: Fill, instrument: Instrument, *, portfolio_id: str,
                  correlation_id: str) -> Optional[JournalEntry]:
        """Post one fill to the journal. Returns ``None`` if it was already posted."""
        posting_id = f"fill:{fill.fill_id}"
        if fetch_one(conn, "SELECT 1 AS x FROM journal_entries WHERE posting_id = :p", {"p": posting_id}):
            return None
        entry = self.adapter.fill_to_journal(
            fill, instrument, entry_id=self.runtime.new_id(conn, "je"),
            prior_entries=self.entries(conn, portfolio_id),
        )
        self._insert(conn, portfolio_id, entry)
        append_event(
            conn, self.runtime, event_type="JournalPosted", aggregate_id=portfolio_id,
            payload={"entry_id": entry.entry_id, "posting_id": entry.posting_id, "fill_id": fill.fill_id,
                     "order_id": fill.order_id},
            correlation_id=correlation_id,
        )
        return entry

    # -- read models ---------------------------------------------------------

    def snapshot(
        self,
        conn: Connection,
        *,
        portfolio_id: str,
        account_id: str,
        market: MarketDataService,
        pending_exposure_base: Decimal = ZERO,
        reserved_cash: Optional[Dict[str, Decimal]] = None,
        persist: bool = False,
        correlation_id: Optional[str] = None,
    ) -> PortfolioSnapshot:
        entries = self.entries(conn, portfolio_id)
        if not entries:
            raise NotFound(f"portfolio {portfolio_id!r} has no journal")
        now = self.runtime.now(conn)
        snapshot_id = (
            self.runtime.new_id(conn, "pfs") if persist else f"pfs-live-{portfolio_id}-{len(entries)}"
        )
        snapshot = self.adapter.build_snapshot(
            entries, market.instruments, market.quotes(), market.fx_rates(),
            portfolio_id=portfolio_id, account_id=account_id, as_of=now, snapshot_id=snapshot_id,
            market_snapshot_id=market.snapshot.snapshot_id, pending_exposure_base=pending_exposure_base,
            reserved_cash=reserved_cash,
        )
        if persist:
            put_document(conn, self.runtime, kind="portfolio_snapshot", doc_id=snapshot.snapshot_id,
                         body=snapshot.model_dump(mode="json"), account_id=account_id,
                         correlation_id=correlation_id)
        return snapshot

    def trial_balance(self, conn: Connection, portfolio_id: str) -> Dict[str, Decimal]:
        return self.adapter.trial_balance(self.entries(conn, portfolio_id))

    def account_balances(self, conn: Connection, portfolio_id: str) -> Dict[str, Dict[str, Decimal]]:
        return self.adapter.account_balances(self.entries(conn, portfolio_id))

    def cash_balance(self, conn: Connection, portfolio_id: str, account_id: str, market: MarketDataService,
                     currency: str) -> Decimal:
        snapshot = self.snapshot(conn, portfolio_id=portfolio_id, account_id=account_id, market=market)
        for balance in snapshot.cash:
            if balance.currency == currency:
                return balance.amount
        return ZERO
