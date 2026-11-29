"""Phase 1 tests: immutable ledger events, validation, double-entry balance, and idempotency."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from decimal import Decimal

from portfolio_engine.engine import PortfolioEngine
from portfolio_engine.errors import (
    DuplicateEventConflictError,
    UnbalancedEntryError,
    ValidationError,
)
from portfolio_engine.models import (
    DepositEvent,
    DividendEvent,
    FeeEvent,
    FxConversionEvent,
    JournalEntry,
    Posting,
    WithdrawalEvent,
    cash_account,
    capital_account,
)


def utc(year: int, month: int, day: int, hour: int = 12) -> datetime:
    return datetime(year, month, day, hour, 0, tzinfo=timezone.utc)


class TestPhase1LedgerFoundation(unittest.TestCase):
    def test_balanced_postings_across_all_cash_event_types(self) -> None:
        engine = PortfolioEngine()
        engine.apply_events([
            DepositEvent(event_id="E1", timestamp=utc(2026, 1, 5, 9), currency="GBP", amount=Decimal("10000.00")),
            FxConversionEvent(
                event_id="E2",
                timestamp=utc(2026, 1, 5, 10),
                sell_currency="GBP",
                sell_amount=Decimal("4000.00"),
                buy_currency="USD",
                buy_amount=Decimal("5000.00"),
                fee_currency="GBP",
                fee_amount=Decimal("12.50"),
            ),
            FeeEvent(event_id="E3", timestamp=utc(2026, 1, 5, 11), currency="GBP", amount=Decimal("5.00")),
            DividendEvent(
                event_id="E4",
                timestamp=utc(2026, 1, 5, 12),
                instrument_id="AAPL",
                currency="USD",
                gross_amount=Decimal("100.00"),
                withholding_tax=Decimal("15.00"),
            ),
            WithdrawalEvent(event_id="E5", timestamp=utc(2026, 1, 5, 13), currency="GBP", amount=Decimal("500.00")),
        ])

        self.assertTrue(engine.ledger.is_balanced())
        totals = engine.ledger.currency_totals()
        self.assertEqual(totals["GBP"][0], totals["GBP"][1])
        self.assertEqual(totals["USD"][0], totals["USD"][1])

        settled = engine.ledger.settled_cash_by_currency()
        self.assertEqual(settled["GBP"], Decimal("5482.50"))
        self.assertEqual(settled["USD"], Decimal("5085.00"))

    def test_unbalanced_journal_entry_rejected(self) -> None:
        with self.assertRaises(UnbalancedEntryError):
            JournalEntry(
                entry_id="JE-BAD-1",
                event_id="E-BAD",
                correlation_id="CORR-BAD",
                timestamp=utc(2026, 1, 5),
                description="Broken entry",
                postings=(
                    Posting(cash_account("GBP"), "GBP", debit=Decimal("100.00")),
                    Posting(capital_account("GBP"), "GBP", credit=Decimal("99.99")),
                ),
            )

    def test_idempotent_replay_and_conflict_detection(self) -> None:
        engine = PortfolioEngine()
        dep = DepositEvent(event_id="DEP-1", timestamp=utc(2026, 1, 5), currency="GBP", amount=Decimal("2500.00"))

        first = engine.apply_event(dep)
        second = engine.apply_event(dep)
        self.assertEqual(first, second)
        self.assertEqual(len(engine.events), 1)
        self.assertEqual(engine.ledger.settled_cash_by_currency()["GBP"], Decimal("2500.00"))

        # Same event_id with altered amount MUST fail closed
        tampered = DepositEvent(event_id="DEP-1", timestamp=utc(2026, 1, 5), currency="GBP", amount=Decimal("3000.00"))
        with self.assertRaises(DuplicateEventConflictError):
            engine.apply_event(tampered)

    def test_input_validation_rejects_floats_naive_datetimes_and_bad_amounts(self) -> None:
        with self.assertRaises(ValidationError):
            DepositEvent(event_id="BAD-FLOAT", timestamp=utc(2026, 1, 5), currency="GBP", amount=100.5)  # type: ignore[arg-type]

        with self.assertRaises(ValidationError):
            DepositEvent(event_id="BAD-TZ", timestamp=datetime(2026, 1, 5, 12, 0), currency="GBP", amount=Decimal("100"))

        with self.assertRaises(ValidationError):
            DepositEvent(event_id="BAD-NEG", timestamp=utc(2026, 1, 5), currency="GBP", amount=Decimal("-10"))

        with self.assertRaises(ValidationError):
            FxConversionEvent(
                event_id="BAD-SAME-CCY",
                timestamp=utc(2026, 1, 5),
                sell_currency="GBP",
                sell_amount=Decimal("100"),
                buy_currency="GBP",
                buy_amount=Decimal("100"),
            )


if __name__ == "__main__":
    unittest.main()
