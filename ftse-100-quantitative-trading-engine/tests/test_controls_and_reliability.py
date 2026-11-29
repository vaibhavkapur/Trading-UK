"""Tests for pre-trade risk controls, stale-data checks, secret redaction, and retry reconciliation."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import unittest

from ftse_quant.config import RiskControlConfig, redact_mapping
from ftse_quant.data.store import PointInTimeStore
from ftse_quant.data.synthetic import generate_synthetic_ftse_dataset
from ftse_quant.models import CostBreakdown, Fill, Order, OrderReason, OrderStatus, Side
from ftse_quant.portfolio.controls import ExecutionReconciler, RiskControlEngine


class TestControlsAndReliability(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.dataset = generate_synthetic_ftse_dataset(seed=42)
        cls.store = PointInTimeStore.from_dataset(cls.dataset)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.store.close()

    def test_stale_data_guard_detects_stale_and_missing_tickers(self) -> None:
        engine = RiskControlEngine(RiskControlConfig(max_stale_calendar_days=5))
        # SYN_CARL delisted in May 2022; checking on 2023-08-01 must flag it stale
        violations = engine.validate_freshness(
            self.store,
            tickers=["SYN_ASTR", "SYN_CARL", "UNKNOWN_TICKER"],
            evaluation_date=date(2023, 8, 1),
        )
        flagged = {v.ticker for v in violations}
        self.assertNotIn("SYN_ASTR", flagged)
        self.assertIn("SYN_CARL", flagged)
        self.assertIn("UNKNOWN_TICKER", flagged)

    def test_explicit_pretrade_limits_reject_violations(self) -> None:
        controls = RiskControlEngine(
            RiskControlConfig(
                max_single_order_notional_gbp=Decimal("50000.00"),
                max_single_position_weight=Decimal("0.20"),
                max_daily_turnover=Decimal("0.50"),
                allow_shorting=False,
            )
        )
        nav = Decimal("100000.00")
        positions = {"SYN_ASTR": 100}

        orders = [
            # 1. Short sell violation (selling 200 when holding 100)
            Order("o1", "c1", "SYN_ASTR", Side.SELL, 200, date(2024, 1, 2), date(2024, 1, 3), Decimal("50"), OrderReason.REBALANCE, Decimal("10000")),
            # 2. Max single order notional violation (60,000 > 50,000)
            Order("o2", "c1", "SYN_SHLL", Side.BUY, 3000, date(2024, 1, 2), date(2024, 1, 3), Decimal("20"), OrderReason.REBALANCE, Decimal("60000")),
            # 3. Max position weight violation (25,000 / 100,000 = 25% > 20%)
            Order("o3", "c1", "SYN_HSBK", Side.BUY, 5000, date(2024, 1, 2), date(2024, 1, 3), Decimal("5"), OrderReason.REBALANCE, Decimal("25000")),
            # 4. Valid order (15,000 -> 15% weight)
            Order("o4", "c1", "SYN_UNLV", Side.BUY, 300, date(2024, 1, 2), date(2024, 1, 3), Decimal("50"), OrderReason.REBALANCE, Decimal("15000")),
        ]

        approved, violations = controls.validate_orders(orders, positions, nav)
        self.assertEqual([o.client_order_id for o in approved], ["o4"])
        rules = {v.rule_name for v in violations}
        self.assertEqual(rules, {"NO_SHORTING_LIMIT", "MAX_ORDER_NOTIONAL", "MAX_POSITION_WEIGHT"})

    def test_ambiguous_retry_requires_reconciliation_and_blocks_duplicate_fill(self) -> None:
        reconciler = ExecutionReconciler(require_reconciliation=True)
        order = Order(
            client_order_id="ord-timeout-001",
            correlation_id="corr-timeout",
            ticker="SYN_ASTR",
            side=Side.BUY,
            quantity=100,
            signal_date=date(2024, 1, 2),
            execution_date=date(2024, 1, 3),
            reference_price=Decimal("50.0000"),
            reason=OrderReason.REBALANCE,
            estimated_notional=Decimal("5000.00"),
        )

        # Submit -> times out -> marked ambiguous
        self.assertEqual(reconciler.register_submission(order), OrderStatus.PENDING)
        reconciler.mark_ambiguous(order.client_order_id)

        # Blind retry MUST be blocked pending reconciliation
        self.assertEqual(
            reconciler.register_submission(order), OrderStatus.AMBIGUOUS_PENDING_RECON
        )

        # Case A: Venue ledger contains fill -> duplicate blocked
        venue_fill = Fill(
            fill_id="F-1",
            client_order_id=order.client_order_id,
            correlation_id=order.correlation_id,
            ticker=order.ticker,
            side=order.side,
            quantity=order.quantity,
            execution_date=order.execution_date,
            execution_timestamp_utc="2024-01-03T08:00:00Z",
            reference_open_price=Decimal("50.0000"),
            fill_price=Decimal("50.0250"),
            gross_notional=Decimal("5002.50"),
            costs=CostBreakdown(Decimal("2.50"), Decimal("5.00"), Decimal("25.01"), Decimal("0.00")),
            net_cash_flow=Decimal("-5032.51"),
            reason=OrderReason.REBALANCE,
        )
        res_dup = reconciler.reconcile_before_retry(order, venue_fills=[venue_fill])
        self.assertFalse(res_dup.allow_retry)
        self.assertEqual(res_dup.status, OrderStatus.DUPLICATE_SKIPPED)
        self.assertEqual(res_dup.reconciled_fill, venue_fill)

        # Case B: Separate ambiguous order confirmed NOT filled at venue -> safe retry authorized
        order2 = Order(
            client_order_id="ord-timeout-002",
            correlation_id="corr-timeout-2",
            ticker="SYN_SHLL",
            side=Side.BUY,
            quantity=100,
            signal_date=date(2024, 1, 2),
            execution_date=date(2024, 1, 3),
            reference_price=Decimal("25.0000"),
            reason=OrderReason.REBALANCE,
            estimated_notional=Decimal("2500.00"),
        )
        reconciler.register_submission(order2)
        reconciler.mark_ambiguous(order2.client_order_id)
        res_retry = reconciler.reconcile_before_retry(order2, venue_fills=[venue_fill])
        self.assertTrue(res_retry.allow_retry)
        self.assertEqual(res_retry.status, OrderStatus.PENDING)
        self.assertIsNone(res_retry.reconciled_fill)

    def test_secret_redaction(self) -> None:
        raw = {
            "mode": "offline_simulation",
            "broker_api_key": "super-secret-value",
            "nested": {"access_token": "tok-123", "safe_param": 42},
        }
        cleaned = redact_mapping(raw)
        self.assertEqual(cleaned["broker_api_key"], "***REDACTED***")
        self.assertEqual(cleaned["nested"]["access_token"], "***REDACTED***")
        self.assertEqual(cleaned["nested"]["safe_param"], 42)


if __name__ == "__main__":
    unittest.main()
