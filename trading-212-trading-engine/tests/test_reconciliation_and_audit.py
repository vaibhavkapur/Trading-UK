"""Tests for portfolio valuation, 3-way cash reconciliation, and redacted audit export."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from t212_engine.config import EngineConfig
from t212_engine.security import REDACTED_VALUE
from t212_engine.service import Trading212EngineService

CONFIG_PATH = Path(__file__).resolve().parents[1] / "configs" / "default.json"


class ReconciliationAndAuditTests(unittest.TestCase):
    def _make_service(self) -> Trading212EngineService:
        fixed_now = datetime(2026, 11, 28, 10, 0, 0, tzinfo=timezone.utc)
        cfg = EngineConfig.from_file(CONFIG_PATH)
        return Trading212EngineService(cfg, sleeper=lambda _: None, now_utc=lambda: fixed_now)

    def test_initial_and_post_trade_cash_reconciliation_exact(self) -> None:
        svc = self._make_service()
        self.addCleanup(svc.close)

        initial = svc.reconcile_cash()
        self.assertTrue(initial.is_reconciled, initial.discrepancies)
        self.assertEqual(initial.total_diff, Decimal("0.00"))
        self.assertEqual(initial.invested_diff, Decimal("0.00"))
        self.assertEqual(initial.ppl_diff, Decimal("0.00"))
        self.assertEqual(initial.free_cash_diff, Decimal("0.00"))

        # Execute GBX market buy (with 0.5% stamp duty) + USD market buy (with 0.15% FX fee) + limit buy
        svc.submit_order(ticker="AZNl_EQ", side="BUY", order_type="MARKET", quantity="2")
        svc.submit_order(ticker="AAPL_US_EQ", side="BUY", order_type="MARKET", quantity="1")
        lim = svc.submit_order(
            ticker="VUAGl_EQ",
            side="BUY",
            order_type="LIMIT",
            quantity="3",
            limit_price="84.00",
        )
        assert lim.broker_order is not None
        svc.cancel_order(lim.broker_order.order_id)

        after = svc.reconcile_cash()
        self.assertTrue(after.is_reconciled, after.discrepancies)
        self.assertGreater(after.total_taxes_and_fees, initial.total_taxes_and_fees)

        summary = svc.get_portfolio_summary()
        self.assertEqual(len(summary.positions), 3)
        self.assertEqual(summary.account_currency, "GBP")

    def test_cash_reconciliation_detects_discrepancy(self) -> None:
        svc = self._make_service()
        self.addCleanup(svc.close)
        assert svc.offline_broker is not None

        # Corrupt broker free cash by £25.00 without ledger transaction
        svc.offline_broker.cash["free"] = float(Decimal(str(svc.offline_broker.cash["free"])) + Decimal("25.00"))
        report = svc.reconcile_cash()
        self.assertFalse(report.is_reconciled)
        self.assertTrue(any("Free cash ledger mismatch" in msg for msg in report.discrepancies))

    def test_audit_export_includes_correlation_and_redacts_secrets(self) -> None:
        svc = self._make_service()
        self.addCleanup(svc.close)

        svc.journal.record_audit(
            correlation_id="corr-secret-test",
            config_version=svc.config.config_version,
            event_type="manual_check",
            inputs={"Authorization": "Basic secret123", "api_secret": "top-secret"},
            outcome={"ok": True},
        )
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "audit.jsonl"
            info = svc.export_audit_records(out_path)
            self.assertEqual(info["exported_events"], 1)
            raw_text = out_path.read_text(encoding="utf-8")
            self.assertNotIn("secret123", raw_text)
            self.assertNotIn("top-secret", raw_text)
            parsed = json.loads(raw_text.strip())
            self.assertEqual(parsed["correlation_id"], "corr-secret-test")
            self.assertEqual(parsed["config_version"], svc.config.config_version)
            self.assertEqual(parsed["inputs"]["Authorization"], REDACTED_VALUE)
            self.assertEqual(parsed["inputs"]["api_secret"], REDACTED_VALUE)


if __name__ == "__main__":
    unittest.main()
