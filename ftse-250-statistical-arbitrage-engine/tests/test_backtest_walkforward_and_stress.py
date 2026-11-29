"""Phase 4 integration and replay tests: walk-forward, regime-break stress, experiment publishing, CLI."""

from __future__ import annotations

from contextlib import redirect_stdout
from decimal import Decimal
import io
import json
from pathlib import Path
import tempfile
import unittest

from ftse250_statarb.cli import main as cli_main
from ftse250_statarb.config import load_config
from ftse250_statarb.data.store import MarketDataStore
from ftse250_statarb.evaluation.experiments import (
    run_full_evaluation,
    run_regime_break_stress,
    run_walk_forward,
)
from ftse250_statarb.models import q_cash

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = ROOT / "fixtures" / "ftse250_synthetic_v1"
DEFAULT_CONFIG = ROOT / "configs" / "default.json"


class TestIntegrationWalkForwardAndStress(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = load_config(DEFAULT_CONFIG)
        self.store = MarketDataStore.from_fixture_dir(FIXTURE_DIR)

    def tearDown(self) -> None:
        self.store.close()

    def test_regime_break_risk_controls_reduce_loss_and_exposure(self) -> None:
        comp = run_regime_break_stress(self.store, self.cfg, pair_legs=("CRFT", "DRVN"))
        # Risk controls must meaningfully mitigate regime-break tail loss and exposure
        self.assertGreater(comp.risk_controlled.net_pnl_gbp, comp.uncontrolled.net_pnl_gbp)
        self.assertGreater(comp.net_pnl_improvement_gbp, Decimal("5000.00"))
        self.assertLess(comp.risk_controlled.max_drawdown_pct, comp.uncontrolled.max_drawdown_pct)
        self.assertLess(
            comp.risk_controlled_avg_gross_post_break_gbp,
            comp.uncontrolled_avg_gross_post_break_gbp,
        )
        self.assertGreaterEqual(comp.risk_controlled.stop_loss_exits, 1)
        self.assertGreaterEqual(comp.pair_halted_events, 1)

    def test_walk_forward_strict_temporal_isolation_and_accounting(self) -> None:
        folds = run_walk_forward(self.store, self.cfg)
        self.assertGreaterEqual(len(folds), 3)
        for fold in folds:
            self.assertLess(fold.train_start, fold.train_end)
            self.assertLess(fold.train_end, fold.test_start)
            self.assertLess(fold.test_start, fold.test_end)
            m = fold.metrics
            self.assertEqual(
                q_cash(m.ending_equity_gbp - m.initial_capital_gbp),
                m.net_pnl_gbp,
            )
            self.assertEqual(m.baseline_no_trade_net_pnl_gbp, Decimal("0.00"))
            self.assertEqual(m.excess_vs_no_trade_gbp, m.net_pnl_gbp)

    def test_full_evaluation_publishes_failed_rejected_and_successful_experiments(self) -> None:
        report = run_full_evaluation(self.store, self.cfg)
        statuses = {exp.status for exp in report.experiments}
        self.assertIn("PASSED", statuses)
        self.assertIn("FAILED", statuses)
        self.assertIn("STRESS_CONTAINED", statuses)
        self.assertIn("REJECTED", statuses)

        # Stable replay must exercise the deterministic partial-fill leg-risk recovery
        self.assertGreaterEqual(report.stable_pair_replay.leg_risk_alerts, 1)
        self.assertEqual(
            report.stable_pair_replay.leg_risk_alerts,
            report.stable_pair_replay.leg_risk_recoveries,
        )

    def test_offline_cli_demo_end_to_end_without_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            json_out = Path(tmp) / "report.json"
            md_out = Path(tmp) / "report.md"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_main([
                    "--config",
                    str(DEFAULT_CONFIG),
                    "demo",
                    "--json-out",
                    str(json_out),
                    "--md-out",
                    str(md_out),
                ])
            self.assertEqual(rc, 0)
            self.assertIn("Offline Evaluation Report", buf.getvalue())
            self.assertTrue(json_out.exists())
            self.assertTrue(md_out.exists())
            payload = json.loads(json_out.read_text(encoding="utf-8"))
            self.assertEqual(payload["dataset_id"], "ftse250_synthetic_v1")
            self.assertIn("regime_break_stress", payload)
            self.assertIn("walk_forward_folds", payload)


if __name__ == "__main__":
    unittest.main()
