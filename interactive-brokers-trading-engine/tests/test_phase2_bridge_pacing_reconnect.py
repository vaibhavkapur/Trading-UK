"""Phase 2 tests: TWS callback bridge, pacing controller, and reconnect without duplicate submission."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import unittest

from ib_engine.bridge import classify_ib_error
from ib_engine.clock import FakeClock
from ib_engine.config import PacingConfig, load_config
from ib_engine.engine import TradingEngine
from ib_engine.models import (
    ContractQuery,
    OrderIntent,
    OrderSide,
    OrderStatus,
    OrderType,
    SessionState,
)
from ib_engine.oms import DuplicateIntentError, UncertainSubmissionError
from ib_engine.pacing import PacingController, PacingLimitExceededError
from ib_engine.simulator import LocalExchangeSimulator


ROOT = Path(__file__).resolve().parents[1]


class TestPacingAndBridge(unittest.TestCase):
    def test_pacing_token_bucket_and_violation_cooldown(self) -> None:
        clock = FakeClock("2026-10-15T09:00:00Z")
        pacing = PacingController(PacingConfig(max_messages_per_second=2, burst_capacity=2), clock=clock)

        self.assertTrue(pacing.try_acquire())
        self.assertTrue(pacing.try_acquire())
        self.assertFalse(pacing.try_acquire())
        with self.assertRaises(PacingLimitExceededError):
            pacing.acquire_or_raise()

        # Advance 0.5s -> 1 token refilled
        clock.advance(0.5)
        self.assertTrue(pacing.try_acquire())

        # IBKR pacing violation (code 100) forces cooldown even if clock moves slightly
        pacing.on_pacing_violation(backoff_seconds=1.5)
        self.assertFalse(pacing.try_acquire())
        clock.advance(1.0)
        self.assertFalse(pacing.try_acquire())
        clock.advance(1.0)
        self.assertTrue(pacing.try_acquire())
        self.assertEqual(pacing.pacing_violations, 1)

    def test_ib_error_code_classification(self) -> None:
        self.assertEqual(classify_ib_error(2104), "INFO")
        self.assertEqual(classify_ib_error(1100), "CONNECTIVITY_LOST")
        self.assertEqual(classify_ib_error(1102), "CONNECTIVITY_RESTORED")
        self.assertEqual(classify_ib_error(100), "PACING_VIOLATION")
        self.assertEqual(classify_ib_error(201), "ORDER_REJECTED")
        self.assertEqual(classify_ib_error(202), "ORDER_CANCELLED")
        self.assertEqual(classify_ib_error(103), "DUPLICATE_ORDER_ID")


class TestReconnectAndUncertainSubmission(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_config(ROOT / "configs" / "offline_sim.json", apply_env=False)
        self.clock = FakeClock("2026-10-15T09:00:00Z")
        self.engine = TradingEngine(self.config, clock=self.clock, auto_fill=False, sleep_on_reconnect=False)
        self.engine.connect()
        assert isinstance(self.engine.transport, LocalExchangeSimulator)
        self.sim = self.engine.transport
        self.shel = self.engine.resolve_contract(ContractQuery(symbol="SHEL", primary_exchange="LSE"))
        self.engine.subscribe_market_data(self.shel)

    def tearDown(self) -> None:
        self.engine.shutdown()

    def test_reconnect_while_order_pending_no_duplicate_submission_or_execution(self) -> None:
        # Inject disconnect right after broker accepts order (before client sees openOrder ack)
        self.sim.set_next_submission_fault("DROP_AFTER_ACCEPT")
        intent = OrderIntent(
            intent_id="intent-pending-reconnect-1",
            correlation_id="corr-pending-1",
            contract_query=ContractQuery(con_id=self.shel.con_id),
            side=OrderSide.BUY,
            order_type=OrderType.LMT,
            quantity=Decimal("100"),
            limit_price=Decimal("2650.00"),
        )
        rec, decision = self.engine.submit_order(intent)
        self.assertTrue(decision.approved)
        self.assertEqual(rec.status, OrderStatus.SUBMIT_UNCERTAIN)
        self.assertEqual(self.engine.session.state, SessionState.RECONNECTING)
        self.assertEqual(self.sim.place_order_calls, 1)

        # Blind retry before reconciliation MUST be blocked
        with self.assertRaises(UncertainSubmissionError):
            self.engine.submit_order(intent)
        self.assertEqual(self.sim.place_order_calls, 1)

        # Simulate two transient connect failures during reconnect backoff, then succeed
        self.sim.set_connect_failures(2)
        summary = self.engine.reconnect(correlation_id="corr-reconnect-1")
        self.assertTrue(summary["reconnected"])
        self.assertEqual(summary["attempts"], 3)
        self.assertEqual(self.engine.session.state, SessionState.READY)
        self.assertIn(intent.intent_id, summary["uncertain_reconciliation"]["recovered"])

        # Order is now confirmed SUBMITTED with zero duplicate placeOrder call
        self.assertEqual(rec.status, OrderStatus.SUBMITTED)
        self.assertEqual(self.sim.place_order_calls, 1)

        # Trying to resubmit the same intent_id after recovery is still blocked
        with self.assertRaises(DuplicateIntentError):
            self.engine.submit_order(intent)
        self.assertEqual(self.sim.place_order_calls, 1)

        # Fill arrives; redelivering execution does not duplicate fill or cash impact
        assert rec.order_id is not None
        exec_rep = self.sim.simulate_fill(rec.order_id, Decimal("100"), Decimal("2650.00"), exec_id="EX-REC-01")
        self.sim.redeliver_execution(exec_rep.exec_id)

        self.assertEqual(rec.filled_qty, Decimal("100"))
        self.assertEqual(self.engine.oms.duplicate_executions_suppressed, 1)
        recon = self.engine.reconcile_portfolio()
        self.assertTrue(recon.matched)

    def test_drop_before_accept_marks_failed_submission_and_allows_controlled_retry(self) -> None:
        self.sim.set_next_submission_fault("DROP_BEFORE_ACCEPT")
        intent = OrderIntent(
            intent_id="intent-drop-before-1",
            correlation_id="corr-drop-before-1",
            contract_query=ContractQuery(con_id=self.shel.con_id),
            side=OrderSide.BUY,
            order_type=OrderType.LMT,
            quantity=Decimal("50"),
            limit_price=Decimal("2650.00"),
        )
        rec, decision = self.engine.submit_order(intent)
        self.assertTrue(decision.approved)
        self.assertEqual(rec.status, OrderStatus.SUBMIT_UNCERTAIN)

        # Reconnect reconciles and sees broker has neither open order nor execution
        summary = self.engine.reconnect(correlation_id="corr-drop-before-reconnect")
        self.assertTrue(summary["reconnected"])
        self.assertIn(intent.intent_id, summary["uncertain_reconciliation"]["failed_unconfirmed"])
        self.assertEqual(rec.status, OrderStatus.FAILED_SUBMISSION)

        # Now controlled retry of the same intent succeeds with a fresh monotonic orderId
        rec_retry, decision_retry = self.engine.submit_order(intent)
        self.assertTrue(decision_retry.approved)
        self.assertEqual(rec_retry.status, OrderStatus.SUBMITTED)
        self.assertEqual(rec_retry.submission_attempts, 2)
        self.assertGreater(rec_retry.order_id, rec.order_id)

    def test_pacing_violation_error_from_broker_marks_order_uncertain_and_triggers_cooldown(self) -> None:
        self.sim.set_next_submission_fault("PACING_VIOLATION")
        intent = OrderIntent(
            intent_id="intent-pacing-100",
            correlation_id="corr-pacing-100",
            contract_query=ContractQuery(con_id=self.shel.con_id),
            side=OrderSide.BUY,
            order_type=OrderType.LMT,
            quantity=Decimal("10"),
            limit_price=Decimal("2650.00"),
        )
        rec, decision = self.engine.submit_order(intent)
        self.assertTrue(decision.approved)
        self.assertEqual(rec.status, OrderStatus.SUBMIT_UNCERTAIN)
        self.assertEqual(self.engine.pacing.pacing_violations, 1)


if __name__ == "__main__":
    unittest.main()
