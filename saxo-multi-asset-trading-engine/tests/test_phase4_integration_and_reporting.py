"""Phase 4 integration tests: SIM-enabled ETF asset class, full demo, CLI, and artifact checks."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from saxo_engine.cli import main as cli_main
from saxo_engine.config import EngineConfig
from saxo_engine.domain.models import AssetType, InstrumentKey, OrderIntent, OrderSide, OrderStatus, OrderType
from saxo_engine.domain.money import ManualClock
from saxo_engine.engine import SaxoTradingEngine, run_portfolio_demo

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = PROJECT_ROOT / "configs" / "sim_config.json"


class TestPhase4IntegrationAndReporting(unittest.TestCase):
    def test_second_sim_supported_asset_class_etf_executes_and_reconciles(self) -> None:
        clock = ManualClock(datetime(2026, 11, 28, 9, 0, 0, tzinfo=timezone.utc))
        engine = SaxoTradingEngine(config=EngineConfig.from_file(CONFIG_PATH), clock=clock)
        isf_etf = InstrumentKey(211, AssetType.ETF)

        engine.streaming.connect()
        book = engine.streaming.subscribe("sub-etf-isf", isf_etf)
        self.assertTrue(book.is_synthetic)
        self.assertEqual(book.source, "FIXTURE_FALLBACK")

        order = engine.oms.submit_order(
            OrderIntent(
                account_key="ACC_EQUITY_CASH_02",
                instrument_key=isf_etf,
                side=OrderSide.BUY,
                quantity=Decimal("200"),
                order_type=OrderType.MARKET,
                external_reference="ETF-TEST-001",
            )
        )
        self.assertEqual(order.status, OrderStatus.FILLED)
        self.assertEqual(order.average_fill_price, Decimal("8.15"))

        recon = engine.oms.reconcile_account("ACC_EQUITY_CASH_02")
        self.assertTrue(recon.is_clean)
        positions = engine.rest_adapter.get_net_positions("ACC_EQUITY_CASH_02", correlation_id="pos")
        self.assertEqual(len(positions), 1)
        self.assertEqual(positions[0].instrument_key, isf_etf)
        self.assertEqual(positions[0].net_quantity, Decimal("200"))

        # Verify exact penny-accurate equity conservation: 50000 - 3.00 comm - (200 * 0.005 half-spread = 1.00) = 49996.00
        bal = engine.rest_adapter.get_account_balances("ACC_EQUITY_CASH_02", correlation_id="bal")
        self.assertEqual(bal.total_cash_base_ccy, Decimal("48367.00"))
        self.assertEqual(bal.positions_market_value_base_ccy, Decimal("1629.00"))
        self.assertEqual(bal.total_equity_base_ccy, Decimal("49996.00"))

    def test_offline_portfolio_demo_generates_complete_clean_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "demo_out"
            report = run_portfolio_demo(CONFIG_PATH, out_dir)

            self.assertEqual(report["metadata"]["environment"], "SIM")
            self.assertEqual(report["metadata"]["transport_mode"], "local_mock")
            self.assertEqual(report["auth_lifecycle"]["refresh_count"], 1)
            self.assertEqual(report["streaming_summary"]["reset_count"], 1)
            self.assertEqual(report["streaming_summary"]["reconnect_count"], 1)

            # Both active accounts reconcile cleanly
            self.assertEqual(len(report["reconciliations"]), 2)
            for rec in report["reconciliations"]:
                self.assertTrue(rec["is_clean"])

            # Verify all expected artifacts exist and are well-formed
            expected_files = [
                out_dir / "portfolio_report.json",
                out_dir / "portfolio_report.md",
                out_dir / "stream_recovery_trace.json",
                out_dir / "audit_trail.jsonl",
                out_dir / "demo_oms.sqlite3",
            ]
            for fpath in expected_files:
                self.assertTrue(fpath.exists(), f"Missing artifact: {fpath}")

            # Verify zero raw token leakage in audit trail or report
            audit_text = (out_dir / "audit_trail.jsonl").read_text(encoding="utf-8")
            report_text = (out_dir / "portfolio_report.json").read_text(encoding="utf-8")
            for secret in ("sim-local-mock-token-v1", "sim-local-mock-refresh-v1"):
                self.assertNotIn(secret, audit_text)
                self.assertNotIn(secret, report_text)

            # Verify JSONL audit lines parse cleanly
            lines = [line for line in audit_text.splitlines() if line.strip()]
            self.assertGreater(len(lines), 10)
            for line in lines:
                parsed = json.loads(line)
                self.assertIn("correlation_id", parsed)
                self.assertEqual(parsed["config_version"], "1.0.0")

    def test_cli_validate_config_and_demo(self) -> None:
        self.assertEqual(cli_main(["validate-config", "--config", str(CONFIG_PATH)]), 0)
        with tempfile.TemporaryDirectory() as tmpdir:
            rc = cli_main(["demo", "--config", str(CONFIG_PATH), "--output-dir", tmpdir])
            self.assertEqual(rc, 0)
            self.assertTrue((Path(tmpdir) / "portfolio_report.md").exists())


if __name__ == "__main__":
    unittest.main()
