"""End-to-end TCP, Restart Recovery, Fault Injection, and TLS 1.2+ integration tests."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from fix_gateway.cli import run_portfolio_demo
from fix_gateway.counterparty.simulator import MockCounterparty
from fix_gateway.gateway import OrderExecutionGateway
from fix_gateway.observability.metrics import GatewayMetrics
from fix_gateway.observability.trace import ProtocolTracer
from fix_gateway.oms.models import (
    ControlConfig,
    MarketReferenceSnapshot,
    NewOrderRequest,
    OrderCancelInput,
)
from fix_gateway.protocol.constants import OrdStatus, OrdType, Side
from fix_gateway.protocol.dictionary import DataDictionary
from fix_gateway.storage.sqlite_store import SqliteGatewayStore
from fix_gateway.transport.tls import TlsConfig


class TestIntegrationAndTls(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.dictionary = DataDictionary.from_xml(PROJECT_ROOT / "configs" / "FIX44.xml")
        cls.demo_fixture = json.loads(
            (PROJECT_ROOT / "fixtures" / "demo_orders.json").read_text(encoding="utf-8")
        )

    def _fresh_market_ref(self) -> MarketReferenceSnapshot:
        return MarketReferenceSnapshot.from_json_file(
            PROJECT_ROOT / "fixtures" / "market_reference.json",
            as_of_override=datetime.now(timezone.utc),
        )

    def test_end_to_end_portfolio_demo_scenario(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            summary = run_portfolio_demo(
                project_root=PROJECT_ROOT,
                runtime_dir=Path(tmpdir) / "demo",
                keep_artifacts=False,
            )
            self.assertEqual(len(summary["orders"]), 5)
            by_id = {o["cl_ord_id"]: o for o in summary["orders"]}
            self.assertEqual(by_id["ORD-DEMO-001"]["ord_status"], OrdStatus.CANCELED)
            self.assertEqual(by_id["ORD-DEMO-001"]["cum_qty"], Decimal("400"))
            self.assertEqual(by_id["ORD-DEMO-002"]["ord_status"], OrdStatus.FILLED)
            self.assertEqual(by_id["ORD-DEMO-002"]["cum_qty"], Decimal("2000"))
            self.assertEqual(by_id["ORD-DEMO-003"]["ord_status"], OrdStatus.CANCELED)
            self.assertEqual(by_id["ORD-DEMO-003"]["cum_qty"], Decimal("1500"))
            self.assertEqual(by_id["ORD-DEMO-004"]["ord_status"], OrdStatus.REJECTED)
            self.assertEqual(by_id["ORD-DEMO-GAP-005"]["ord_status"], OrdStatus.FILLED)
            self.assertGreaterEqual(
                summary["metrics"]["counters"].get("oms.duplicate_exec_id_suppressed", 0), 1
            )
            self.assertGreaterEqual(
                summary["metrics"]["counters"].get("session.sequence_gaps_detected", 0), 2
            )

    def test_counterparty_restart_preserves_session_sequence_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            init_db = tmp / "init.db"
            acc_db = tmp / "acc.db"
            market_ref = self._fresh_market_ref()
            ref_prices = {s: i.reference_price for s, i in market_ref.instruments.items()}
            rules = self.demo_fixture["venue_rules"]
            ctrl = ControlConfig(config_version="1.0.0-restart-test")

            acc_store1 = SqliteGatewayStore(acc_db)
            init_store1 = SqliteGatewayStore(init_db)
            cp1 = MockCounterparty(
                host="127.0.0.1",
                port=0,
                sender_comp_id="SIM_LSE",
                target_comp_id="UK_OMS",
                dictionary=self.dictionary,
                store=acc_store1,
                venue_rules=rules,
                reference_prices=ref_prices,
            )
            cp1.start()
            gw1 = OrderExecutionGateway(
                host="127.0.0.1",
                port=cp1.port,
                sender_comp_id="UK_OMS",
                target_comp_id="SIM_LSE",
                dictionary=self.dictionary,
                store=init_store1,
                control_config=ctrl,
                market_ref=market_ref,
            )
            try:
                self.assertTrue(gw1.connect(reset_seq_num=True))
                gw1.submit_order(
                    NewOrderRequest(
                        cl_ord_id="ORD-RST-1",
                        symbol="BARC.L",
                        side=Side.BUY,
                        ord_type=OrdType.LIMIT,
                        order_qty=Decimal("200"),
                        price=Decimal("2.48"),
                        currency="GBP",
                    )
                )
                filled = gw1.wait_for_order_status("ORD-RST-1", {OrdStatus.FILLED})
                self.assertIsNotNone(filled)
                self.assertEqual(filled.ord_status, OrdStatus.FILLED)
                seq_out_before = gw1.session.next_out_seq
                gw1.logout_and_close("Planned restart")
            finally:
                cp1.stop()
                acc_store1.close()
                init_store1.close()

            # Restart BOTH counterparty and initiator from their SQLite stores without resetting seqs
            acc_store2 = SqliteGatewayStore(acc_db)
            init_store2 = SqliteGatewayStore(init_db)
            cp2 = MockCounterparty(
                host="127.0.0.1",
                port=0,
                sender_comp_id="SIM_LSE",
                target_comp_id="UK_OMS",
                dictionary=self.dictionary,
                store=acc_store2,
                venue_rules=rules,
                reference_prices=ref_prices,
            )
            cp2.start()
            gw2 = OrderExecutionGateway(
                host="127.0.0.1",
                port=cp2.port,
                sender_comp_id="UK_OMS",
                target_comp_id="SIM_LSE",
                dictionary=self.dictionary,
                store=init_store2,
                control_config=ctrl,
                market_ref=market_ref,
            )
            try:
                self.assertGreater(gw2.session.next_out_seq, seq_out_before)
                self.assertTrue(gw2.connect(reset_seq_num=False))
                gw2.submit_order(
                    NewOrderRequest(
                        cl_ord_id="ORD-RST-2",
                        symbol="VOD.L",
                        side=Side.BUY,
                        ord_type=OrdType.LIMIT,
                        order_qty=Decimal("300"),
                        price=Decimal("0.72"),
                        currency="GBP",
                    )
                )
                ack = gw2.wait_for_order_status("ORD-RST-2", {OrdStatus.NEW})
                self.assertIsNotNone(ack)
                self.assertEqual(ack.ord_status, OrdStatus.NEW)
                gw2.cancel_order(
                    OrderCancelInput(
                        cl_ord_id="CXL-RST-2",
                        orig_cl_ord_id="ORD-RST-2",
                        symbol="VOD.L",
                        side=Side.BUY,
                        order_qty=Decimal("300"),
                    )
                )
                cxl = gw2.wait_for_order_status("ORD-RST-2", {OrdStatus.CANCELED})
                self.assertEqual(cxl.ord_status, OrdStatus.CANCELED)
                gw2.logout_and_close("Done")
            finally:
                cp2.stop()
                acc_store2.close()
                init_store2.close()

    def test_tls_encrypted_fix_session_and_prometheus_metrics(self) -> None:
        openssl_bin = shutil.which("openssl")
        if not openssl_bin:
            self.skipTest("openssl binary not available in environment")

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            cert_path = tmp / "server.pem"
            key_path = tmp / "server.key"
            subprocess.run(
                [
                    openssl_bin,
                    "req",
                    "-x509",
                    "-newkey",
                    "rsa:2048",
                    "-keyout",
                    str(key_path),
                    "-out",
                    str(cert_path),
                    "-days",
                    "1",
                    "-nodes",
                    "-subj",
                    "/CN=localhost",
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

            server_tls = TlsConfig(
                enabled=True,
                server_cert_path=str(cert_path),
                server_key_path=str(key_path),
            )
            client_tls = TlsConfig(
                enabled=True,
                ca_cert_path=str(cert_path),
                check_hostname=False,
                server_hostname="localhost",
            )

            market_ref = self._fresh_market_ref()
            ref_prices = {s: i.reference_price for s, i in market_ref.instruments.items()}
            metrics = GatewayMetrics()
            tracer = ProtocolTracer(trace_path=tmp / "tls_trace.jsonl")
            acc_store = SqliteGatewayStore(tmp / "acc.db")
            init_store = SqliteGatewayStore(tmp / "init.db")

            cp = MockCounterparty(
                host="127.0.0.1",
                port=0,
                sender_comp_id="SIM_TLS_VENUE",
                target_comp_id="UK_TLS_OMS",
                dictionary=self.dictionary,
                store=acc_store,
                venue_rules=self.demo_fixture["venue_rules"],
                reference_prices=ref_prices,
                tls_config=server_tls,
                tracer=tracer,
                metrics=metrics,
            )
            cp.start()
            gw = OrderExecutionGateway(
                host="127.0.0.1",
                port=cp.port,
                sender_comp_id="UK_TLS_OMS",
                target_comp_id="SIM_TLS_VENUE",
                dictionary=self.dictionary,
                store=init_store,
                control_config=ControlConfig(config_version="1.0.0-tls-test"),
                market_ref=market_ref,
                tls_config=client_tls,
                tracer=tracer,
                metrics=metrics,
            )
            try:
                self.assertTrue(gw.connect(reset_seq_num=True))
                res = gw.submit_order(
                    NewOrderRequest(
                        cl_ord_id="ORD-TLS-1",
                        symbol="BARC.L",
                        side=Side.BUY,
                        ord_type=OrdType.LIMIT,
                        order_qty=Decimal("500"),
                        price=Decimal("2.48"),
                        currency="GBP",
                    )
                )
                self.assertTrue(res.accepted)
                filled = gw.wait_for_order_status("ORD-TLS-1", {OrdStatus.FILLED})
                self.assertIsNotNone(filled)
                self.assertEqual(filled.ord_status, OrdStatus.FILLED)
                gw.logout_and_close("TLS test done")

                prom_text = metrics.to_prometheus_text()
                self.assertIn("fix_gateway_oms_orders_filled", prom_text)
                self.assertIn("fix_gateway_rtt_samples", prom_text)
                self.assertTrue((tmp / "tls_trace.jsonl").exists())
            finally:
                cp.stop()
                acc_store.close()
                init_store.close()


if __name__ == "__main__":
    unittest.main()
