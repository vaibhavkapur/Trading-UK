"""Phase 4 tests: financing schedule, P&L attribution, audit persistence, and disconnect replay demo."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from oanda_engine.config import EngineConfig
from oanda_engine.engine import OandaTradingEngine
from oanda_engine.models import OrderIntent
from oanda_engine.replay import format_demo_summary, run_portfolio_demo
from oanda_engine.transport import FixtureTransport
from oanda_engine.types import OrderStatus, parse_rfc3339

ROOT = Path(__file__).resolve().parent.parent


class TestPhase4PnLFinancingAndReplay(unittest.TestCase):
    def test_daily_financing_weekday_vs_wednesday_triple_vs_weekend(self) -> None:
        cfg = EngineConfig.load(ROOT / "configs" / "default_practice.json", base_dir=ROOT)
        transport = FixtureTransport(cfg)
        engine = OandaTradingEngine(cfg, transport=transport)
        t_init = parse_rfc3339("2026-06-10T08:00:02.000000000Z")
        asyncio.run(engine.bootstrap(now=t_init))
        asyncio.run(engine.consume_pricing_stream(["GBP_USD"], max_events=1, now=t_init))
        asyncio.run(engine.submit_order(OrderIntent(instrument="GBP_USD", units=Decimal("25000")), now=t_init))

        # Tuesday (1 day): 25000 * (-0.0185) * 1 / 365 = -1.2671
        tue_fin = engine.estimate_daily_financing(now=datetime(2026, 6, 9, 22, 0, tzinfo=timezone.utc))
        # Wednesday (3 days): 25000 * (-0.0185) * 3 / 365 = -3.8014
        wed_fin = engine.estimate_daily_financing(now=datetime(2026, 6, 10, 22, 0, tzinfo=timezone.utc))
        # Saturday (0 days): 0.0000
        sat_fin = engine.estimate_daily_financing(now=datetime(2026, 6, 13, 22, 0, tzinfo=timezone.utc))

        self.assertEqual(tue_fin["GBP_USD"], Decimal("-1.2671"))
        self.assertEqual(wed_fin["GBP_USD"], Decimal("-3.8014"))
        self.assertEqual(sat_fin["GBP_USD"], Decimal("0.0000"))

    def test_audit_store_persists_jsonl_and_sqlite_with_correlation_ids(self) -> None:
        cfg = EngineConfig.load(ROOT / "configs" / "default_practice.json", base_dir=ROOT)
        t_init = parse_rfc3339("2026-06-10T08:00:02.000000000Z")
        with tempfile.TemporaryDirectory() as tmp:
            jsonl_path = Path(tmp) / "audit.jsonl"
            sqlite_path = Path(tmp) / "audit.sqlite"
            engine = OandaTradingEngine(
                cfg,
                audit_jsonl_path=jsonl_path,
                audit_sqlite_path=sqlite_path,
            )
            asyncio.run(engine.bootstrap(now=t_init, correlation_id="corr-boot-audit"))
            asyncio.run(engine.consume_pricing_stream(["GBP_USD"], max_events=1, now=t_init))
            res = asyncio.run(
                engine.submit_order(
                    OrderIntent(instrument="GBP_USD", units=Decimal("5000"), correlation_id="corr-ord-audit"),
                    now=t_init,
                )
            )
            self.assertEqual(res.status, OrderStatus.FILLED)

            lines = [json.loads(line) for line in jsonl_path.read_text(encoding="utf-8").splitlines()]
            self.assertGreaterEqual(len(lines), 2)
            self.assertEqual(lines[0]["correlation_id"], "corr-boot-audit")
            self.assertEqual(lines[0]["config_version"], cfg.config_version)

            with sqlite3.connect(sqlite_path) as conn:
                rows = conn.execute(
                    "SELECT event_type, correlation_id, outcome FROM oanda_audit_events ORDER BY id"
                ).fetchall()
            self.assertEqual(rows[0], ("BOOTSTRAP", "corr-boot-audit", "OK"))
            self.assertEqual(rows[-1], ("ORDER_SUBMITTED", "corr-ord-audit", "FILLED"))

    def test_end_to_end_portfolio_demo_and_disconnect_recovery_replay(self) -> None:
        report = asyncio.run(run_portfolio_demo(base_dir=ROOT))

        # Initial stream duplicate ignored
        self.assertEqual(report["initial_streams"]["transactions"]["duplicates"], 1)
        self.assertEqual(report["initial_gbpusd_exposure"]["gbpusd_net_units"], "25000")
        self.assertEqual(
            report["initial_gbpusd_exposure"]["estimated_wednesday_3x_financing_gbp"]["GBP_USD"],
            "-3.8014",
        )

        # Outage blocked order, catch-up reconciled, stale quote blocked
        self.assertEqual(
            report["disconnect_and_recovery"]["blocked_during_outage"]["rejection_code"],
            "STREAM_RECONCILIATION_REQUIRED",
        )
        self.assertTrue(report["disconnect_and_recovery"]["reconciliation"]["in_sync"])
        self.assertEqual(report["disconnect_and_recovery"]["reconciliation"]["new_transaction_id"], "105")
        self.assertEqual(
            report["disconnect_and_recovery"]["blocked_stale_quote"]["rejection_code"],
            "STALE_QUOTE",
        )

        # Final close & exact GBP P&L attribution:
        # Partial close (+33.6332) + Final close 15,000 * (1.28120 - 1.27420) / 1.28120 = +81.9544
        # Total realised trade P&L = 33.6332 + 81.9544 = 115.5876 GBP
        # Financing = -3.8014 GBP
        # Net total P&L = 111.7862 GBP -> Final balance = 50111.7862 GBP
        pnl = report["final_portfolio"]["pnl_attribution_gbp"]
        self.assertEqual(pnl["realised_trade_pnl"], "115.5876")
        self.assertEqual(pnl["financing_pnl"], "-3.8014")
        self.assertEqual(pnl["unrealised_pnl"], "0.0000")
        self.assertEqual(pnl["net_total_pnl"], "111.7862")
        self.assertEqual(report["final_portfolio"]["balance_gbp"], "50111.7862")
        self.assertEqual(report["final_portfolio"]["open_gbpusd_units"], "0")
        self.assertEqual(report["final_execution"]["ambiguous_retry_check"]["status"], "ALREADY_FILLED")

        rendered = format_demo_summary(report)
        self.assertIn("GBP/USD", rendered)
        self.assertIn("50111.7862", rendered)


if __name__ == "__main__":
    unittest.main()
