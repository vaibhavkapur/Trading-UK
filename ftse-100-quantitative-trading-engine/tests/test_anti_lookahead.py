"""Anti-lookahead and next-session execution causality tests."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal
import unittest

from ftse_quant.config import BacktestConfig, SignalConfig
from ftse_quant.data.store import PointInTimeStore
from ftse_quant.data.synthetic import generate_synthetic_ftse_dataset
from ftse_quant.engine import QuantitativeEngine
from ftse_quant.signals.pipeline import SignalPipeline


class TestAntiLookaheadAndCausality(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.dataset = generate_synthetic_ftse_dataset(seed=42)

    def test_future_price_perturbation_cannot_change_earlier_signals(self) -> None:
        cutoff = date(2022, 6, 15)

        with PointInTimeStore.from_dataset(self.dataset) as clean_store, PointInTimeStore.from_dataset(
            self.dataset
        ) as perturbed_store:
            # Severely perturb all prices strictly after cutoff
            mutated = perturbed_store.perturb_prices_after(cutoff, Decimal("3.75"))
            self.assertGreater(mutated, 1000)

            for strategy in ("momentum", "trend", "momentum_trend", "equal_weight"):
                pipeline = SignalPipeline(SignalConfig(strategy=strategy))
                clean_sigs = pipeline.generate_signals(clean_store, "SYNTH_FTSE100", cutoff)
                pert_sigs = pipeline.generate_signals(perturbed_store, "SYNTH_FTSE100", cutoff)
                self.assertEqual(
                    clean_sigs,
                    pert_sigs,
                    msg=f"Future price perturbation changed signals on {cutoff} for {strategy}!",
                )

            # Also verify a full backtest ending on cutoff produces identical NAV and fills
            cfg = BacktestConfig(start_date=date(2020, 1, 2), end_date=cutoff)
            res_clean = QuantitativeEngine(clean_store).run_backtest(cfg, correlation_id="causal-test", record_signals=True)
            res_pert = QuantitativeEngine(perturbed_store).run_backtest(cfg, correlation_id="causal-test", record_signals=True)

            self.assertEqual(res_clean.signals_by_date, res_pert.signals_by_date)
            self.assertEqual(res_clean.simulation.daily_states, res_pert.simulation.daily_states)
            self.assertEqual(res_clean.simulation.fills, res_pert.simulation.fills)

    def test_all_rebalance_fills_execute_strictly_next_session(self) -> None:
        with PointInTimeStore.from_dataset(self.dataset) as store:
            cfg = BacktestConfig(start_date=date(2020, 1, 2), end_date=date(2022, 12, 30))
            result = QuantitativeEngine(store).run_backtest(cfg)

            self.assertGreater(len(result.targets), 10)
            self.assertGreater(len(result.simulation.fills), 10)

            for target in result.targets:
                self.assertLess(
                    target.signal_date,
                    target.execution_date,
                    msg="Target allocation must schedule execution strictly after signal_date.",
                )

            # Map client_order_id prefix date to verify no same-day signal execution
            target_exec_dates = {t.execution_date for t in result.targets}
            for fill in result.simulation.fills:
                if fill.reason.value != "DELISTING_LIQUIDATION":
                    self.assertIn(fill.execution_date, target_exec_dates)


if __name__ == "__main__":
    unittest.main()
