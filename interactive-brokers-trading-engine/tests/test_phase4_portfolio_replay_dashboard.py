"""Phase 4 tests: portfolio PnL & reconciliation discrepancies, replay, dashboard API, paper guardrails, and CLI."""

from __future__ import annotations

from decimal import Decimal
import json
import os
from pathlib import Path
import unittest

from ib_engine.cli import main as cli_main, run_portfolio_demo
from ib_engine.clock import FakeClock
from ib_engine.config import TwsPaperConfig, load_config
from ib_engine.dashboard import dispatch_api_request
from ib_engine.engine import TradingEngine
from ib_engine.models import (
    BrokerPosition,
    ContractQuery,
    OrderIntent,
    OrderSide,
    OrderType,
)
from ib_engine.replay import ReplayRunner
from ib_engine.simulator import LocalExchangeSimulator
from ib_engine.tws_adapter import LiveTradingProhibitedError, TwsPaperTransport


ROOT = Path(__file__).resolve().parents[1]


class TestPortfolioReplayDashboardAndSafety(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_config(ROOT / "configs" / "offline_sim.json", apply_env=False)

    def test_round_trip_buy_sell_realized_pnl_and_discrepancy_detection(self) -> None:
        clock = FakeClock("2026-10-15T09:00:00Z")
        engine = TradingEngine(self.config, clock=clock, auto_fill=False)
        engine.connect()
        assert isinstance(engine.transport, LocalExchangeSimulator)
        sim = engine.transport
        shel = engine.resolve_contract(ContractQuery(symbol="SHEL", primary_exchange="LSE"))
        engine.subscribe_market_data(shel)

        buy_rec, buy_dec = engine.submit_order(
            OrderIntent(
                intent_id="rt-buy-1",
                correlation_id="corr-rt",
                contract_query=ContractQuery(con_id=shel.con_id),
                side=OrderSide.BUY,
                order_type=OrderType.LMT,
                quantity=Decimal("100"),
                limit_price=Decimal("2650.00"),
            )
        )
        self.assertTrue(buy_dec.approved)
        assert buy_rec.order_id is not None
        sim.simulate_fill(buy_rec.order_id, Decimal("100"), Decimal("2650.00"), exec_id="EX-RT-1")

        # Sell 40 shares at 2700.00 GBX (+£0.50/share * 40 = +£20.00 realized PnL)
        sell_rec, sell_dec = engine.submit_order(
            OrderIntent(
                intent_id="rt-sell-1",
                correlation_id="corr-rt",
                contract_query=ContractQuery(con_id=shel.con_id),
                side=OrderSide.SELL,
                order_type=OrderType.LMT,
                quantity=Decimal("40"),
                limit_price=Decimal("2700.00"),
            )
        )
        self.assertTrue(sell_dec.approved)
        assert sell_rec.order_id is not None
        sim.simulate_fill(sell_rec.order_id, Decimal("40"), Decimal("2700.00"), exec_id="EX-RT-2")

        pos = engine.portfolio.get_position(shel.con_id)
        assert pos is not None
        self.assertEqual(pos.quantity, Decimal("60"))
        self.assertEqual(pos.realized_pnl, Decimal("20.00"))
        self.assertTrue(engine.reconcile_portfolio().matched)

        # Deliberately feed mismatched broker snapshot -> discrepancy reported
        mismatch_report = engine.portfolio.reconcile(
            broker_positions=[
                BrokerPosition(
                    account_id="DU000001",
                    con_id=shel.con_id,
                    symbol="SHEL",
                    settlement_currency="GBP",
                    quantity=Decimal("65"),
                    avg_cost_settlement=Decimal("26.500000"),
                )
            ],
            broker_cash={"GBP": Decimal("99999.00")},
            correlation_id="corr-mismatch",
        )
        self.assertFalse(mismatch_report.matched)
        categories = {d.category for d in mismatch_report.discrepancies}
        self.assertIn("POSITION_QTY", categories)
        self.assertIn("CASH_BALANCE", categories)
        engine.shutdown()

    def test_deterministic_replay_tape(self) -> None:
        runner = ReplayRunner(self.config)
        summary = runner.run(ROOT / "fixtures" / "replay_lse_session.jsonl")
        self.assertEqual(summary.events_processed, 12)
        self.assertEqual(summary.orders_submitted, 2)
        self.assertEqual(summary.fills_recorded, 2)
        self.assertEqual(summary.duplicate_executions_suppressed, 1)
        self.assertEqual(summary.reconnects, 1)
        self.assertTrue(summary.reconciliation_matched)

        # Check final positions: SHEL=80 (partial fill then cancel), AZN=50 (full fill)
        pos_by_sym = {p["symbol"]: Decimal(p["quantity"]) for p in summary.positions}
        self.assertEqual(pos_by_sym["SHEL"], Decimal("80"))
        self.assertEqual(pos_by_sym["AZN"], Decimal("50"))
        if runner.engine:
            runner.engine.shutdown()

    def test_audit_dashboard_routes_and_html(self) -> None:
        engine, _ = run_portfolio_demo(self.config)
        try:
            status, ctype, body = dispatch_api_request(engine, "/")
            self.assertEqual(status, 200)
            self.assertIn("text/html", ctype)
            self.assertIn("Interactive Brokers Trading Engine", body.decode("utf-8"))
            self.assertIn("SHEL", body.decode("utf-8"))

            for route in ("/health", "/api/orders", "/api/executions", "/api/portfolio", "/api/reconciliation"):
                st, ct, payload = dispatch_api_request(engine, route)
                self.assertEqual(st, 200, f"Route {route} failed")
                self.assertEqual(ct, "application/json")
                parsed = json.loads(payload.decode("utf-8"))
                self.assertIsNotNone(parsed)

            st_j, _, payload_j = dispatch_api_request(engine, "/api/journal", "correlation_id=corr-demo-shel-001")
            self.assertEqual(st_j, 200)
            events = json.loads(payload_j.decode("utf-8"))
            self.assertGreater(len(events), 0)
            self.assertTrue(all(e["correlation_id"] == "corr-demo-shel-001" for e in events))

            st_404, _, _ = dispatch_api_request(engine, "/api/unknown")
            self.assertEqual(st_404, 404)
        finally:
            engine.shutdown()

    def test_tws_paper_adapter_blocks_live_endpoints_and_requires_opt_in(self) -> None:
        with self.assertRaises(LiveTradingProhibitedError):
            TwsPaperTransport(TwsPaperConfig(port=7496, paper_only=True), account_id="DU000001")

        with self.assertRaises(LiveTradingProhibitedError):
            TwsPaperTransport(TwsPaperConfig(port=4001, paper_only=True), account_id="DU000001")

        with self.assertRaises(LiveTradingProhibitedError):
            TwsPaperTransport(TwsPaperConfig(port=7497, paper_only=True), account_id="U1234567")

        # Valid paper config still blocks connect() unless IB_ENABLE_PAPER_CONNECTION=true
        prev = os.environ.pop("IB_ENABLE_PAPER_CONNECTION", None)
        try:
            adapter = TwsPaperTransport(TwsPaperConfig(port=7497, paper_only=True), account_id="DU000001")
            with self.assertRaises(LiveTradingProhibitedError):
                adapter.connect(101)
        finally:
            if prev is not None:
                os.environ["IB_ENABLE_PAPER_CONNECTION"] = prev

    def test_cli_check_config_and_demo_smoke(self) -> None:
        self.assertEqual(cli_main(["--config", str(ROOT / "configs" / "offline_sim.json"), "check-config"]), 0)
        self.assertEqual(cli_main(["--config", str(ROOT / "configs" / "offline_sim.json"), "demo"]), 0)


if __name__ == "__main__":
    unittest.main()
