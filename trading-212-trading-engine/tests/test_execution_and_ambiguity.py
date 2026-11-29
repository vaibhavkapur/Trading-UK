"""Tests for demo order placement, cancellation, and ambiguous HTTP timeout reconciliation."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from t212_engine.config import EngineConfig
from t212_engine.domain import OrderJournalState
from t212_engine.errors import BrokerAPIError, StaleDataError
from t212_engine.service import Trading212EngineService

CONFIG_PATH = Path(__file__).resolve().parents[1] / "configs" / "default.json"


class ExecutionAndAmbiguityTests(unittest.TestCase):
    def _make_service(self) -> Trading212EngineService:
        fixed_now = datetime(2026, 11, 28, 10, 0, 0, tzinfo=timezone.utc)
        cfg = EngineConfig.from_file(CONFIG_PATH)
        return Trading212EngineService(
            cfg,
            sleeper=lambda _: None,
            now_utc=lambda: fixed_now,
        )

    def test_supported_order_types_and_cancellation_release_cash(self) -> None:
        svc = self._make_service()
        self.addCleanup(svc.close)

        initial_free = svc.client.get_account_cash().free

        # 1. MARKET buy (GBX fractional)
        mkt = svc.submit_order(
            ticker="AZNl_EQ",
            side="BUY",
            order_type="MARKET",
            quantity="1.5",
            correlation_id="test-mkt",
        )
        self.assertEqual(mkt.journal_record.state, OrderJournalState.FILLED)
        self.assertIsNotNone(mkt.broker_order)

        # 2. LIMIT buy (GBP)
        lim = svc.submit_order(
            ticker="VUAGl_EQ",
            side="BUY",
            order_type="LIMIT",
            quantity="2",
            limit_price="80.00",
            time_validity="GOOD_TILL_CANCEL",
            correlation_id="test-lim",
        )
        self.assertEqual(lim.journal_record.state, OrderJournalState.SUBMITTED)
        assert lim.broker_order is not None

        # 3. STOP buy (GBP)
        stp = svc.submit_order(
            ticker="VUAGl_EQ",
            side="BUY",
            order_type="STOP",
            quantity="1",
            stop_price="90.00",
            time_validity="DAY",
            correlation_id="test-stp",
        )
        self.assertEqual(stp.journal_record.state, OrderJournalState.SUBMITTED)

        # 4. STOP_LIMIT buy (GBP)
        stplim = svc.submit_order(
            ticker="VUAGl_EQ",
            side="BUY",
            order_type="STOP_LIMIT",
            quantity="1",
            stop_price="90.00",
            limit_price="91.00",
            time_validity="DAY",
            correlation_id="test-stplim",
        )
        self.assertEqual(stplim.journal_record.state, OrderJournalState.SUBMITTED)

        # Cancel limit order and verify blocked cash decreases by £160.00
        blocked_before = svc.client.get_account_cash().blocked
        cancel = svc.cancel_order(lim.broker_order.order_id, correlation_id="test-cancel")
        self.assertTrue(cancel.cancelled)
        blocked_after = svc.client.get_account_cash().blocked
        self.assertEqual(blocked_before - blocked_after, Decimal("160.00"))
        self.assertLess(svc.client.get_account_cash().free, initial_free)

    def test_timeout_after_limit_submission_reconciles_without_duplicate_order(self) -> None:
        svc = self._make_service()
        self.addCleanup(svc.close)
        assert svc.offline_broker is not None

        svc.offline_broker.inject_fault(
            "POST",
            "/api/v0/equity/orders/limit",
            {"type": "timeout_after_accept"},
        )

        result = svc.submit_order(
            ticker="VWRPl_EQ",
            side="BUY",
            order_type="LIMIT",
            quantity="3",
            limit_price="101.50",
            time_validity="DAY",
            correlation_id="corr-timeout-found",
        )

        self.assertTrue(result.ambiguous_outcome_occurred)
        self.assertTrue(result.reconciled)
        self.assertTrue(result.duplicate_prevented)
        self.assertEqual(result.journal_record.state, OrderJournalState.RECONCILED_FOUND)
        self.assertIsNotNone(result.broker_order)

        # Crucial assertion: ONLY ONE POST request was ever sent (zero duplicate retries!)
        limit_posts = [
            req
            for req in svc.offline_broker.request_log
            if req["method"] == "POST" and req["path"] == "/api/v0/equity/orders/limit"
        ]
        self.assertEqual(len(limit_posts), 1)

    def test_timeout_after_market_submission_reconciles_via_history_without_duplicate(self) -> None:
        svc = self._make_service()
        self.addCleanup(svc.close)
        assert svc.offline_broker is not None

        svc.offline_broker.inject_fault(
            "POST",
            "/api/v0/equity/orders/market",
            {"type": "timeout_after_accept"},
        )

        result = svc.submit_order(
            ticker="VUAGl_EQ",
            side="BUY",
            order_type="MARKET",
            quantity="2",
            correlation_id="corr-mkt-timeout",
        )

        self.assertTrue(result.ambiguous_outcome_occurred)
        self.assertTrue(result.duplicate_prevented)
        self.assertEqual(result.journal_record.state, OrderJournalState.RECONCILED_FOUND)
        assert result.broker_order is not None
        self.assertEqual(result.broker_order.status, "FILLED")

        mkt_posts = [
            req
            for req in svc.offline_broker.request_log
            if req["method"] == "POST" and req["path"] == "/api/v0/equity/orders/market"
        ]
        self.assertEqual(len(mkt_posts), 1)

    def test_timeout_before_accept_marks_not_found_without_automatic_retry(self) -> None:
        svc = self._make_service()
        self.addCleanup(svc.close)
        assert svc.offline_broker is not None

        svc.offline_broker.inject_fault(
            "POST",
            "/api/v0/equity/orders/limit",
            {"type": "timeout_before_accept"},
        )

        result = svc.submit_order(
            ticker="VWRPl_EQ",
            side="BUY",
            order_type="LIMIT",
            quantity="2",
            limit_price="99.00",
            correlation_id="corr-timeout-absent",
        )

        self.assertTrue(result.ambiguous_outcome_occurred)
        self.assertTrue(result.reconciled)
        self.assertFalse(result.duplicate_prevented)
        self.assertIsNone(result.broker_order)
        self.assertEqual(result.journal_record.state, OrderJournalState.RECONCILED_NOT_FOUND)

        limit_posts = [
            req
            for req in svc.offline_broker.request_log
            if req["method"] == "POST" and req["path"] == "/api/v0/equity/orders/limit"
        ]
        self.assertEqual(len(limit_posts), 1)

    def test_http_503_on_order_post_triggers_reconciliation_not_retry(self) -> None:
        svc = self._make_service()
        self.addCleanup(svc.close)
        assert svc.offline_broker is not None

        svc.offline_broker.inject_fault(
            "POST",
            "/api/v0/equity/orders/limit",
            {"type": "http_status", "status_code": 503, "body": "Service Unavailable"},
        )
        result = svc.submit_order(
            ticker="VWRPl_EQ",
            side="BUY",
            order_type="LIMIT",
            quantity="1",
            limit_price="98.00",
            correlation_id="corr-503",
        )
        self.assertEqual(result.journal_record.state, OrderJournalState.RECONCILED_NOT_FOUND)

    def test_stale_quote_blocks_order_before_http_dispatch(self) -> None:
        svc = self._make_service()
        self.addCleanup(svc.close)
        assert svc.offline_broker is not None

        svc.quote_provider.mark_stale("AZNl_EQ", age_seconds=300)
        with self.assertRaises(StaleDataError):
            svc.submit_order(
                ticker="AZNl_EQ",
                side="BUY",
                order_type="MARKET",
                quantity="1",
            )
        posts = [req for req in svc.offline_broker.request_log if req["method"] == "POST"]
        self.assertEqual(posts, [])

    def test_broker_400_marks_journal_rejected_and_ambiguous_cancel_reconciles(self) -> None:
        svc = self._make_service()
        self.addCleanup(svc.close)
        assert svc.offline_broker is not None

        svc.offline_broker.inject_fault(
            "POST",
            "/api/v0/equity/orders/limit",
            {"type": "http_status", "status_code": 400, "body": "Invalid price tick"},
        )
        with self.assertRaises(BrokerAPIError):
            svc.submit_order(
                ticker="VWRPl_EQ",
                side="BUY",
                order_type="LIMIT",
                quantity="1",
                limit_price="99.00",
                correlation_id="corr-400",
            )
        records = svc.journal.list_orders()
        self.assertEqual(records[-1].state, OrderJournalState.REJECTED)

        # Ambiguous cancel on existing order 700001 where broker actually cancelled it
        svc.offline_broker.inject_fault(
            "DELETE",
            "/api/v0/equity/orders/700001",
            {"type": "timeout_after_accept"},
        )
        cancel_res = svc.cancel_order(700001, correlation_id="corr-cancel-amb")
        self.assertTrue(cancel_res.cancelled)
        self.assertTrue(cancel_res.reconciled_after_ambiguity)


if __name__ == "__main__":
    unittest.main()
