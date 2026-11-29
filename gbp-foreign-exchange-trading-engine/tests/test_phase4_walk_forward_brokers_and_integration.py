from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from gbp_fx.analytics.metrics import compute_performance_metrics
from gbp_fx.analytics.registry import ExperimentRegistry
from gbp_fx.analytics.walk_forward import run_cost_sensitivity, run_walk_forward
from gbp_fx.api.server import create_api_payloads
from gbp_fx.cli import main as cli_main
from gbp_fx.config import EngineConfig
from gbp_fx.data.store import FXQuoteStore
from gbp_fx.data.synthetic import generate_synthetic_fx_fixtures
from gbp_fx.execution.brokers import OandaPracticeAdapter, OandaPracticeConfig
from gbp_fx.execution.simulator import FXBacktestSimulator
from gbp_fx.models import OrderIntent, OrderSide


class TestPhase4WalkForwardBrokersAndIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.fixture_dir = self.tmp_path / "fixtures"
        self.report_dir = self.tmp_path / "reports"
        generate_synthetic_fx_fixtures(
            self.fixture_dir,
            seed=42,
            start_date="2023-06-01",
            end_date="2024-06-28",
        )
        self.config = EngineConfig(
            fixture_dir=str(self.fixture_dir),
            report_dir=str(self.report_dir),
        )
        self.store = FXQuoteStore()
        self.store.load_fixture_directory(self.fixture_dir)

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def test_walk_forward_chronological_folds_and_cost_sensitivity(self) -> None:
        wf = run_walk_forward(self.config, self.store, strategy="hybrid_regime", num_folds=3)
        self.assertEqual(len(wf.folds), 3)
        # Ensure strict chronological non-overlapping OOS folds
        for i in range(len(wf.folds)):
            self.assertLess(wf.folds[i].train_end_utc, wf.folds[i].oos_start_utc)
            if i > 0:
                self.assertLess(wf.folds[i - 1].oos_end_utc, wf.folds[i].oos_start_utc)

        sens = run_cost_sensitivity(self.config, self.store, strategy="hybrid_regime")
        self.assertEqual([r.regime_name for r in sens], [
            "zero_cost",
            "institutional_tight",
            "retail_base",
            "stressed_wide",
        ])
        for row in sens:
            self.assertEqual(row.metrics.cash_discrepancy_gbp, Decimal("0.00"))
        # Zero-cost regime outperforms stressed-wide regime
        self.assertGreater(sens[0].metrics.total_return, sens[-1].metrics.total_return)

    def test_experiment_registry_publishes_all_artifacts(self) -> None:
        sim = FXBacktestSimulator(self.config)
        res = sim.run(self.store, strategy="trend_following", correlation_id="test-reg-001")
        metrics = compute_performance_metrics(res)
        registry = ExperimentRegistry(self.report_dir)
        out_dir = registry.publish_run(
            config=self.config,
            dataset_metadata=self.store.metadata,
            primary_result=res,
            primary_metrics=metrics,
            strategy_comparison=[metrics],
        )
        for fname in (
            "manifest.json",
            "report.md",
            "equity_curve.csv",
            "trades.csv",
            "currency_exposure.csv",
        ):
            self.assertTrue((out_dir / fname).exists(), f"Missing artifact: {fname}")
        self.assertTrue((self.report_dir / "registry_index.jsonl").exists())

        manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["correlation_id"], "test-reg-001")
        self.assertIn("synthetic", manifest["disclaimer"].lower())

    def test_oanda_practice_adapter_blocks_live_host_and_supports_mock_practice(self) -> None:
        # Live host MUST be rejected unconditionally
        with self.assertRaises(PermissionError):
            OandaPracticeAdapter(OandaPracticeConfig(base_url="https://api-fxtrade.oanda.com"))

        # Plain HTTP MUST be rejected
        with self.assertRaises(ValueError):
            OandaPracticeAdapter(OandaPracticeConfig(base_url="http://api-fxpractice.oanda.com"))

        # Missing env vars -> clear RuntimeError
        adapter_no_creds = OandaPracticeAdapter(OandaPracticeConfig())
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(RuntimeError):
                adapter_no_creds.get_account_summary()

        # Practice host with injected mock HTTP transport
        captured = {}

        def fake_http(method, url, headers, payload):
            captured["method"] = method
            captured["url"] = url
            captured["headers"] = headers
            captured["payload"] = payload
            return {"orderFillTransaction": {"id": "OANDA-PRAC-101"}, "api_token": "leak-test"}

        adapter = OandaPracticeAdapter(OandaPracticeConfig(), http_fn=fake_http)
        intent = OrderIntent(
            client_order_id="prac-ord-001",
            correlation_id="corr-prac",
            pair="GBP/USD",
            side=OrderSide.BUY,
            units=Decimal("10000"),
            timestamp_utc=datetime(2024, 6, 12, 13, 0, tzinfo=timezone.utc),
            strategy="trend_following",
        )
        with mock.patch.dict(
            os.environ,
            {
                "OANDA_PRACTICE_ACCOUNT_ID": "101-004-DEMO-001",
                "OANDA_PRACTICE_API_TOKEN": "demo-practice-token",
            },
        ):
            resp = adapter.submit_practice_market_order(intent)

        self.assertEqual(captured["method"], "POST")
        self.assertIn("api-fxpractice.oanda.com/v3/accounts/101-004-DEMO-001/orders", captured["url"])
        self.assertEqual(captured["payload"]["order"]["instrument"], "GBP_USD")
        self.assertEqual(captured["payload"]["order"]["clientExtensions"]["id"], "prac-ord-001")
        # Returned response redacts secret-like fields
        self.assertEqual(resp["api_token"], "***REDACTED***")

    def test_api_payloads_and_cli_backtest(self) -> None:
        payloads = create_api_payloads(self.config, strategy="mean_reversion")
        self.assertEqual(payloads["/health"]["status"], "ok")
        self.assertTrue(payloads["/summary"]["reconciliation_ok"])
        self.assertIn("currency_exposures", payloads["/exposure"])

        cfg_file = self.tmp_path / "cfg.json"
        cfg_file.write_text(
            json.dumps(
                {
                    "fixture_dir": str(self.fixture_dir),
                    "report_dir": str(self.report_dir),
                }
            ),
            encoding="utf-8",
        )
        rc = cli_main(["backtest", "--config", str(cfg_file), "--strategy", "trend_following"])
        self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
