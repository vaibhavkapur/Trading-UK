"""Phase 2 tests: streaming, duplicate tx idempotency, heartbeat timeout, disconnect & reconciliation."""

from __future__ import annotations

import asyncio
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from oanda_engine.config import EngineConfig
from oanda_engine.engine import OandaTradingEngine
from oanda_engine.models import OrderIntent
from oanda_engine.transport import FixtureTransport
from oanda_engine.types import OrderStatus, StreamState, parse_rfc3339

ROOT = Path(__file__).resolve().parent.parent


class TestPhase2StreamsAndReconciliation(unittest.TestCase):
    def setUp(self) -> None:
        self.config = EngineConfig.load(ROOT / "configs" / "default_practice.json", base_dir=ROOT)
        self.transport = FixtureTransport(self.config)
        self.engine = OandaTradingEngine(self.config, transport=self.transport)
        self.t0 = parse_rfc3339("2026-06-10T08:00:02.000000000Z")

    def test_duplicate_transaction_ids_do_not_change_balances_or_positions_twice(self) -> None:
        asyncio.run(self.engine.bootstrap(now=self.t0))
        asyncio.run(self.engine.consume_pricing_stream(["GBP_USD", "EUR_GBP"], max_events=4, now=self.t0))

        # transaction_stream.ndjson intentionally delivers tx #102 twice
        stats = asyncio.run(self.engine.consume_transaction_stream(now=self.t0))
        self.assertEqual(stats["applied"], 2)  # tx 101 (MARKET_ORDER) and tx 102 (ORDER_FILL)
        self.assertEqual(stats["duplicates"], 1)  # duplicate tx 102 ignored

        exp = self.engine.exposure_report(now=self.t0)
        self.assertEqual(exp.by_instrument["GBP_USD"].net_units, Decimal("25000"))

        # Inject a closing fill with realised P&L and deliver it twice
        close_tx = {
            "id": "103",
            "time": "2026-06-10T08:00:04.000000000Z",
            "accountID": self.config.account_id,
            "type": "ORDER_FILL",
            "orderID": "101",
            "instrument": "GBP_USD",
            "units": "-10000",
            "price": "1.27850",
            "pl": "33.6332",
            "financing": "0.0000",
            "commission": "0.0000",
            "accountBalance": "50033.6332",
        }
        self.transport.set_transaction_stream_chunks([close_tx, close_tx])
        stats2 = asyncio.run(self.engine.consume_transaction_stream(now=self.t0))
        self.assertEqual(stats2["applied"], 1)
        self.assertEqual(stats2["duplicates"], 1)
        self.assertEqual(self.engine.ledger.balance, Decimal("50033.6332"))
        self.assertEqual(self.engine.ledger.realised_trade_pnl, Decimal("33.6332"))
        exp2 = self.engine.exposure_report(now=self.t0)
        self.assertEqual(exp2.by_instrument["GBP_USD"].net_units, Decimal("15000"))

    def test_stream_disconnect_blocks_orders_until_reconcile_and_fresh_quote(self) -> None:
        asyncio.run(self.engine.bootstrap(now=self.t0))
        self.transport.configure_stream_faults(disconnect_pricing_after=2)
        px_stats = asyncio.run(self.engine.consume_pricing_stream(["GBP_USD", "EUR_GBP"], now=self.t0))
        self.assertEqual(px_stats["disconnected"], 1)
        self.assertEqual(self.engine.streams.pricing_state, StreamState.DISCONNECTED)
        self.assertTrue(self.engine.streams.needs_reconciliation)

        # Attempt order while disconnected -> rejected
        res1 = asyncio.run(
            self.engine.submit_order(
                OrderIntent(instrument="GBP_USD", units=Decimal("5000"), client_order_id="ord-1"),
                now=self.t0,
                reconcile_before_retry=False,
            )
        )
        self.assertEqual(res1.status, OrderStatus.REJECTED)
        self.assertEqual(res1.rejection_code, "STREAM_RECONCILIATION_REQUIRED")

        # Reconcile at t_rec -> still blocked until fresh post-recovery quote arrives
        t_rec = self.t0 + timedelta(seconds=5)
        rep = asyncio.run(self.engine.reconcile_and_recover(now=t_rec))
        self.assertTrue(rep.in_sync)

        res2 = asyncio.run(
            self.engine.submit_order(
                OrderIntent(instrument="GBP_USD", units=Decimal("5000"), client_order_id="ord-2"),
                now=t_rec + timedelta(seconds=1),
                reconcile_before_retry=False,
            )
        )
        self.assertEqual(res2.status, OrderStatus.REJECTED)
        self.assertEqual(res2.rejection_code, "POST_RECOVERY_FRESH_QUOTE_REQUIRED")

        # Publish fresh quote after t_rec -> order succeeds
        fresh_quote = {
            "type": "PRICE",
            "time": "2026-06-10T08:00:08.000000000Z",
            "bids": [{"price": "1.27450", "liquidity": 10000000}],
            "asks": [{"price": "1.27470", "liquidity": 10000000}],
            "closeoutBid": "1.27435",
            "closeoutAsk": "1.27485",
            "status": "tradeable",
            "tradeable": True,
            "instrument": "GBP_USD",
        }
        self.transport.publish_quote(fresh_quote)
        self.engine.ingest_quote(fresh_quote)

        res3 = asyncio.run(
            self.engine.submit_order(
                OrderIntent(instrument="GBP_USD", units=Decimal("5000"), client_order_id="ord-3"),
                now=t_rec + timedelta(seconds=4),
                reconcile_before_retry=False,
            )
        )
        self.assertEqual(res3.status, OrderStatus.FILLED)
        self.assertEqual(res3.filled_units, Decimal("5000"))

    def test_heartbeat_timeout_and_gap_detection_block_orders(self) -> None:
        asyncio.run(self.engine.bootstrap(now=self.t0))
        asyncio.run(self.engine.consume_pricing_stream(["GBP_USD"], max_events=1, now=self.t0))

        # Advance clock beyond heartbeat_timeout_seconds (10s)
        t_late = self.t0 + timedelta(seconds=20)
        res = asyncio.run(
            self.engine.submit_order(
                OrderIntent(instrument="GBP_USD", units=Decimal("1000")),
                now=t_late,
                reconcile_before_retry=False,
            )
        )
        self.assertEqual(res.status, OrderStatus.REJECTED)
        self.assertEqual(res.rejection_code, "STALE_HEARTBEAT")

        # Heartbeat reporting a newer transaction ID than cursor flags a gap
        self.engine.streams.mark_connected(now=self.t0, last_transaction_id="100")
        self.engine.streams.needs_reconciliation = False
        self.engine.streams.ingest_transaction_chunk(
            {"type": "HEARTBEAT", "time": "2026-06-10T08:00:03.000000000Z", "lastTransactionID": "105"}
        )
        self.assertTrue(self.engine.streams.needs_reconciliation)

    def test_reconciliation_discrepancy_keeps_orders_blocked(self) -> None:
        asyncio.run(self.engine.bootstrap(now=self.t0))
        # Mutate broker snapshot balance out-of-band without a corresponding transaction
        self.transport._account_state["balance"] = "49500.0000"  # noqa: SLF001
        self.engine.simulate_disconnect(now=self.t0)

        rep = asyncio.run(self.engine.reconcile_and_recover(now=self.t0 + timedelta(seconds=2)))
        self.assertFalse(rep.in_sync)
        self.assertEqual(rep.balance_diff, Decimal("500.0000"))
        self.assertTrue(self.engine.streams.needs_reconciliation)


if __name__ == "__main__":
    unittest.main()
