"""Phase 3 tests: pre-trade risk checks, partial fill + cancel accounting, dedup, and audit journal."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import unittest

from ib_engine.clock import FakeClock
from ib_engine.config import load_config
from ib_engine.engine import TradingEngine
from ib_engine.models import (
    ContractQuery,
    OrderIntent,
    OrderSide,
    OrderStatus,
    OrderType,
)
from ib_engine.simulator import LocalExchangeSimulator


ROOT = Path(__file__).resolve().parents[1]


class TestRiskControlsAndOMS(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_config(ROOT / "configs" / "offline_sim.json", apply_env=False)
        self.clock = FakeClock("2026-10-15T09:00:00Z")
        self.engine = TradingEngine(self.config, clock=self.clock, auto_fill=False)
        self.engine.connect()
        assert isinstance(self.engine.transport, LocalExchangeSimulator)
        self.sim = self.engine.transport
        self.shel = self.engine.resolve_contract(ContractQuery(symbol="SHEL", primary_exchange="LSE"))
        self.hsba = self.engine.resolve_contract(ContractQuery(symbol="HSBA", primary_exchange="LSE"))
        self.ulvr = self.engine.resolve_contract(ContractQuery(symbol="ULVR", primary_exchange="LSE"))
        self.engine.subscribe_market_data(self.shel)
        self.engine.subscribe_market_data(self.hsba)
        self.engine.subscribe_market_data(self.ulvr)

    def tearDown(self) -> None:
        self.engine.shutdown()

    def test_contract_ambiguity_stale_quote_and_missing_permissions_block_execution(self) -> None:
        # 1. Ambiguous RIO
        rec1, dec1 = self.engine.submit_order(
            OrderIntent(
                intent_id="blk-ambig",
                correlation_id="corr-blk-1",
                contract_query=ContractQuery(symbol="RIO"),
                side=OrderSide.BUY,
                order_type=OrderType.LMT,
                quantity=Decimal("10"),
                limit_price=Decimal("5121.00"),
            )
        )
        self.assertFalse(dec1.approved)
        self.assertEqual(rec1.status, OrderStatus.RISK_REJECTED)
        self.assertIn("Ambiguous", dec1.reasons[0])

        # 2. Stale quote (HSBA fixture is 30s old)
        rec2, dec2 = self.engine.submit_order(
            OrderIntent(
                intent_id="blk-stale",
                correlation_id="corr-blk-2",
                contract_query=ContractQuery(con_id=self.hsba.con_id),
                side=OrderSide.BUY,
                order_type=OrderType.LMT,
                quantity=Decimal("100"),
                limit_price=Decimal("678.50"),
            )
        )
        self.assertFalse(dec2.approved)
        self.assertEqual(rec2.status, OrderStatus.RISK_REJECTED)
        self.assertTrue(any("Stale quote" in r for r in dec2.reasons))

        # 3. Missing market-data entitlement (VOD)
        rec3, dec3 = self.engine.submit_order(
            OrderIntent(
                intent_id="blk-vod-entitlement",
                correlation_id="corr-blk-3",
                contract_query=ContractQuery(symbol="VOD", primary_exchange="LSE"),
                side=OrderSide.BUY,
                order_type=OrderType.LMT,
                quantity=Decimal("100"),
                limit_price=Decimal("75.00"),
            )
        )
        self.assertFalse(dec3.approved)
        self.assertEqual(rec3.status, OrderStatus.RISK_REJECTED)
        self.assertTrue(any("entitlement" in r.lower() for r in dec3.reasons))

        # 4. Missing trading permission (ULVR has empty trading_permissions)
        rec4, dec4 = self.engine.submit_order(
            OrderIntent(
                intent_id="blk-ulvr-perm",
                correlation_id="corr-blk-4",
                contract_query=ContractQuery(con_id=self.ulvr.con_id),
                side=OrderSide.BUY,
                order_type=OrderType.LMT,
                quantity=Decimal("10"),
                limit_price=Decimal("4712.00"),
            )
        )
        self.assertFalse(dec4.approved)
        self.assertEqual(rec4.status, OrderStatus.RISK_REJECTED)
        self.assertTrue(any("UK_STK_TRADE" in r for r in dec4.reasons))

        # Zero orders reached the exchange simulator
        self.assertEqual(self.sim.place_order_calls, 0)

    def test_tick_collar_notional_short_and_kill_switch_blocks(self) -> None:
        # Invalid tick (SHEL min_tick is 0.50)
        _, dec_tick = self.engine.submit_order(
            OrderIntent(
                intent_id="blk-tick",
                correlation_id="corr-tick",
                contract_query=ContractQuery(con_id=self.shel.con_id),
                side=OrderSide.BUY,
                order_type=OrderType.LMT,
                quantity=Decimal("10"),
                limit_price=Decimal("2650.25"),
            )
        )
        self.assertFalse(dec_tick.approved)
        self.assertTrue(any("INVALID_TICK" in r for r in dec_tick.reasons))

        # Price collar breach (> 500 bps from 2649.25)
        _, dec_collar = self.engine.submit_order(
            OrderIntent(
                intent_id="blk-collar",
                correlation_id="corr-collar",
                contract_query=ContractQuery(con_id=self.shel.con_id),
                side=OrderSide.BUY,
                order_type=OrderType.LMT,
                quantity=Decimal("10"),
                limit_price=Decimal("3200.00"),
            )
        )
        self.assertFalse(dec_collar.approved)
        self.assertTrue(any("PRICE_COLLAR" in r for r in dec_collar.reasons))

        # Max single-order notional breach (1000 * £26.50 = £26,500 > £25,000 limit)
        _, dec_notional = self.engine.submit_order(
            OrderIntent(
                intent_id="blk-notional",
                correlation_id="corr-notional",
                contract_query=ContractQuery(con_id=self.shel.con_id),
                side=OrderSide.BUY,
                order_type=OrderType.LMT,
                quantity=Decimal("1000"),
                limit_price=Decimal("2650.00"),
            )
        )
        self.assertFalse(dec_notional.approved)
        self.assertTrue(any("MAX_ORDER_NOTIONAL" in r for r in dec_notional.reasons))

        # Short selling blocked (no position in SHEL)
        _, dec_short = self.engine.submit_order(
            OrderIntent(
                intent_id="blk-short",
                correlation_id="corr-short",
                contract_query=ContractQuery(con_id=self.shel.con_id),
                side=OrderSide.SELL,
                order_type=OrderType.MKT,
                quantity=Decimal("10"),
            )
        )
        self.assertFalse(dec_short.approved)
        self.assertTrue(any("SHORT_SELLING_BLOCKED" in r for r in dec_short.reasons))

        # Kill switch blocks otherwise valid order
        self.engine.risk.set_kill_switch(True)
        _, dec_kill = self.engine.submit_order(
            OrderIntent(
                intent_id="blk-kill",
                correlation_id="corr-kill",
                contract_query=ContractQuery(con_id=self.shel.con_id),
                side=OrderSide.BUY,
                order_type=OrderType.LMT,
                quantity=Decimal("10"),
                limit_price=Decimal("2650.00"),
            )
        )
        self.assertFalse(dec_kill.approved)
        self.assertTrue(any("KILL_SWITCH_ACTIVE" in r for r in dec_kill.reasons))

    def test_partial_fill_followed_by_cancel_yields_exact_qty_and_cash(self) -> None:
        initial_gbp = self.engine.portfolio.get_cash("GBP")
        self.assertEqual(initial_gbp, Decimal("100000.00"))

        rec, dec = self.engine.submit_order(
            OrderIntent(
                intent_id="shel-pf-cancel-1",
                correlation_id="corr-pf-cancel-1",
                contract_query=ContractQuery(con_id=self.shel.con_id),
                side=OrderSide.BUY,
                order_type=OrderType.LMT,
                quantity=Decimal("300"),
                limit_price=Decimal("2650.00"),
            )
        )
        self.assertTrue(dec.approved)
        assert rec.order_id is not None

        # Partial fill: 120 shares at 2649.50 GBX (= £26.495 GBP)
        # Gross = 120 * 26.495 = £3179.40
        # Commission = max(£3.00, 3179.40 * 5 bps = £1.59) = £3.00
        # UK Stamp Duty (0.5%) = 3179.40 * 0.005 = £15.90 (ROUND_HALF_UP from 15.897)
        # Total cash outflow = 3179.40 + 3.00 + 15.90 = £3198.30
        self.sim.simulate_fill(rec.order_id, Decimal("120"), Decimal("2649.50"), exec_id="EX-PF-1")
        self.assertEqual(rec.status, OrderStatus.PARTIALLY_FILLED)
        self.assertEqual(rec.filled_qty, Decimal("120"))
        self.assertEqual(rec.remaining_qty, Decimal("180"))

        # Cancel remaining 180 shares
        self.engine.cancel_order(rec.order_id)
        self.assertEqual(rec.status, OrderStatus.CANCELLED)
        self.assertEqual(rec.filled_qty, Decimal("120"))
        self.assertEqual(rec.remaining_qty, Decimal("0"))
        self.assertEqual(rec.cancelled_qty, Decimal("180"))
        self.assertEqual(rec.total_commission, Decimal("3.00"))
        self.assertEqual(rec.total_tax, Decimal("15.90"))

        expected_cash = Decimal("100000.00") - Decimal("3179.40") - Decimal("3.00") - Decimal("15.90")
        self.assertEqual(self.engine.portfolio.get_cash("GBP"), expected_cash)
        self.assertEqual(self.engine.portfolio.get_position_qty(self.shel.con_id), Decimal("120"))

        # Reconcile local vs broker matches exactly
        recon = self.engine.reconcile_portfolio(correlation_id="corr-pf-cancel-1")
        self.assertTrue(recon.matched)
        self.assertEqual(len(recon.discrepancies), 0)

        # Journal recorded full correlated audit trail with config_version
        corr_events = self.engine.journal.list_events(correlation_id="corr-pf-cancel-1")
        self.assertGreaterEqual(len(corr_events), 6)
        self.assertTrue(all(ev["config_version"] == self.config.config_version for ev in corr_events))


if __name__ == "__main__":
    unittest.main()
