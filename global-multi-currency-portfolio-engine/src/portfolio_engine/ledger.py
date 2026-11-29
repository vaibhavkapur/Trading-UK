"""Double-entry multi-currency ledger with strict per-currency balance enforcement."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from typing import Dict, List, Optional, Sequence, Tuple

from portfolio_engine.errors import DuplicateEventConflictError, UnbalancedEntryError
from portfolio_engine.models import (
    AccountCategory,
    JournalEntry,
    Posting,
    TrialBalanceLine,
    account_category,
    capital_account,
    cash_account,
    dividend_income_account,
    dividend_receivable_account,
    fee_expense_account,
    fx_bridge_account,
    position_cost_account,
    realised_pnl_account,
    trade_payable_account,
    trade_receivable_account,
    withholding_tax_account,
)
from portfolio_engine.money import ZERO, normalize_currency, parse_utc_timestamp


class DoubleEntryLedger:
    """Append-only double-entry ledger storing balanced multi-currency journal entries."""

    def __init__(self) -> None:
        self._entries: List[JournalEntry] = []
        self._event_fingerprints: Dict[str, str] = {}
        self._entries_by_event: Dict[str, List[JournalEntry]] = defaultdict(list)

    @property
    def entries(self) -> Tuple[JournalEntry, ...]:
        return tuple(self._entries)

    def has_event(self, event_id: str) -> bool:
        return event_id in self._event_fingerprints

    def check_idempotency(self, event_id: str, fingerprint: str) -> bool:
        """Return True if event was already recorded with identical payload; raise on conflict."""
        existing = self._event_fingerprints.get(event_id)
        if existing is None:
            return False
        if existing != fingerprint:
            raise DuplicateEventConflictError(
                f"Event {event_id!r} already exists with different payload fingerprint "
                f"(existing={existing[:12]}..., incoming={fingerprint[:12]}...)"
            )
        return True

    def record_event_entries(
        self,
        event_id: str,
        fingerprint: str,
        entries: Sequence[JournalEntry],
    ) -> Tuple[JournalEntry, ...]:
        """Atomically append all journal entries produced for a single event."""
        if self.check_idempotency(event_id, fingerprint):
            return tuple(self._entries_by_event[event_id])

        # Validate every entry's balance before mutating state
        for entry in entries:
            self._verify_entry_balanced(entry)

        self._event_fingerprints[event_id] = fingerprint
        for entry in entries:
            self._entries.append(entry)
            self._entries_by_event[event_id].append(entry)
        return tuple(entries)

    def entries_as_of(self, as_of: Optional[datetime] = None) -> List[JournalEntry]:
        """Return entries whose effective timestamp is <= as_of (sorted chronologically)."""
        if as_of is None:
            return sorted(self._entries, key=lambda e: (e.timestamp, e.entry_id))
        cutoff = parse_utc_timestamp(as_of, "as_of")
        return sorted(
            [e for e in self._entries if e.timestamp <= cutoff],
            key=lambda e: (e.timestamp, e.entry_id),
        )

    def trial_balance(self, as_of: Optional[datetime] = None) -> List[TrialBalanceLine]:
        """Compute per-account trial balance as of a timestamp."""
        dr_totals: Dict[Tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
        cr_totals: Dict[Tuple[str, str], Decimal] = defaultdict(lambda: ZERO)

        for entry in self.entries_as_of(as_of):
            for p in entry.postings:
                key = (p.account, p.currency)
                dr_totals[key] += p.debit
                cr_totals[key] += p.credit

        lines: List[TrialBalanceLine] = []
        for account, ccy in sorted(set(dr_totals.keys()) | set(cr_totals.keys())):
            dr = dr_totals[(account, ccy)]
            cr = cr_totals[(account, ccy)]
            cat = account_category(account)
            if cat in (AccountCategory.ASSET, AccountCategory.EXPENSE, AccountCategory.CLEARING):
                normal = dr - cr
            else:
                normal = cr - dr
            lines.append(
                TrialBalanceLine(
                    account=account,
                    currency=ccy,
                    total_debits=dr,
                    total_credits=cr,
                    normal_balance=normal,
                )
            )
        return lines

    def currency_totals(self, as_of: Optional[datetime] = None) -> Dict[str, Tuple[Decimal, Decimal]]:
        """Return {currency: (total_debits, total_credits)} across all accounts."""
        totals_dr: Dict[str, Decimal] = defaultdict(lambda: ZERO)
        totals_cr: Dict[str, Decimal] = defaultdict(lambda: ZERO)
        for entry in self.entries_as_of(as_of):
            for p in entry.postings:
                totals_dr[p.currency] += p.debit
                totals_cr[p.currency] += p.credit
        return {
            ccy: (totals_dr[ccy], totals_cr[ccy])
            for ccy in sorted(set(totals_dr.keys()) | set(totals_cr.keys()))
        }

    def is_balanced(self, as_of: Optional[datetime] = None) -> bool:
        """Verify sum(debits) == sum(credits) independently in every currency."""
        return all(dr == cr for dr, cr in self.currency_totals(as_of).values())

    def account_balance(
        self, account: str, currency: str, as_of: Optional[datetime] = None
    ) -> Decimal:
        """Return normal-sign balance for a single (account, currency) as of timestamp."""
        ccy = normalize_currency(currency)
        dr = ZERO
        cr = ZERO
        for entry in self.entries_as_of(as_of):
            for p in entry.postings:
                if p.account == account and p.currency == ccy:
                    dr += p.debit
                    cr += p.credit
        cat = account_category(account)
        if cat in (AccountCategory.ASSET, AccountCategory.EXPENSE, AccountCategory.CLEARING):
            return dr - cr
        return cr - dr

    def currencies_active(self, as_of: Optional[datetime] = None) -> List[str]:
        """Return all currencies that have appeared in the ledger up to as_of."""
        ccys = set()
        for entry in self.entries_as_of(as_of):
            for p in entry.postings:
                ccys.add(p.currency)
        return sorted(ccys)

    def settled_cash_by_currency(self, as_of: Optional[datetime] = None) -> Dict[str, Decimal]:
        """Return settled cash (ASSET:CASH:<CCY>) for every active currency."""
        out: Dict[str, Decimal] = {}
        for ccy in self.currencies_active(as_of):
            out[ccy] = self.account_balance(cash_account(ccy), ccy, as_of)
        return out

    def pending_settlement_by_currency(self, as_of: Optional[datetime] = None) -> Dict[str, Decimal]:
        """Return net pending cash = trade_receivable + dividend_receivable - trade_payable."""
        out: Dict[str, Decimal] = {}
        for ccy in self.currencies_active(as_of):
            recv = self.account_balance(trade_receivable_account(ccy), ccy, as_of)
            div_recv = self.account_balance(dividend_receivable_account(ccy), ccy, as_of)
            pay = self.account_balance(trade_payable_account(ccy), ccy, as_of)
            out[ccy] = recv + div_recv - pay
        return out

    def trade_date_cash_by_currency(self, as_of: Optional[datetime] = None) -> Dict[str, Decimal]:
        """Return trade-date net cash = settled_cash + pending_settlement per currency."""
        settled = self.settled_cash_by_currency(as_of)
        pending = self.pending_settlement_by_currency(as_of)
        return {ccy: settled.get(ccy, ZERO) + pending.get(ccy, ZERO) for ccy in sorted(set(settled) | set(pending))}

    def position_cost_by_instrument(
        self, as_of: Optional[datetime] = None
    ) -> Dict[Tuple[str, str], Decimal]:
        """Return ledger-tracked cost basis for every (instrument_id, currency)."""
        costs: Dict[Tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
        for line in self.trial_balance(as_of):
            if line.account.startswith("ASSET:POSITION_COST:"):
                parts = line.account.split(":")
                if len(parts) == 4:
                    inst = parts[2]
                    ccy = parts[3]
                    costs[(inst, ccy)] = line.normal_balance
        return dict(costs)

    def summary_accounts_by_currency(
        self, as_of: Optional[datetime] = None
    ) -> Dict[str, Dict[str, Decimal]]:
        """Return key accounting balances per currency for reconciliation and attribution."""
        result: Dict[str, Dict[str, Decimal]] = {}
        for ccy in self.currencies_active(as_of):
            settled = self.account_balance(cash_account(ccy), ccy, as_of)
            t_recv = self.account_balance(trade_receivable_account(ccy), ccy, as_of)
            d_recv = self.account_balance(dividend_receivable_account(ccy), ccy, as_of)
            t_pay = self.account_balance(trade_payable_account(ccy), ccy, as_of)
            cap = self.account_balance(capital_account(ccy), ccy, as_of)
            realised = self.account_balance(realised_pnl_account(ccy), ccy, as_of)
            div_inc = self.account_balance(dividend_income_account(ccy), ccy, as_of)
            fees = self.account_balance(fee_expense_account(ccy), ccy, as_of)
            wht = self.account_balance(withholding_tax_account(ccy), ccy, as_of)
            fx_bridge = self.account_balance(fx_bridge_account(ccy), ccy, as_of)

            pos_cost = ZERO
            for (_, p_ccy), cost_val in self.position_cost_by_instrument(as_of).items():
                if p_ccy == ccy:
                    pos_cost += cost_val

            result[ccy] = {
                "settled_cash": settled,
                "trade_receivable": t_recv,
                "dividend_receivable": d_recv,
                "trade_payable": t_pay,
                "pending_settlement": t_recv + d_recv - t_pay,
                "trade_date_cash": settled + t_recv + d_recv - t_pay,
                "position_cost": pos_cost,
                "capital": cap,
                "realised_pnl": realised,
                "dividend_income": div_inc,
                "fees": fees,
                "withholding_tax": wht,
                "fx_bridge": fx_bridge,
            }
        return result

    @staticmethod
    def _verify_entry_balanced(entry: JournalEntry) -> None:
        by_ccy_dr: Dict[str, Decimal] = defaultdict(lambda: ZERO)
        by_ccy_cr: Dict[str, Decimal] = defaultdict(lambda: ZERO)
        for p in entry.postings:
            by_ccy_dr[p.currency] += p.debit
            by_ccy_cr[p.currency] += p.credit
        for ccy in set(by_ccy_dr) | set(by_ccy_cr):
            if by_ccy_dr[ccy] != by_ccy_cr[ccy]:
                raise UnbalancedEntryError(
                    f"Entry {entry.entry_id} unbalanced in {ccy}: "
                    f"DR={by_ccy_dr[ccy]} CR={by_ccy_cr[ccy]}"
                )
