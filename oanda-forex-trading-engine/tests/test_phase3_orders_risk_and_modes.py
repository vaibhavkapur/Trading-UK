"""Phase 3 tests: netting vs hedging behaviour, pre-trade risk limits, and retry deduplication."""

from __future__ import annotations

import asyncio
import unittest
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from oanda_engine.config import EngineConfig
from oanda_engine.engine import OandaTradingEngine
from oanda_engine.models import OrderIntent
from oanda_engine.transport import FixtureTransport
from oanda_engine.types import AccountMode, OrderStatus, parse_rfc3339

ROOT = Path(__file__).resolve().parent.parent


class TestPhase3OrdersRiskAndModes(unittest.TestCase):
    def setUp(self) -> None:
        self.t0 = parse_rfc3339("2026-06-10T08:00:02.000000000Z")

    def _boot_engine(self, cfg_name: str) -> tuple[OandaTradingEngine, FixtureTransport]:
        cfg = EngineConfig.load(ROOT / "configs" / cfg_name, base_dir=ROOT)
        transport = FixtureTransport(cfg)
        engine = OandaTradingEngine(cfg, transport=transport)
        asyncio.run(engine.bootstrap(now=self.t0))
        asyncio.run(
            engine.consume_pricing_stream(
                ["GBP_USD", "EUR_GBP", "EUR_USD", "USD_JPY", "GBP_JPY"],
                max_events=5,
                now=self.t0,
            )
        )
        return engine, transport

    def test_netting_mode_scale_in_partial_close_and_flip(self) -> None:
        engine, transport = self._boot_engine("default_practice.json")
        self.assertEqual(engine.config.account_mode, AccountMode.NETTING)

        # Open +10,000 GBP_USD @ 1.27420
        r1 = asyncio.run(
            engine.submit_order(
                OrderIntent(instrument="GBP_USD", units=Decimal("10000"), client_order_id="net-1"),
                now=self.t0,
            )
        )
        self.assertEqual(r1.status, OrderStatus.FILLED)
        self.assertEqual(r1.fill_price, Decimal("1.27420"))

        # Move quote higher and flip position with -15,000 (closes +10k, opens -5k)
        q2 = {
            "type": "PRICE",
            "time": "2026-06-10T08:00:04.000000000Z",
            "bids": [{"price": "1.27920", "liquidity": 10000000}],
            "asks": [{"price": "1.27940", "liquidity": 10000000}],
            "closeoutBid": "1.27905",
            "closeoutAsk": "1.27955",
            "status": "tradeable",
            "tradeable": True,
            "instrument": "GBP_USD",
        }
        transport.publish_quote(q2)
        engine.ingest_quote(q2)

        t1 = self.t0 + timedelta(seconds=2)
        r2 = asyncio.run(
            engine.submit_order(
                OrderIntent(instrument="GBP_USD", units=Decimal("-15000"), client_order_id="net-2"),
                now=t1,
            )
        )
        self.assertEqual(r2.status, OrderStatus.FILLED)
        self.assertGreater(r2.realised_pl_home, Decimal("39.00"))

        exp = engine.exposure_report(now=t1)
        pos = exp.by_instrument["GBP_USD"]
        self.assertEqual(pos.long_units, Decimal("0"))
        self.assertEqual(pos.short_units, Decimal("-5000"))
        self.assertEqual(pos.net_units, Decimal("-5000"))

    def test_hedging_mode_maintains_separate_long_and_short_trades(self) -> None:
        engine, _ = self._boot_engine("hedging_practice.json")
        self.assertEqual(engine.config.account_mode, AccountMode.HEDGING)

        r_long = asyncio.run(
            engine.submit_order(
                OrderIntent(instrument="GBP_USD", units=Decimal("10000"), client_order_id="hdg-long"),
                now=self.t0,
            )
        )
        r_short = asyncio.run(
            engine.submit_order(
                OrderIntent(instrument="GBP_USD", units=Decimal("-6000"), client_order_id="hdg-short"),
                now=self.t0,
            )
        )
        self.assertEqual(r_long.status, OrderStatus.FILLED)
        self.assertEqual(r_short.status, OrderStatus.FILLED)
        self.assertEqual(len(engine.ledger.open_trades), 2)

        exp = engine.exposure_report(now=self.t0)
        pos = exp.by_instrument["GBP_USD"]
        self.assertEqual(pos.long_units, Decimal("10000"))
        self.assertEqual(pos.short_units, Decimal("-6000"))
        self.assertEqual(pos.net_units, Decimal("4000"))
        self.assertEqual(pos.gross_notional_home, Decimal("16000.0000"))

        # Explicitly close the long trade by trade_id
        r_close = asyncio.run(
            engine.submit_order(
                OrderIntent(
                    instrument="GBP_USD",
                    units=Decimal("-10000"),
                    close_trade_id=r_long.transaction_id,
                    client_order_id="hdg-close-long",
                ),
                now=self.t0,
            )
        )
        self.assertEqual(r_close.status, OrderStatus.FILLED)
        self.assertEqual(len(engine.ledger.open_trades), 1)
        self.assertEqual(engine.ledger.open_trades[0].units, Decimal("-6000"))

    def test_pre_trade_risk_rejects_exposure_stale_quote_nontradeable_and_unknown(self) -> None:
        engine, transport = self._boot_engine("default_practice.json")

        # 1. Exceeds per-instrument exposure limit (100,000 GBP)
        r_exp = asyncio.run(
            engine.submit_order(
                OrderIntent(instrument="GBP_USD", units=Decimal("120000")),
                now=self.t0,
            )
        )
        self.assertEqual(r_exp.status, OrderStatus.REJECTED)
        self.assertEqual(r_exp.rejection_code, "INSTRUMENT_EXPOSURE_LIMIT")

        # 2. Unknown instrument
        r_unk = asyncio.run(
            engine.submit_order(
                OrderIntent(instrument="AUD_NZD", units=Decimal("1000")),
                now=self.t0,
            )
        )
        self.assertEqual(r_unk.status, OrderStatus.REJECTED)
        self.assertEqual(r_unk.rejection_code, "MISSING_QUOTE")

        # 3. Non-tradeable quote rejected
        halted = {
            "type": "PRICE",
            "time": "2026-06-10T08:00:03.000000000Z",
            "bids": [{"price": "1.27400", "liquidity": 0}],
            "asks": [{"price": "1.27420", "liquidity": 0}],
            "status": "non-tradeable",
            "tradeable": False,
            "instrument": "GBP_USD",
        }
        transport.publish_quote(halted)
        engine.ingest_quote(halted)
        r_halt = asyncio.run(
            engine.submit_order(
                OrderIntent(instrument="GBP_USD", units=Decimal("1000")),
                now=self.t0 + timedelta(seconds=1),
            )
        )
        self.assertEqual(r_halt.status, OrderStatus.REJECTED)
        self.assertEqual(r_halt.rejection_code, "QUOTE_NOT_TRADEABLE")

        # 4. Stale quote rejected (heartbeat kept fresh, quote timestamp old)
        stale_q = {
            "type": "PRICE",
            "time": "2026-06-10T07:59:00.000000000Z",
            "bids": [{"price": "1.27400", "liquidity": 10000000}],
            "asks": [{"price": "1.27420", "liquidity": 10000000}],
            "status": "tradeable",
            "tradeable": True,
            "instrument": "GBP_USD",
        }
        engine.ingest_quote(stale_q)
        engine.streams.last_pricing_heartbeat = self.t0
        engine.streams.last_transaction_heartbeat = self.t0
        r_stale = asyncio.run(
            engine.submit_order(
                OrderIntent(instrument="GBP_USD", units=Decimal("1000")),
                now=self.t0,
            )
        )
        self.assertEqual(r_stale.status, OrderStatus.REJECTED)
        self.assertEqual(r_stale.rejection_code, "STALE_QUOTE")

    def test_ambiguous_retry_reconciles_existing_fill_without_double_execution(self) -> None:
        engine, _ = self._boot_engine("default_practice.json")
        intent = OrderIntent(
            instrument="GBP_USD",
            units=Decimal("10000"),
            client_order_id="idempotent-client-ord-99",
            correlation_id="corr-idemp-1",
        )
        first = asyncio.run(engine.submit_order(intent, now=self.t0))
        second = asyncio.run(engine.submit_order(intent, now=self.t0))

        self.assertEqual(first.status, OrderStatus.FILLED)
        self.assertEqual(second.status, OrderStatus.ALREADY_FILLED)
        self.assertTrue(second.reconciled_existing)
        self.assertEqual(second.transaction_id, first.transaction_id)
        exp = engine.exposure_report(now=self.t0)
        self.assertEqual(exp.by_instrument["GBP_USD"].net_units, Decimal("10000"))


if __name__ == "__main__":
    unittest.main()
