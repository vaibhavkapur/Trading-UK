"""Phase 3 tests: idempotency, capability/credential/staleness gates, UNKNOWN recovery, circuit breakers, audit."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import unittest

from uk_broker_gateway.adapters.storage import redact_secrets
from uk_broker_gateway.application import UnifiedBrokerGateway
from uk_broker_gateway.clock import ManualClock
from uk_broker_gateway.domain import (
    AccountType,
    AmbiguousOrderError,
    BrokerId,
    CapabilityNotSupportedError,
    CircuitBreakerOpenError,
    CredentialStaleError,
    ExplicitRoutingRequiredError,
    IdempotencyConflictError,
    MarketDataStaleError,
    OrderIntent,
    OrderSide,
    OrderState,
    OrderType,
    PreTradeRiskError,
    ProductClass,
    TimeInForce,
)
from uk_broker_gateway.ports import FaultType


class TestPhase3ReliabilityAndControls(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = ManualClock(datetime(2026, 11, 28, 10, 0, 0, tzinfo=timezone.utc))
        cfg_path = Path(__file__).resolve().parents[1] / "configs" / "offline_gateway.json"
        self.gw = UnifiedBrokerGateway.from_config_file(
            cfg_path,
            clock=self.clock,
            sqlite_path_override=":memory:",
        )

    def tearDown(self) -> None:
        self.gw.close()

    def test_idempotent_replay_never_creates_two_orders(self) -> None:
        intent = OrderIntent(
            client_id="desk-1",
            idempotency_key="idem-001",
            target_broker=BrokerId.IBKR,
            canonical_symbol="SHEL.L",
            expected_product_class=ProductClass.CASH_EQUITY,
            side=OrderSide.BUY,
            quantity=Decimal("100"),
            order_type=OrderType.LIMIT,
            limit_price=Decimal("2650.00"),
        )
        first = self.gw.submit_order(intent)
        second = self.gw.submit_order(intent)

        self.assertFalse(first.replayed)
        self.assertTrue(second.replayed)
        self.assertEqual(first.order.order_id, second.order.order_id)
        self.assertEqual(first.order.broker_order_id, second.order.broker_order_id)
        self.assertEqual(len(self.gw.list_orders(broker=BrokerId.IBKR)), 1)
        self.assertEqual(len(self.gw.adapters[BrokerId.IBKR].fetch_fills()), 1)

        # Reusing the same idempotency key with different quantity MUST fail closed
        conflicting = OrderIntent(
            client_id="desk-1",
            idempotency_key="idem-001",
            target_broker=BrokerId.IBKR,
            canonical_symbol="SHEL.L",
            expected_product_class=ProductClass.CASH_EQUITY,
            side=OrderSide.BUY,
            quantity=Decimal("200"),
            order_type=OrderType.LIMIT,
            limit_price=Decimal("2650.00"),
        )
        with self.assertRaises(IdempotencyConflictError):
            self.gw.submit_order(conflicting)

    def test_explicit_routing_and_capability_validation_fail_closed(self) -> None:
        # Missing target_broker fails closed
        with self.assertRaises(ExplicitRoutingRequiredError):
            self.gw.submit_order(
                OrderIntent(
                    client_id="desk-1",
                    idempotency_key="no-broker-1",
                    target_broker=None,
                    canonical_symbol="SHEL.L",
                    side=OrderSide.BUY,
                    quantity=Decimal("10"),
                    order_type=OrderType.MARKET,
                )
            )

        # Trading 212 does not allow short selling
        with self.assertRaises(CapabilityNotSupportedError):
            self.gw.submit_order(
                OrderIntent(
                    client_id="desk-1",
                    idempotency_key="t212-short-1",
                    target_broker=BrokerId.TRADING212,
                    canonical_symbol="SHEL.L",
                    side=OrderSide.SELL,
                    quantity=Decimal("10"),
                    order_type=OrderType.MARKET,
                    short_sale=True,
                )
            )

        # IG does not support CASH_EQUITY
        with self.assertRaises(CapabilityNotSupportedError):
            self.gw.submit_order(
                OrderIntent(
                    client_id="desk-1",
                    idempotency_key="ig-cash-1",
                    target_broker=BrokerId.IG,
                    canonical_symbol="SHEL.L",
                    side=OrderSide.BUY,
                    quantity=Decimal("10"),
                    order_type=OrderType.MARKET,
                )
            )

        # Product class mismatch fails closed (requesting CASH_EQUITY on SHEL.CFD)
        with self.assertRaises(CapabilityNotSupportedError):
            self.gw.submit_order(
                OrderIntent(
                    client_id="desk-1",
                    idempotency_key="pc-mismatch-1",
                    target_broker=BrokerId.IG,
                    canonical_symbol="SHEL.CFD",
                    expected_product_class=ProductClass.CASH_EQUITY,
                    side=OrderSide.BUY,
                    quantity=Decimal("10"),
                    order_type=OrderType.MARKET,
                )
            )

        # OANDA rejects equity & unsupported DAY TIF
        with self.assertRaises(CapabilityNotSupportedError):
            self.gw.submit_order(
                OrderIntent(
                    client_id="desk-1",
                    idempotency_key="oanda-day-1",
                    target_broker=BrokerId.OANDA,
                    canonical_symbol="GBP_USD",
                    side=OrderSide.BUY,
                    quantity=Decimal("1000"),
                    order_type=OrderType.MARKET,
                    time_in_force=TimeInForce.DAY,
                )
            )

        # IBKR rejects guaranteed stop & shorting on CASH account
        with self.assertRaises(CapabilityNotSupportedError):
            self.gw.submit_order(
                OrderIntent(
                    client_id="desk-1",
                    idempotency_key="ibkr-cash-short",
                    target_broker=BrokerId.IBKR,
                    account_type=AccountType.CASH,
                    canonical_symbol="SHEL.L",
                    side=OrderSide.SELL,
                    quantity=Decimal("10"),
                    order_type=OrderType.MARKET,
                    short_sale=True,
                )
            )

    def test_stale_credentials_and_stale_quotes_and_risk_limits_fail_closed(self) -> None:
        # Stale quote (VOD.L is DELAYED_15M and 45s old in fixtures)
        with self.assertRaises(MarketDataStaleError):
            self.gw.submit_order(
                OrderIntent(
                    client_id="desk-1",
                    idempotency_key="stale-vod",
                    target_broker=BrokerId.IBKR,
                    canonical_symbol="VOD.L",
                    side=OrderSide.BUY,
                    quantity=Decimal("100"),
                    order_type=OrderType.MARKET,
                )
            )

        # Injected unentitled quote
        self.gw.inject_fault(BrokerId.TRADING212, FaultType.UNENTITLED_QUOTE, symbol="SHEL.L")
        with self.assertRaises(MarketDataStaleError):
            self.gw.submit_order(
                OrderIntent(
                    client_id="desk-1",
                    idempotency_key="unentitled-shel",
                    target_broker=BrokerId.TRADING212,
                    canonical_symbol="SHEL.L",
                    side=OrderSide.BUY,
                    quantity=Decimal("10"),
                    order_type=OrderType.MARKET,
                )
            )
        self.gw.clear_faults(BrokerId.TRADING212)

        # Expired credentials fail closed
        self.gw.inject_fault(BrokerId.SAXO, FaultType.STALE_CREDENTIAL)
        with self.assertRaises(CredentialStaleError):
            self.gw.submit_order(
                OrderIntent(
                    client_id="desk-1",
                    idempotency_key="expired-saxo",
                    target_broker=BrokerId.SAXO,
                    canonical_symbol="SHEL.L",
                    side=OrderSide.BUY,
                    quantity=Decimal("10"),
                    order_type=OrderType.MARKET,
                )
            )
        self.gw.clear_faults(BrokerId.SAXO)

        # Off-tick limit price fails closed
        with self.assertRaises(PreTradeRiskError):
            self.gw.submit_order(
                OrderIntent(
                    client_id="desk-1",
                    idempotency_key="off-tick",
                    target_broker=BrokerId.IBKR,
                    canonical_symbol="SHEL.L",
                    side=OrderSide.BUY,
                    quantity=Decimal("10"),
                    order_type=OrderType.LIMIT,
                    limit_price=Decimal("2650.25"),  # tick_size is 0.50
                )
            )

        # Price collar breach fails closed
        with self.assertRaises(PreTradeRiskError):
            self.gw.submit_order(
                OrderIntent(
                    client_id="desk-1",
                    idempotency_key="collar-breach",
                    target_broker=BrokerId.IBKR,
                    canonical_symbol="SHEL.L",
                    side=OrderSide.BUY,
                    quantity=Decimal("10"),
                    order_type=OrderType.LIMIT,
                    limit_price=Decimal("4000.00"),
                )
            )

        # Notional limit breach (> £50,000) fails closed
        with self.assertRaises(PreTradeRiskError):
            self.gw.submit_order(
                OrderIntent(
                    client_id="desk-1",
                    idempotency_key="notional-breach",
                    target_broker=BrokerId.IBKR,
                    canonical_symbol="AZN.L",
                    side=OrderSide.BUY,
                    quantity=Decimal("1000"),  # ~£118,420 > £50,000
                    order_type=OrderType.MARKET,
                )
            )

    def test_ambiguous_drop_after_accept_stays_unknown_until_reconciled_no_failover(self) -> None:
        self.gw.inject_fault(BrokerId.IBKR, FaultType.DROP_AFTER_ACCEPT, count=1)
        self.gw.inject_fault(BrokerId.IBKR, FaultType.DUPLICATE_FILL_EVENT, count=1)

        intent = OrderIntent(
            client_id="desk-1",
            idempotency_key="ambig-drop-1",
            target_broker=BrokerId.IBKR,
            canonical_symbol="SHEL.L",
            side=OrderSide.BUY,
            quantity=Decimal("50"),
            order_type=OrderType.MARKET,
        )
        res = self.gw.submit_order(intent)
        self.assertEqual(res.order.state, OrderState.UNKNOWN)
        self.assertIsNone(res.order.broker_order_id)

        # Ensure NO cross-broker failover happened on any other broker
        for other in [BrokerId.TRADING212, BrokerId.IG, BrokerId.SAXO, BrokerId.OANDA]:
            self.assertEqual(len(self.gw.adapters[other].fetch_fills()), 0)

        # Replaying or cancelling while UNKNOWN MUST fail closed
        with self.assertRaises(AmbiguousOrderError):
            self.gw.submit_order(intent)
        with self.assertRaises(AmbiguousOrderError):
            self.gw.cancel_order(res.order.order_id)

        # Reconciliation resolves UNKNOWN -> FILLED and suppresses duplicate fill
        report = self.gw.reconcile(broker=BrokerId.IBKR)
        self.assertEqual(report.status, "MATCHED")
        self.assertEqual(report.unknown_orders_resolved, 1)
        self.assertEqual(report.unknown_orders_remaining, 0)
        self.assertEqual(report.fills_ingested, 1)
        self.assertGreaterEqual(report.duplicate_fills_suppressed, 1)

        resolved = self.gw.get_order(res.order.order_id)
        self.assertEqual(resolved.state, OrderState.FILLED)
        self.assertIsNotNone(resolved.broker_order_id)

        # Replay AFTER reconciliation returns the resolved order idempotently
        replayed = self.gw.submit_order(intent)
        self.assertTrue(replayed.replayed)
        self.assertEqual(replayed.order.state, OrderState.FILLED)

    def test_ambiguous_timeout_before_accept_resolves_to_rejected(self) -> None:
        self.gw.inject_fault(BrokerId.SAXO, FaultType.TIMEOUT_BEFORE_ACCEPT, count=1)
        intent = OrderIntent(
            client_id="desk-1",
            idempotency_key="ambig-timeout-1",
            target_broker=BrokerId.SAXO,
            canonical_symbol="SHEL.L",
            side=OrderSide.BUY,
            quantity=Decimal("20"),
            order_type=OrderType.MARKET,
        )
        res = self.gw.submit_order(intent)
        self.assertEqual(res.order.state, OrderState.UNKNOWN)

        report = self.gw.reconcile(broker=BrokerId.SAXO)
        self.assertEqual(report.status, "MATCHED")
        self.assertEqual(report.unknown_orders_resolved, 1)
        resolved = self.gw.get_order(res.order.order_id)
        self.assertEqual(resolved.state, OrderState.REJECTED)

    def test_per_broker_circuit_breaker_opens_and_recovers_without_failover(self) -> None:
        # failure_threshold is 2 in offline_gateway.json
        self.gw.inject_fault(BrokerId.IG, FaultType.HTTP_503, count=2)
        for idx in (1, 2):
            res = self.gw.submit_order(
                OrderIntent(
                    client_id="desk-1",
                    idempotency_key=f"ig-503-{idx}",
                    target_broker=BrokerId.IG,
                    canonical_symbol="UK100.CFD",
                    side=OrderSide.BUY,
                    quantity=Decimal("0.5"),
                    order_type=OrderType.MARKET,
                )
            )
            self.assertEqual(res.order.state, OrderState.REJECTED)

        # 3rd submission to IG is blocked immediately by OPEN circuit breaker
        with self.assertRaises(CircuitBreakerOpenError):
            self.gw.submit_order(
                OrderIntent(
                    client_id="desk-1",
                    idempotency_key="ig-503-3",
                    target_broker=BrokerId.IG,
                    canonical_symbol="UK100.CFD",
                    side=OrderSide.BUY,
                    quantity=Decimal("0.5"),
                    order_type=OrderType.MARKET,
                )
            )

        # Other brokers (e.g. OANDA) remain completely unaffected
        oanda_res = self.gw.submit_order(
            OrderIntent(
                client_id="desk-1",
                idempotency_key="oanda-ok-1",
                target_broker=BrokerId.OANDA,
                canonical_symbol="GBP_USD",
                side=OrderSide.BUY,
                quantity=Decimal("1000"),
                order_type=OrderType.MARKET,
                time_in_force=TimeInForce.FOK,
            )
        )
        self.assertEqual(oanda_res.order.state, OrderState.FILLED)

        # Advance clock past recovery_timeout_seconds (30s) -> HALF_OPEN probe succeeds -> CLOSED
        self.clock.advance(31)
        self.assertEqual(self.gw.circuit_breakers.snapshot(BrokerId.IG)["state"], "HALF_OPEN")
        recovered = self.gw.submit_order(
            OrderIntent(
                client_id="desk-1",
                idempotency_key="ig-probe-1",
                target_broker=BrokerId.IG,
                canonical_symbol="UK100.CFD",
                side=OrderSide.BUY,
                quantity=Decimal("0.5"),
                order_type=OrderType.MARKET,
            )
        )
        self.assertEqual(recovered.order.state, OrderState.FILLED)
        self.assertEqual(self.gw.circuit_breakers.snapshot(BrokerId.IG)["state"], "CLOSED")

    def test_partial_fill_cancel_and_portfolio_separation_and_secret_redaction(self) -> None:
        self.gw.inject_fault(BrokerId.IBKR, FaultType.PARTIAL_FILL_ONLY, count=1)
        partial = self.gw.submit_order(
            OrderIntent(
                client_id="desk-1",
                idempotency_key="partial-1",
                target_broker=BrokerId.IBKR,
                canonical_symbol="SHEL.L",
                side=OrderSide.BUY,
                quantity=Decimal("100"),
                order_type=OrderType.LIMIT,
                limit_price=Decimal("2650.00"),
            )
        )
        self.assertEqual(partial.order.state, OrderState.PARTIALLY_FILLED)
        self.assertEqual(partial.order.filled_quantity, Decimal("50"))

        cancelled = self.gw.cancel_order(partial.order.order_id)
        self.assertEqual(cancelled.state, OrderState.CANCELLED)

        # Also place an IG CFD trade and verify portfolio separates CASH_EQUITY vs CFD
        self.gw.submit_order(
            OrderIntent(
                client_id="desk-1",
                idempotency_key="cfd-sep-1",
                target_broker=BrokerId.IG,
                canonical_symbol="SHEL.CFD",
                side=OrderSide.BUY,
                quantity=Decimal("50"),
                order_type=OrderType.MARKET,
            )
        )
        port = self.gw.get_portfolio()
        self.assertEqual(port["exposure_by_product_class"]["CASH_EQUITY"]["position_count"], 1)
        self.assertEqual(port["exposure_by_product_class"]["CFD"]["position_count"], 1)
        self.assertEqual(port["exposure_by_product_class"]["CASH_EQUITY"]["margin_required_gbp"], "0.00")
        self.assertGreater(Decimal(port["exposure_by_product_class"]["CFD"]["margin_required_gbp"]), Decimal("0"))

        # Audit redaction check
        sanitized = redact_secrets({"api_key": "super-secret", "nested": {"access_token": "abc"}, "ok": "val"})
        self.assertEqual(sanitized["api_key"], "***REDACTED***")
        self.assertEqual(sanitized["nested"]["access_token"], "***REDACTED***")
        self.assertEqual(sanitized["ok"], "val")


if __name__ == "__main__":
    unittest.main()
