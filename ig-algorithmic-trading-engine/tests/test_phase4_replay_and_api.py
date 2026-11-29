"""Phase 4 tests: SMA strategy replay, full offline demo, HTTP controller, and CLI."""

from __future__ import annotations

import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from ig_engine.api import EngineAPIController
from ig_engine.auth import MockAuthBackend, SessionTokenManager
from ig_engine.broker import MockIGBroker
from ig_engine.catalogue import InstrumentCatalogue
from ig_engine.cli import main as cli_main
from ig_engine.config import StrategyConfig, load_config
from ig_engine.execution import ExecutionService
from ig_engine.exposure import ExposureCalculator
from ig_engine.replay import ManualClock, load_ticks_fixture, run_portfolio_demo
from ig_engine.risk import RiskGuard
from ig_engine.store import ExecutionStore
from ig_engine.strategy import SMACrossoverStrategy, SignalType
from ig_engine.streaming import MockLightstreamerClient
from ig_engine.types import MarketStatus, PriceTick, parse_utc


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestSMAStrategyAndReplay(unittest.TestCase):
    def test_sma_crossover_signals_on_gbpusd_fixture(self) -> None:
        ticks = load_ticks_fixture(PROJECT_ROOT / "fixtures" / "gbpusd_ticks.json")
        strat = SMACrossoverStrategy(
            StrategyConfig(fast_window=3, slow_window=6, epic="CS.D.GBPUSD.MINI.IP")
        )
        has_pos = False
        signals = []
        for tick in ticks:
            sig = strat.on_tick(tick, has_open_position=has_pos)
            if sig.signal is SignalType.OPEN_LONG:
                has_pos = True
                signals.append((tick.seq, sig.signal))
            elif sig.signal is SignalType.CLOSE_LONG:
                has_pos = False
                signals.append((tick.seq, sig.signal))
        self.assertEqual(len(signals), 2)
        self.assertEqual(signals[0][1], SignalType.OPEN_LONG)
        self.assertEqual(signals[1][1], SignalType.CLOSE_LONG)

    def test_full_portfolio_demo_produces_valid_trace_and_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "demo_out"
            summary = run_portfolio_demo(PROJECT_ROOT, output_dir=out_dir)

            self.assertTrue(summary.trace_path.exists())
            self.assertTrue(summary.report_path.exists())

            trace = json.loads(summary.trace_path.read_text(encoding="utf-8"))
            sc1 = trace["scenarios"]["scenario_1_gbpusd_sma_replay"]
            self.assertEqual(len(sc1["events"]), 2)
            self.assertEqual(sc1["final_open_positions"], 0)
            self.assertEqual(sc1["final_notional_gbp"], "0.00")

            sc3 = trace["scenarios"]["scenario_3_rejected_confirmation"]
            self.assertEqual(sc3["confirmation_status"], "REJECTED")
            self.assertFalse(sc3["local_position_created"])

            sc4 = trace["scenarios"]["scenario_4_stream_loss_and_close_reconciliation"]
            self.assertTrue(sc4["blocked_during_outage"])
            self.assertTrue(sc4["reconnected"])
            self.assertEqual(sc4["exposure_after_final_close_gbp"], "0.00")

            sc5 = trace["scenarios"]["scenario_5_ambiguous_timeout_reconciliation"]
            self.assertTrue(sc5["reconciled"])
            self.assertEqual(sc5["final_open_positions"], 0)

    def test_cli_demo_and_smoke_demo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rc_demo = cli_main(["--root", str(PROJECT_ROOT), "demo", "--output-dir", tmp])
            self.assertEqual(rc_demo, 0)
            self.assertTrue((Path(tmp) / "deal_lifecycle_trace.json").exists())

            rc_smoke = cli_main(["--root", str(PROJECT_ROOT), "smoke-demo"])
            self.assertEqual(rc_smoke, 0)


class TestAPIController(unittest.TestCase):
    def test_controller_open_exposure_and_close_flow(self) -> None:
        cfg = load_config(PROJECT_ROOT / "configs" / "engine.example.json")
        clock = ManualClock(parse_utc("2026-11-28T09:00:00Z"))
        cat = InstrumentCatalogue.from_fixture(PROJECT_ROOT / "fixtures" / "markets.json")
        acc = MockIGBroker.load_account_fixture(PROJECT_ROOT / "fixtures" / "account.json")
        sess = SessionTokenManager(
            cfg.base_url,
            cfg.allowlist(),
            cfg.session,
            MockAuthBackend(acc.account_id, cfg.stream_url),
            clock=clock.now,
        )
        sess.login()
        stream = MockLightstreamerClient(
            cfg.stream_url, cfg.allowlist(), cfg.streaming, sess, clock=clock.now
        )
        stream.connect()
        stream.subscribe_account(acc.account_id)
        stream.subscribe_trade_confirms(acc.account_id)
        stream.subscribe_market("CS.D.GBPUSD.MINI.IP")

        calc = ExposureCalculator(cfg.fx_rates_to_gbp, cfg.account_currency)
        broker = MockIGBroker(cat, calc, acc, sess, stream, clock=clock.now)
        guard = RiskGuard(cfg.risk, cat, stream, calc)
        store = ExecutionStore(":memory:")
        exec_svc = ExecutionService(cfg, cat, stream, broker, calc, guard, store, clock=clock.now)

        stream.publish_price_tick(
            PriceTick("CS.D.GBPUSD.MINI.IP", Decimal("12748.0"), Decimal("12750.0"), MarketStatus.TRADEABLE, clock.now())
        )

        ctrl = EngineAPIController(cat, stream, exec_svc, store)
        self.assertEqual(ctrl.health()["status"], "ok")
        self.assertGreaterEqual(len(ctrl.list_markets()), 5)

        opened = ctrl.submit_open_intent(
            {
                "epic": "CS.D.GBPUSD.MINI.IP",
                "direction": "BUY",
                "size": "1.0",
                "stop_distance": "20.0",
                "limit_distance": "40.0",
            }
        )
        self.assertTrue(opened["accepted"])
        deal_id = opened["confirmation"]["deal_id"]
        self.assertEqual(ctrl.get_exposure()["open_position_count"], 1)

        closed = ctrl.submit_close_intent(
            {
                "epic": "CS.D.GBPUSD.MINI.IP",
                "direction": "SELL",
                "size": "1.0",
                "target_deal_id": deal_id,
            }
        )
        self.assertTrue(closed["accepted"])
        self.assertEqual(ctrl.get_exposure()["open_position_count"], 0)
        self.assertEqual(ctrl.get_exposure()["total_gross_notional_gbp"], "0.00")
        store.close()


if __name__ == "__main__":
    unittest.main()
