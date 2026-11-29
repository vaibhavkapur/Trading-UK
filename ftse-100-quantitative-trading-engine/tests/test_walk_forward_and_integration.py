"""Integration tests for walk-forward validation, cost sensitivity, experiment registry, and CLI."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest

from ftse_quant.analytics.registry import ExperimentRegistry, RESEARCH_DISCLAIMER
from ftse_quant.analytics.walk_forward import (
    run_chronological_split,
    run_cost_sensitivity,
    run_walk_forward,
)
from ftse_quant.cli import main as cli_main
from ftse_quant.config import BacktestConfig, WalkForwardConfig
from ftse_quant.data.store import PointInTimeStore
from ftse_quant.data.synthetic import export_dataset_to_fixtures, generate_synthetic_ftse_dataset
from ftse_quant.engine import QuantitativeEngine


class TestWalkForwardAndIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.dataset = generate_synthetic_ftse_dataset(seed=42)
        cls.store = PointInTimeStore.from_dataset(cls.dataset)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.store.close()

    def test_chronological_split_strict_date_ordering(self) -> None:
        cfg = BacktestConfig(
            walk_forward=WalkForwardConfig(
                candidate_lookbacks=(63, 126),
                candidate_top_n=(6, 8),
            )
        )
        split = run_chronological_split(self.store, cfg)
        self.assertLess(split.train_range[1], split.validation_range[0])
        self.assertLess(split.validation_range[1], split.test_range[0])
        self.assertIn(split.selected_lookback_days, (63, 126))
        self.assertIn(split.selected_top_n, (6, 8))
        self.assertTrue(split.test_result.simulation.reconciliation.reconciled)
        self.assertIsNotNone(split.test_result.benchmark_comparison)

    def test_walk_forward_produces_non_overlapping_oos_folds(self) -> None:
        cfg = BacktestConfig(
            walk_forward=WalkForwardConfig(
                train_days=252,
                validation_days=126,
                test_days=126,
                step_days=126,
                expanding_train=True,
                candidate_lookbacks=(63, 126),
                candidate_top_n=(6, 8),
            )
        )
        wf = run_walk_forward(self.store, cfg)
        self.assertGreaterEqual(len(wf.folds), 3)

        for i in range(len(wf.folds)):
            f = wf.folds[i]
            self.assertLess(f.train_end, f.validation_start)
            self.assertLess(f.validation_end, f.test_start)
            if i > 0:
                # Non-overlapping chronological OOS test windows
                self.assertLess(wf.folds[i - 1].test_end, f.test_start)

    def test_cost_sensitivity_all_regimes_reconcile(self) -> None:
        cfg = BacktestConfig()
        rows = run_cost_sensitivity(self.store, cfg)
        self.assertEqual(len(rows), 4)
        for row in rows:
            self.assertTrue(row.reconciled, msg=f"Regime {row.regime_name} failed reconciliation")
        # Zero cost return >= high cost return
        self.assertGreater(rows[0].total_return, rows[-1].total_return)

    def test_experiment_registry_and_offline_cli_demo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fixtures_dir = tmp_path / "fixtures"
            reports_dir = tmp_path / "reports"
            export_dataset_to_fixtures(self.dataset, fixtures_dir)

            # Run full CLI demo offline without any external account or secrets
            rc = cli_main(
                [
                    "demo",
                    "--fixtures",
                    str(fixtures_dir),
                    "--output-dir",
                    str(reports_dir),
                ]
            )
            self.assertEqual(rc, 0)

            index_path = reports_dir / "registry_index.jsonl"
            self.assertTrue(index_path.exists())
            lines = [line for line in index_path.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(len(lines), 1)
            entry = json.loads(lines[0])
            self.assertTrue(entry["reconciled"])

            run_dir = Path(entry["report_path"]).parent
            manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["disclaimer"], RESEARCH_DISCLAIMER)
            self.assertTrue(manifest["provenance"]["is_synthetic"])
            self.assertTrue(manifest["reconciliation"]["reconciled"])
            self.assertTrue((run_dir / "equity_curve.csv").exists())
            self.assertTrue((run_dir / "trades.csv").exists())
            self.assertTrue((run_dir / "report.md").exists())


if __name__ == "__main__":
    unittest.main()
