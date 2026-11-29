"""Phase 3 tests: Order intent mapping, pre-trade rejections, OMS lifecycle, and reconciliation."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from saxo_engine.adapters.storage import SQLiteStateStore
from saxo_engine.config import EngineConfig
from saxo_engine.domain.exceptions import (
    AmbiguousExecutionError,
    OrderValidationError,
    StaleMarketDataError,
)
from saxo_engine.domain.models import (
    AssetType,
    InstrumentKey,
    OrderDuration,
    OrderIntent,
    OrderSide,
    OrderStatus,
    OrderType,
)
from saxo_engine.domain.money import ManualClock
from saxo_engine.engine import SaxoTradingEngine

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = PROJECT_ROOT / "configs" / "sim_config.json"


class TestPhase3OmsAndReconciliation(unittest.TestCase):
    def _setup_engine(self) -> tuple:
        clock = ManualClock(datetime(2026, 11, 28, 9, 0, 0, tzinfo=timezone.utc))
        engine = SaxoTradingEngine(config=EngineConfig.from_file(CONFIG_PATH), clock=clock)
        engine.reference_data.discover_client_and_accounts()
        engine.reference_data.discover_instruments()
        engine.streaming.connect()
        engine.streaming.subscribe("sub-fx-gbpusd", InstrumentKey(31, AssetType.FX_SPOT))
        engine.streaming.subscribe("sub-fx-eurgbp", InstrumentKey(21, AssetType.FX_SPOT))
        engine.streaming.subscribe("sub-eq-azn", InstrumentKey(211, AssetType.STOCK))
        engine.streaming.subscribe("sub-eq-shel", InstrumentKey(212, AssetType.STOCK))
        return engine, clock

    def test_supported_equity_and_fx_orders_and_cancel_lifecycle(self) -> None:
        engine, _ = self._setup_engine()

        eq_order = engine.oms.submit_order(
            OrderIntent(
                account_key="ACC_MULTI_GBP_01",
                instrument_key=InstrumentKey(211, AssetType.STOCK),
                side=OrderSide.BUY,
                quantity=Decimal("50"),
                order_type=OrderType.MARKET,
                external_reference="ORD-EQ-001",
            )
        )
        self.assertEqual(eq_order.status, OrderStatus.FILLED)
        self.assertEqual(eq_order.average_fill_price, Decimal("118.50"))
        self.assertEqual(eq_order.mapped_payload["AssetType"], "Stock")  # type: ignore[index]

        fx_order = engine.oms.submit_order(
            OrderIntent(
                account_key="ACC_MULTI_GBP_01",
                instrument_key=InstrumentKey(31, AssetType.FX_SPOT),
                side=OrderSide.BUY,
                quantity=Decimal("10000"),
                order_type=OrderType.MARKET,
                external_reference="ORD-FX-001",
            )
        )
        self.assertEqual(fx_order.status, OrderStatus.FILLED)
        self.assertEqual(fx_order.average_fill_price, Decimal("1.27400"))

        # Resting limit order -> WORKING -> CANCELLED
        lim_order = engine.oms.submit_order(
            OrderIntent(
                account_key="ACC_MULTI_GBP_01",
                instrument_key=InstrumentKey(212, AssetType.STOCK),
                side=OrderSide.BUY,
                quantity=Decimal("100"),
                order_type=OrderType.LIMIT,
                limit_price=Decimal("26.50"),
                duration=OrderDuration.GOOD_TILL_CANCEL,
                external_reference="ORD-LIM-001",
            )
        )
        self.assertEqual(lim_order.status, OrderStatus.WORKING)
        cancelled = engine.oms.cancel_order("ORD-LIM-001")
        self.assertEqual(cancelled.status, OrderStatus.CANCELLED)

        recon = engine.oms.reconcile_account("ACC_MULTI_GBP_01")
        self.assertTrue(recon.is_clean)
        self.assertEqual(recon.orders_checked, 3)

    def test_unsupported_asset_account_and_parameter_combinations_fail_before_sending(self) -> None:
        engine, _ = self._setup_engine()

        # 1. FX order on Cash-Equity-only account
        with self.assertRaises(OrderValidationError):
            engine.oms.submit_order(
                OrderIntent(
                    account_key="ACC_EQUITY_CASH_02",
                    instrument_key=InstrumentKey(31, AssetType.FX_SPOT),
                    side=OrderSide.BUY,
                    quantity=Decimal("10000"),
                    order_type=OrderType.MARKET,
                    external_reference="REJ-FX-ON-CASH",
                )
            )

        # 2. Disabled SIM asset class (StockOption)
        with self.assertRaises(OrderValidationError):
            engine.oms.submit_order(
                OrderIntent(
                    account_key="ACC_MULTI_GBP_01",
                    instrument_key=InstrumentKey(9901, AssetType.STOCK_OPTION),
                    side=OrderSide.BUY,
                    quantity=Decimal("1"),
                    order_type=OrderType.LIMIT,
                    limit_price=Decimal("1.50"),
                    external_reference="REJ-OPT",
                )
            )

        # 3. Inactive account
        with self.assertRaises(OrderValidationError):
            engine.oms.submit_order(
                OrderIntent(
                    account_key="ACC_INACTIVE_03",
                    instrument_key=InstrumentKey(211, AssetType.STOCK),
                    side=OrderSide.BUY,
                    quantity=Decimal("10"),
                    order_type=OrderType.MARKET,
                    external_reference="REJ-INACTIVE",
                )
            )

        # 4. Invalid tick size (AZN tick_size is 0.05; 118.43 is invalid)
        with self.assertRaises(OrderValidationError):
            engine.oms.submit_order(
                OrderIntent(
                    account_key="ACC_MULTI_GBP_01",
                    instrument_key=InstrumentKey(211, AssetType.STOCK),
                    side=OrderSide.BUY,
                    quantity=Decimal("10"),
                    order_type=OrderType.LIMIT,
                    limit_price=Decimal("118.43"),
                    external_reference="REJ-TICK",
                )
            )

        # 5. Invalid FX lot size (GBPUSD min_trade_size/lot_size is 1000; 500 is invalid)
        with self.assertRaises(OrderValidationError):
            engine.oms.submit_order(
                OrderIntent(
                    account_key="ACC_MULTI_GBP_01",
                    instrument_key=InstrumentKey(31, AssetType.FX_SPOT),
                    side=OrderSide.BUY,
                    quantity=Decimal("500"),
                    order_type=OrderType.MARKET,
                    external_reference="REJ-LOT",
                )
            )

        # 6. Exceeds single-order notional limit (£250,000)
        with self.assertRaises(OrderValidationError):
            engine.oms.submit_order(
                OrderIntent(
                    account_key="ACC_MULTI_GBP_01",
                    instrument_key=InstrumentKey(211, AssetType.STOCK),
                    side=OrderSide.BUY,
                    quantity=Decimal("3000"),
                    order_type=OrderType.MARKET,
                    external_reference="REJ-LIMIT",
                )
            )

        # Verify ZERO orders ever reached the broker across all 3 accounts!
        for acc in ("ACC_MULTI_GBP_01", "ACC_EQUITY_CASH_02", "ACC_INACTIVE_03"):
            self.assertEqual(engine.rest_adapter.get_all_orders(acc, correlation_id="chk"), [])

    def test_stale_market_data_rejected_before_sending(self) -> None:
        engine, clock = self._setup_engine()
        # Advance clock past max_quote_age_seconds (30s)
        clock.advance_seconds(45)

        with self.assertRaises(StaleMarketDataError):
            engine.oms.submit_order(
                OrderIntent(
                    account_key="ACC_MULTI_GBP_01",
                    instrument_key=InstrumentKey(31, AssetType.FX_SPOT),
                    side=OrderSide.BUY,
                    quantity=Decimal("10000"),
                    order_type=OrderType.MARKET,
                    external_reference="REJ-STALE",
                )
            )
        self.assertEqual(engine.rest_adapter.get_all_orders("ACC_MULTI_GBP_01", correlation_id="chk"), [])

    def test_ambiguous_timeout_blocks_blind_retry_until_reconciled(self) -> None:
        engine, _ = self._setup_engine()
        ref = "AMBIG-EURGBP-001"
        engine.rest_adapter.inject_ambiguous_timeout(ref, execute_on_broker=True)

        intent = OrderIntent(
            account_key="ACC_MULTI_GBP_01",
            instrument_key=InstrumentKey(21, AssetType.FX_SPOT),
            side=OrderSide.SELL,
            quantity=Decimal("10000"),
            order_type=OrderType.MARKET,
            external_reference=ref,
        )

        # Submission fails ambiguously after broker fill
        with self.assertRaises(AmbiguousExecutionError):
            engine.oms.submit_order(intent)

        stored = engine.store.get_order_by_external_ref(ref)
        assert stored is not None
        self.assertEqual(stored.status, OrderStatus.AMBIGUOUS_PENDING_RECON)
        self.assertTrue(stored.requires_reconciliation)

        # Blind retry MUST be blocked before reconciliation
        with self.assertRaises(AmbiguousExecutionError):
            engine.oms.submit_order(intent)

        # Reconcile discovers broker fill and resolves cleanly without duplicate execution
        recon = engine.oms.reconcile_account("ACC_MULTI_GBP_01")
        self.assertTrue(recon.is_clean)
        self.assertEqual(recon.ambiguous_orders_resolved, 1)

        resolved = engine.store.get_order_by_external_ref(ref)
        assert resolved is not None
        self.assertEqual(resolved.status, OrderStatus.FILLED)
        self.assertFalse(resolved.requires_reconciliation)
        self.assertEqual(len(engine.oms.list_fills("ACC_MULTI_GBP_01")), 1)
        self.assertEqual(len(engine.rest_adapter.get_all_orders("ACC_MULTI_GBP_01", correlation_id="chk")), 1)

    def test_position_drift_detected_by_reconciliation(self) -> None:
        engine, _ = self._setup_engine()
        azn = InstrumentKey(211, AssetType.STOCK)
        engine.oms.submit_order(
            OrderIntent(
                account_key="ACC_MULTI_GBP_01",
                instrument_key=azn,
                side=OrderSide.BUY,
                quantity=Decimal("20"),
                order_type=OrderType.MARKET,
                external_reference="ORD-DRIFT-BASE",
            )
        )
        # Inject an unrecorded broker-side fill (+5 shares)
        engine.rest_adapter.inject_position_drift_for_test("ACC_MULTI_GBP_01", azn, Decimal("5"))

        recon = engine.oms.reconcile_account("ACC_MULTI_GBP_01")
        self.assertFalse(recon.is_clean)
        categories = [i.category for i in recon.issues]
        self.assertIn("POSITION_QUANTITY_DRIFT", categories)

    def test_sqlite_state_store_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "oms.sqlite3"
            store = SQLiteStateStore(db_path)
            clock = ManualClock(datetime(2026, 11, 28, 9, 0, 0, tzinfo=timezone.utc))
            engine = SaxoTradingEngine(
                config=EngineConfig.from_file(CONFIG_PATH), clock=clock, store=store
            )
            engine.streaming.connect()
            engine.streaming.subscribe("sub-fx-gbpusd", InstrumentKey(31, AssetType.FX_SPOT))
            engine.oms.submit_order(
                OrderIntent(
                    account_key="ACC_MULTI_GBP_01",
                    instrument_key=InstrumentKey(31, AssetType.FX_SPOT),
                    side=OrderSide.BUY,
                    quantity=Decimal("5000"),
                    order_type=OrderType.MARKET,
                    external_reference="SQLITE-ORD-001",
                )
            )

            # Re-open from disk and confirm persistence
            reopened = SQLiteStateStore(db_path)
            loaded = reopened.get_order_by_external_ref("SQLITE-ORD-001")
            assert loaded is not None
            self.assertEqual(loaded.status, OrderStatus.FILLED)
            self.assertEqual(loaded.filled_quantity, Decimal("5000"))
            self.assertEqual(len(reopened.list_fills("ACC_MULTI_GBP_01")), 1)


if __name__ == "__main__":
    unittest.main()
