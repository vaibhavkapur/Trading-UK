"""Phase 3 tests: CFD/spread-bet exposure, risk guard, deal confirmation, and reconciliation."""

from __future__ import annotations

import unittest
from decimal import Decimal
from pathlib import Path

from ig_engine.auth import MockAuthBackend, SessionTokenManager
from ig_engine.broker import FaultBehavior, MockIGBroker
from ig_engine.catalogue import InstrumentCatalogue
from ig_engine.config import load_config
from ig_engine.execution import ExecutionService
from ig_engine.exposure import ExposureCalculator
from ig_engine.replay import ManualClock
from ig_engine.risk import RiskGuard
from ig_engine.store import ExecutionStore
from ig_engine.streaming import MockLightstreamerClient
from ig_engine.types import (
    DealStatus,
    Direction,
    MarketStatus,
    OrderAction,
    OrderIntent,
    PositionStatus,
    PriceTick,
    parse_utc,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestExposureModel(unittest.TestCase):
    def setUp(self) -> None:
        self.catalogue = InstrumentCatalogue.from_fixture(
            PROJECT_ROOT / "fixtures" / "markets.json"
        )
        self.calc = ExposureCalculator(
            fx_rates_to_account={
                "GBP": Decimal("1.000000"),
                "USD": Decimal("0.785000"),
                "EUR": Decimal("0.855000"),
            },
            account_currency="GBP",
        )

    def test_fx_mini_cfd_exposure_margin_and_stop_risk(self) -> None:
        inst = self.catalogue.get("CS.D.GBPUSD.MINI.IP")
        # size=2, value_of_one_pip=1.00 USD, price=12750.0 -> notional_usd=25500.00
        # notional_gbp = 25500 * 0.785 = 20017.50
        # margin = 20017.50 * 3.33% = 666.58275 -> 666.58
        # stop at 12725.0 (25 pips) -> stop_risk_usd = 2 * 1 * 25 = 50 USD -> 39.25 GBP
        exp = self.calc.calculate_exposure(
            instrument=inst,
            direction=Direction.BUY,
            size=Decimal("2.0"),
            reference_price=Decimal("12750.0"),
            stop_level=Decimal("12725.0"),
        )
        self.assertEqual(exp.notional_quote_ccy, Decimal("25500.00"))
        self.assertEqual(exp.notional_account_ccy, Decimal("20017.50"))
        self.assertEqual(exp.required_margin_account_ccy, Decimal("666.58"))
        self.assertEqual(exp.stop_distance_points, Decimal("25.0"))
        self.assertEqual(exp.stop_risk_account_ccy, Decimal("39.25"))

    def test_ftse_cfd_and_spread_bet_exposure(self) -> None:
        ftse_cfd = self.catalogue.get("IX.D.FTSE.CFD.IP")
        # size=1.5, £10/pt, 8250 -> £123,750.00, 5% margin = £6,187.50, 40pt stop = £600.00
        exp_cfd = self.calc.calculate_exposure(
            instrument=ftse_cfd,
            direction=Direction.BUY,
            size=Decimal("1.5"),
            reference_price=Decimal("8250.0"),
            stop_level=Decimal("8210.0"),
        )
        self.assertEqual(exp_cfd.notional_account_ccy, Decimal("123750.00"))
        self.assertEqual(exp_cfd.required_margin_account_ccy, Decimal("6187.50"))
        self.assertEqual(exp_cfd.stop_risk_account_ccy, Decimal("600.00"))

        ftse_sb = self.catalogue.get("IX.D.FTSE.DAILY.IP")
        # size=2.0 (£2/pt), 8250 -> £16,500.00, 5% margin = £825.00, 40pt stop = £80.00
        exp_sb = self.calc.calculate_exposure(
            instrument=ftse_sb,
            direction=Direction.SELL,
            size=Decimal("2.0"),
            reference_price=Decimal("8250.0"),
            stop_level=Decimal("8290.0"),
        )
        self.assertEqual(exp_sb.notional_account_ccy, Decimal("16500.00"))
        self.assertEqual(exp_sb.required_margin_account_ccy, Decimal("825.00"))
        self.assertEqual(exp_sb.stop_risk_account_ccy, Decimal("80.00"))

    def test_realized_pnl_buy_and_sell(self) -> None:
        inst = self.catalogue.get("CS.D.GBPUSD.MINI.IP")
        # BUY 2 contracts @ 12750, close @ 12770 (+20 pips) -> +40 USD * 0.785 = +£31.40
        pnl_buy = self.calc.calculate_realized_pnl(
            inst, Direction.BUY, Decimal("2.0"), Decimal("12750.0"), Decimal("12770.0")
        )
        self.assertEqual(pnl_buy, Decimal("31.40"))
        # SELL 2 contracts @ 12750, close @ 12770 (-20 pips) -> -£31.40
        pnl_sell = self.calc.calculate_realized_pnl(
            inst, Direction.SELL, Decimal("2.0"), Decimal("12750.0"), Decimal("12770.0")
        )
        self.assertEqual(pnl_sell, Decimal("-31.40"))


class TestExecutionAndRiskControls(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_config(PROJECT_ROOT / "configs" / "engine.example.json")
        self.clock = ManualClock(parse_utc("2026-11-28T09:00:00Z"))
        self.catalogue = InstrumentCatalogue.from_fixture(
            PROJECT_ROOT / "fixtures" / "markets.json"
        )
        self.account = MockIGBroker.load_account_fixture(
            PROJECT_ROOT / "fixtures" / "account.json"
        )
        allowlist = self.config.allowlist()
        self.session_mgr = SessionTokenManager(
            base_url=self.config.base_url,
            allowlist=allowlist,
            session_config=self.config.session,
            backend=MockAuthBackend(
                account_id=self.account.account_id,
                lightstreamer_endpoint=self.config.stream_url,
            ),
            clock=self.clock.now,
        )
        self.session_mgr.login()

        self.stream = MockLightstreamerClient(
            stream_url=self.config.stream_url,
            allowlist=allowlist,
            config=self.config.streaming,
            session_manager=self.session_mgr,
            clock=self.clock.now,
        )
        self.stream.connect()
        self.stream.subscribe_account(self.account.account_id)
        self.stream.subscribe_trade_confirms(self.account.account_id)
        for epic in [
            "CS.D.GBPUSD.MINI.IP",
            "IX.D.FTSE.CFD.IP",
            "IX.D.DAX.CFD.IP",
            "CS.D.EURUSD.CFD.IP",
        ]:
            self.stream.subscribe_market(epic)

        self.exposure_calc = ExposureCalculator(
            fx_rates_to_account=self.config.fx_rates_to_gbp,
            account_currency=self.config.account_currency,
        )
        self.broker = MockIGBroker(
            catalogue=self.catalogue,
            exposure_calc=self.exposure_calc,
            account=self.account,
            session_manager=self.session_mgr,
            stream_client=self.stream,
            clock=self.clock.now,
        )
        self.risk_guard = RiskGuard(
            risk_config=self.config.risk,
            catalogue=self.catalogue,
            stream_client=self.stream,
            exposure_calc=self.exposure_calc,
        )
        self.store = ExecutionStore(":memory:")
        self.engine = ExecutionService(
            config=self.config,
            catalogue=self.catalogue,
            stream_client=self.stream,
            broker=self.broker,
            exposure_calc=self.exposure_calc,
            risk_guard=self.risk_guard,
            store=self.store,
            clock=self.clock.now,
        )
        self._publish_fresh_ticks()

    def tearDown(self) -> None:
        self.store.close()

    def _publish_fresh_ticks(self) -> None:
        now = self.clock.now()
        self.stream.publish_price_tick(
            PriceTick("CS.D.GBPUSD.MINI.IP", Decimal("12748.0"), Decimal("12750.0"), MarketStatus.TRADEABLE, now)
        )
        self.stream.publish_price_tick(
            PriceTick("IX.D.FTSE.CFD.IP", Decimal("8249.0"), Decimal("8251.0"), MarketStatus.TRADEABLE, now)
        )
        self.stream.publish_price_tick(
            PriceTick("IX.D.DAX.CFD.IP", Decimal("19410.0"), Decimal("19412.0"), MarketStatus.CLOSED, now)
        )
        self.stream.publish_price_tick(
            PriceTick("CS.D.EURUSD.CFD.IP", Decimal("10540.0"), Decimal("10542.0"), MarketStatus.SUSPENDED, now)
        )

    def test_rejected_confirmation_never_creates_local_position(self) -> None:
        self.broker.enqueue_fault(FaultBehavior(reject_reason="INSUFFICIENT_FUNDS"))
        res = self.engine.submit_intent(
            OrderIntent(
                intent_id="intent-rej-1",
                correlation_id="corr-rej-1",
                action=OrderAction.OPEN,
                epic="CS.D.GBPUSD.MINI.IP",
                direction=Direction.BUY,
                size=Decimal("2.0"),
                stop_distance=Decimal("20.0"),
                created_at_utc=self.clock.now(),
            )
        )
        self.assertTrue(res.risk_decision.approved)
        self.assertFalse(res.accepted)
        self.assertIsNotNone(res.confirmation)
        assert res.confirmation is not None
        self.assertEqual(res.confirmation.deal_status, DealStatus.REJECTED)
        self.assertEqual(res.confirmation.reason, "INSUFFICIENT_FUNDS")
        self.assertIsNone(res.position)
        self.assertEqual(self.store.list_positions(), [])
        self.assertEqual(self.engine.portfolio_exposure().total_gross_notional_gbp, Decimal("0.00"))

    def test_stop_distance_market_status_and_min_size_checks_reject_invalid_intents(self) -> None:
        # 1. Tight normal stop (< 6.0)
        res_stop = self.engine.submit_intent(
            OrderIntent(
                intent_id="i-stop",
                correlation_id="c-val",
                action=OrderAction.OPEN,
                epic="CS.D.GBPUSD.MINI.IP",
                direction=Direction.BUY,
                size=Decimal("1.0"),
                stop_distance=Decimal("3.0"),
                created_at_utc=self.clock.now(),
            )
        )
        self.assertFalse(res_stop.risk_decision.approved)
        self.assertTrue(any("STOP_DISTANCE_BELOW_MINIMUM" in r for r in res_stop.risk_decision.reasons))

        # 2. Controlled-risk guaranteed stop requires >= 12.0 on GBP/USD Mini
        res_gstop = self.engine.submit_intent(
            OrderIntent(
                intent_id="i-gstop",
                correlation_id="c-val",
                action=OrderAction.OPEN,
                epic="CS.D.GBPUSD.MINI.IP",
                direction=Direction.BUY,
                size=Decimal("1.0"),
                stop_distance=Decimal("10.0"),
                guaranteed_stop=True,
                created_at_utc=self.clock.now(),
            )
        )
        self.assertFalse(res_gstop.risk_decision.approved)
        self.assertTrue(any("STOP_DISTANCE_BELOW_MINIMUM" in r for r in res_gstop.risk_decision.reasons))

        # 3. Missing required stop loss
        res_nostop = self.engine.submit_intent(
            OrderIntent(
                intent_id="i-nostop",
                correlation_id="c-val",
                action=OrderAction.OPEN,
                epic="CS.D.GBPUSD.MINI.IP",
                direction=Direction.BUY,
                size=Decimal("1.0"),
                created_at_utc=self.clock.now(),
            )
        )
        self.assertIn("STOP_LOSS_REQUIRED", res_nostop.risk_decision.reasons)

        # 4. Below minimum size (< 0.5)
        res_size = self.engine.submit_intent(
            OrderIntent(
                intent_id="i-size",
                correlation_id="c-val",
                action=OrderAction.OPEN,
                epic="CS.D.GBPUSD.MINI.IP",
                direction=Direction.BUY,
                size=Decimal("0.1"),
                stop_distance=Decimal("20.0"),
                created_at_utc=self.clock.now(),
            )
        )
        self.assertTrue(any("SIZE_BELOW_MINIMUM" in r for r in res_size.risk_decision.reasons))

        # 5. Closed market
        res_closed = self.engine.submit_intent(
            OrderIntent(
                intent_id="i-closed",
                correlation_id="c-val",
                action=OrderAction.OPEN,
                epic="IX.D.DAX.CFD.IP",
                direction=Direction.BUY,
                size=Decimal("1.0"),
                stop_distance=Decimal("100.0"),
                created_at_utc=self.clock.now(),
            )
        )
        self.assertIn("MARKET_NOT_TRADEABLE:CLOSED", res_closed.risk_decision.reasons)

        # 6. Oversized single-order exposure (> £250,000 cap on FTSE £10/pt)
        res_exp = self.engine.submit_intent(
            OrderIntent(
                intent_id="i-exp",
                correlation_id="c-val",
                action=OrderAction.OPEN,
                epic="IX.D.FTSE.CFD.IP",
                direction=Direction.BUY,
                size=Decimal("4.0"),  # 4 * 10 * 8251 = £330,040 > £250,000
                stop_distance=Decimal("20.0"),
                created_at_utc=self.clock.now(),
            )
        )
        self.assertTrue(any("SINGLE_ORDER_NOTIONAL_EXCEEDED" in r for r in res_exp.risk_decision.reasons))
        self.assertEqual(self.store.list_positions(), [])

    def test_streaming_loss_blocks_new_intents_and_close_reconciles_exposure(self) -> None:
        # Open 2.0 FTSE Cash CFD -> exposure = 2 * 10 * 8251 = £165,020.00
        open_res = self.engine.submit_intent(
            OrderIntent(
                intent_id="i-ftse-open",
                correlation_id="c-stream",
                action=OrderAction.OPEN,
                epic="IX.D.FTSE.CFD.IP",
                direction=Direction.BUY,
                size=Decimal("2.0"),
                stop_distance=Decimal("40.0"),
                limit_distance=Decimal("80.0"),
                created_at_utc=self.clock.now(),
            )
        )
        self.assertTrue(open_res.accepted)
        assert open_res.position is not None
        deal_id = open_res.position.deal_id
        self.assertEqual(
            self.engine.portfolio_exposure().total_gross_notional_gbp, Decimal("165020.00")
        )

        # Simulate stream drop -> new intent blocked
        self.stream.disconnect("socket_eof")
        blocked = self.engine.submit_intent(
            OrderIntent(
                intent_id="i-blocked",
                correlation_id="c-stream",
                action=OrderAction.OPEN,
                epic="CS.D.GBPUSD.MINI.IP",
                direction=Direction.BUY,
                size=Decimal("1.0"),
                stop_distance=Decimal("20.0"),
                created_at_utc=self.clock.now(),
            )
        )
        self.assertFalse(blocked.risk_decision.approved)
        self.assertTrue(any("STREAM_UNAVAILABLE" in r for r in blocked.risk_decision.reasons))

        # Reconnect and publish fresh quote
        self.assertTrue(self.stream.reconnect())
        self.clock.advance(2)
        self.stream.publish_price_tick(
            PriceTick("IX.D.FTSE.CFD.IP", Decimal("8261.0"), Decimal("8263.0"), MarketStatus.TRADEABLE, self.clock.now())
        )

        # Partial close 1.0 of 2.0 -> remaining exposure = £82,510.00
        partial = self.engine.submit_intent(
            OrderIntent(
                intent_id="i-ftse-partial",
                correlation_id="c-stream",
                action=OrderAction.CLOSE,
                epic="IX.D.FTSE.CFD.IP",
                direction=Direction.SELL,
                size=Decimal("1.0"),
                target_deal_id=deal_id,
                created_at_utc=self.clock.now(),
            )
        )
        self.assertTrue(partial.accepted)
        self.assertEqual(partial.confirmation.status, "AMENDED")
        self.assertEqual(
            self.engine.portfolio_exposure().total_gross_notional_gbp, Decimal("82510.00")
        )
        self.assertEqual(self.store.get_position(deal_id).size, Decimal("1.0"))

        # Full close remaining 1.0 -> exposure reconciles to £0.00
        final = self.engine.submit_intent(
            OrderIntent(
                intent_id="i-ftse-final",
                correlation_id="c-stream",
                action=OrderAction.CLOSE,
                epic="IX.D.FTSE.CFD.IP",
                direction=Direction.SELL,
                size=Decimal("1.0"),
                target_deal_id=deal_id,
                created_at_utc=self.clock.now(),
            )
        )
        self.assertTrue(final.accepted)
        self.assertEqual(final.confirmation.status, "CLOSED")
        self.assertEqual(
            self.engine.portfolio_exposure().total_gross_notional_gbp, Decimal("0.00")
        )
        self.assertEqual(self.store.get_position(deal_id).status, PositionStatus.CLOSED)

    def test_ambiguous_timeout_reconciles_via_polling_without_duplicates(self) -> None:
        self.broker.enqueue_fault(
            FaultBehavior(
                simulate_submit_timeout=True,
                drop_stream_confirm=True,
                delay_confirm_polls=2,
            )
        )
        res = self.engine.submit_intent(
            OrderIntent(
                intent_id="i-timeout",
                correlation_id="c-timeout",
                action=OrderAction.OPEN,
                epic="CS.D.GBPUSD.MINI.IP",
                direction=Direction.BUY,
                size=Decimal("1.0"),
                stop_distance=Decimal("20.0"),
                created_at_utc=self.clock.now(),
            )
        )
        self.assertTrue(res.reconciled)
        self.assertTrue(res.accepted)
        self.assertEqual(len(self.store.list_positions(PositionStatus.OPEN)), 1)
        self.assertEqual(len(self.broker.list_open_positions()), 1)

    def test_confirmation_timeout_does_not_create_local_position(self) -> None:
        # Delay more polls than max_poll_attempts (5) and drop stream confirm
        self.broker.enqueue_fault(
            FaultBehavior(drop_stream_confirm=True, delay_confirm_polls=10)
        )
        res = self.engine.submit_intent(
            OrderIntent(
                intent_id="i-conf-timeout",
                correlation_id="c-conf-timeout",
                action=OrderAction.OPEN,
                epic="CS.D.GBPUSD.MINI.IP",
                direction=Direction.BUY,
                size=Decimal("1.0"),
                stop_distance=Decimal("20.0"),
                created_at_utc=self.clock.now(),
            )
        )
        self.assertFalse(res.accepted)
        self.assertIsNotNone(res.error)
        self.assertEqual(len(self.store.list_positions(PositionStatus.OPEN)), 0)

        # Explicit reconciliation brings local state back into sync with broker
        sync = self.engine.reconcile_with_broker("c-sync")
        self.assertEqual(len(sync["added"]), 1)
        self.assertEqual(len(self.store.list_positions(PositionStatus.OPEN)), 1)


if __name__ == "__main__":
    unittest.main()
