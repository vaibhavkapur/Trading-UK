from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from fca_control_engine.cli import bootstrap_engine
from fca_control_engine.domain.models import (
    DecisionStatus,
    ExecutionStatus,
    OrderIntent,
    ReservationStatus,
    Side,
    parse_utc,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BASE_TS = parse_utc("2026-03-10T09:30:00Z")


def make_intent(
    intent_id: str,
    strategy_id: str = "UK-EQ-MM-01",
    instrument: str = "AZN.L",
    quantity: str = "100",
    limit_price: str = "115.00",
    currency: str = "GBP",
    ts_offset_ms: int = 0,
    idempotency_key: str | None = None,
) -> OrderIntent:
    return OrderIntent(
        intent_id=intent_id,
        idempotency_key=idempotency_key or f"IDEMP-{intent_id}",
        correlation_id=f"CORR-{intent_id}",
        strategy_id=strategy_id,
        instrument=instrument,
        side=Side.BUY,
        quantity=Decimal(quantity),
        limit_price=Decimal(limit_price),
        currency=currency,
        timestamp_utc=BASE_TS + timedelta(milliseconds=ts_offset_ms),
    )


class TestPhase2PreTradeAndConcurrency(unittest.TestCase):
    def test_deterministic_pretrade_checks_reject_each_violation(self) -> None:
        engine, _, store = bootstrap_engine(PROJECT_ROOT)
        try:
            # 1. Valid order
            d_ok = engine.submit_intent(make_intent("T-OK", quantity="100", limit_price="115.10"))
            self.assertEqual(d_ok.status, DecisionStatus.APPROVED)
            self.assertEqual(d_ok.notional_gbp, Decimal("11510.00"))
            self.assertIsNotNone(d_ok.reservation_id)

            # 2. Oversized quantity and notional
            d_big = engine.submit_intent(make_intent("T-BIG", quantity="1200", limit_price="115.00", ts_offset_ms=50))
            self.assertEqual(d_big.status, DecisionStatus.REJECTED)
            codes = {c.code for c in d_big.checks if not c.passed}
            self.assertIn("ORDER_SIZE_LIMIT_EXCEEDED", codes)
            self.assertIn("ORDER_NOTIONAL_LIMIT_EXCEEDED", codes)

            # 3. Price collar breach (ULVR.L mid=45.00, 150bps collar -> 49.00 is ~889bps)
            d_collar = engine.submit_intent(
                make_intent("T-COL", instrument="ULVR.L", quantity="10", limit_price="49.00", ts_offset_ms=100)
            )
            self.assertEqual(d_collar.status, DecisionStatus.REJECTED)
            self.assertIn("PRICE_COLLAR_BREACHED", {c.code for c in d_collar.checks if not c.passed})

            # 4. Restricted instrument
            d_rest = engine.submit_intent(
                make_intent("T-RES", instrument="EMBARGO.L", quantity="10", limit_price="10.01", ts_offset_ms=150)
            )
            self.assertEqual(d_rest.status, DecisionStatus.REJECTED)
            self.assertIn("INSTRUMENT_RESTRICTED", {c.code for c in d_rest.checks if not c.passed})

            # 5. Unapproved strategy (TESTING)
            d_strat = engine.submit_intent(
                make_intent("T-UNAPP", strategy_id="UK-EQ-EXP-99", quantity="10", limit_price="115.00", ts_offset_ms=200)
            )
            self.assertEqual(d_strat.status, DecisionStatus.REJECTED)
            self.assertIn("STRATEGY_NOT_APPROVED", {c.code for c in d_strat.checks if not c.passed})

            # 6. Currency mismatch
            d_ccy = engine.submit_intent(
                make_intent("T-CCY", currency="USD", quantity="10", limit_price="115.00", ts_offset_ms=250)
            )
            self.assertEqual(d_ccy.status, DecisionStatus.REJECTED)
            self.assertIn("CURRENCY_MISMATCH", {c.code for c in d_ccy.checks if not c.passed})
        finally:
            store.close()

    def test_sliding_window_message_rate_limit(self) -> None:
        engine, market_data, store = bootstrap_engine(PROJECT_ROOT)
        try:
            # UK-EQ-MM-01 policy_v1 limit is 6 messages per 10s
            outcomes = []
            for i in range(8):
                dec = engine.submit_intent(
                    make_intent(f"RATE-{i}", instrument="HSBA.L", quantity="10", limit_price="6.80", ts_offset_ms=i * 100)
                )
                outcomes.append(dec.status)
            self.assertEqual(outcomes[:6], [DecisionStatus.APPROVED] * 6)
            self.assertEqual(outcomes[6:], [DecisionStatus.REJECTED, DecisionStatus.REJECTED])

            # Advance clock past the 10s window and refresh quotes -> new message permitted again
            later = BASE_TS + timedelta(seconds=12)
            market_data.refresh_all_timestamps(later - timedelta(seconds=1))
            dec_after = engine.submit_intent(
                OrderIntent(
                    intent_id="RATE-AFTER",
                    idempotency_key="IDEMP-RATE-AFTER",
                    correlation_id="CORR-RATE-AFTER",
                    strategy_id="UK-EQ-MM-01",
                    instrument="HSBA.L",
                    side=Side.BUY,
                    quantity=Decimal("10"),
                    limit_price=Decimal("6.80"),
                    currency="GBP",
                    timestamp_utc=later,
                )
            )
            self.assertEqual(dec_after.status, DecisionStatus.APPROVED)
        finally:
            store.close()

    def test_exposure_release_on_venue_reject_and_partial_fill(self) -> None:
        engine, _, store = bootstrap_engine(PROJECT_ROOT)
        try:
            # Configure venue rejection on first intent -> full exposure must be released
            engine.execution_simulator.set_intent_outcome("REL-1", ExecutionStatus.REJECTED)
            d1 = engine.submit_intent(make_intent("REL-1", quantity="300", limit_price="115.00"))
            self.assertEqual(d1.status, DecisionStatus.REJECTED)
            self.assertEqual(store.get_exposure_summary()["global_gross_notional_gbp"], "0.00")

            # Configure 50% partial fill on second intent -> only 50% notional committed
            engine.execution_simulator.set_intent_outcome(
                "PART-1", ExecutionStatus.PARTIALLY_FILLED, partial_fill_ratio=Decimal("0.5")
            )
            d2 = engine.submit_intent(make_intent("PART-1", quantity="200", limit_price="115.00", ts_offset_ms=50))
            self.assertEqual(d2.status, DecisionStatus.APPROVED)
            # 100 * 115.00 = 11500.00 (half of 23000.00)
            self.assertEqual(store.get_exposure_summary()["global_gross_notional_gbp"], "11500.00")
        finally:
            store.close()

    def test_concurrent_orders_cannot_bypass_aggregate_caps(self) -> None:
        """Acceptance criterion: concurrent orders cannot bypass strategy or global aggregate caps."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "concurrent_risk.sqlite3")
            engine, _, store = bootstrap_engine(PROJECT_ROOT, db_path=db_path)
            try:
                # Raise message rate limit in-memory for stress test so exposure cap is the binding constraint
                policy = engine.policy_registry.active_policy
                orig_mm = policy.strategy_limits["UK-EQ-MM-01"]
                orig_vwap = policy.strategy_limits["UK-EQ-VWAP-02"]
                object.__setattr__(orig_mm, "max_messages_per_window", 100)
                object.__setattr__(orig_vwap, "max_messages_per_window", 100)
                object.__setattr__(policy, "global_max_messages_per_window", 200)

                # Strategy UK-EQ-MM-01 cap = £120,000; each order = 250 * £115.00 = £28,750
                # Max orders fitting under £120,000 is floor(120000 / 28750) = 4 (£115,000).
                # Strategy UK-EQ-VWAP-02 cap = £150,000; each order = 1000 * £26.50 = £26,500
                # Global cap = £250,000 -> combined total MUST NEVER exceed £250,000!
                intents = [
                    make_intent(f"CONC-MM-{i}", strategy_id="UK-EQ-MM-01", instrument="AZN.L", quantity="250", limit_price="115.00")
                    for i in range(16)
                ] + [
                    make_intent(f"CONC-VW-{i}", strategy_id="UK-EQ-VWAP-02", instrument="SHEL.L", quantity="1000", limit_price="26.50")
                    for i in range(16)
                ]

                with ThreadPoolExecutor(max_workers=16) as pool:
                    decisions = list(pool.map(engine.submit_intent, intents))

                approved = [d for d in decisions if d.status == DecisionStatus.APPROVED]
                rejected = [d for d in decisions if d.status == DecisionStatus.REJECTED]
                self.assertEqual(len(approved) + len(rejected), 32)

                summary = store.get_exposure_summary()
                global_total = Decimal(summary["global_gross_notional_gbp"])
                mm_total = Decimal(summary["strategies"]["UK-EQ-MM-01"]["gross_notional_gbp"])
                vw_total = Decimal(summary["strategies"]["UK-EQ-VWAP-02"]["gross_notional_gbp"])

                self.assertLessEqual(mm_total, Decimal("120000.00"))
                self.assertLessEqual(vw_total, Decimal("150000.00"))
                self.assertLessEqual(global_total, Decimal("250000.00"))
                self.assertEqual(mm_total + vw_total, global_total)
                # Ensure maximum legal utilization occurred (4 MM orders = 115,000; 5 VWAP orders = 132,500; sum = 247,500)
                self.assertEqual(mm_total, Decimal("115000.00"))
                self.assertEqual(vw_total, Decimal("132500.00"))
                self.assertEqual(global_total, Decimal("247500.00"))
            finally:
                store.close()

    def test_ambiguous_execution_blocks_retry_until_reconciled(self) -> None:
        engine, _, store = bootstrap_engine(PROJECT_ROOT)
        try:
            engine.execution_simulator.set_intent_outcome("AMB-1", ExecutionStatus.AMBIGUOUS_TIMEOUT)
            first = engine.submit_intent(
                make_intent("AMB-1", quantity="100", limit_price="115.00", idempotency_key="IDEMP-AMB-1")
            )
            self.assertEqual(first.status, DecisionStatus.RECONCILIATION_REQUIRED)
            self.assertIsNotNone(first.reservation_id)
            self.assertEqual(store.count_ambiguous_reservations(), 1)
            # Exposure remains held conservatively while ambiguous
            self.assertEqual(store.get_exposure_summary()["global_gross_notional_gbp"], "11500.00")

            # Retrying with the same idempotency_key must be blocked pending reconciliation
            retry = engine.submit_intent(
                make_intent("AMB-1-RETRY", quantity="100", limit_price="115.00", idempotency_key="IDEMP-AMB-1", ts_offset_ms=50)
            )
            self.assertEqual(retry.status, DecisionStatus.RECONCILIATION_REQUIRED)
            self.assertIn(
                "AMBIGUOUS_RETRY_BLOCKED_PENDING_RECONCILIATION",
                {c.code for c in retry.checks if not c.passed},
            )

            # Reconcile reservation to RELEASED after confirming venue never received order
            rec = engine.reconcile_reservation(
                reservation_id=first.reservation_id,
                final_status=ReservationStatus.RELEASED,
                actor="risk.ops@demo.local",
                notes="Confirmed via drop-copy reconciliation that order was not accepted.",
                correlation_id="CORR-RECON-01",
            )
            self.assertEqual(rec.status, ReservationStatus.RELEASED)
            self.assertEqual(store.count_ambiguous_reservations(), 0)
            self.assertEqual(store.get_exposure_summary()["global_gross_notional_gbp"], "0.00")
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
