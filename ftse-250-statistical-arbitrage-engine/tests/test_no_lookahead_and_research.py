"""Phase 2 tests: strict no-lookahead guarantees, cointegration, and multiple-testing controls."""

from __future__ import annotations

from decimal import Decimal
import math
from pathlib import Path
import random
import unittest

from ftse250_statarb.config import load_config
from ftse250_statarb.data.store import MarketDataStore
from ftse250_statarb.models import MarketBar
from ftse250_statarb.research.selection import (
    compute_causal_rolling_estimates,
    select_pairs_on_training_window,
)
from ftse250_statarb.research.stats import (
    adjust_pvalues,
    engle_granger_coint,
    estimate_half_life,
)

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = ROOT / "fixtures" / "ftse250_synthetic_v1"
DEFAULT_CONFIG = ROOT / "configs" / "default.json"


class TestNoLookaheadAndResearch(unittest.TestCase):
    def test_no_future_observations_in_pair_selection_and_zscore(self) -> None:
        """Mutating or truncating ALL data after cutoff_date must not change outputs <= cutoff_date."""
        cfg = load_config(DEFAULT_CONFIG)
        full_store = MarketDataStore.from_fixture_dir(FIXTURE_DIR)
        try:
            dates = full_store.trading_dates
            cutoff_date = dates[159]
            truncated_store = full_store.slice_until(cutoff_date)

            # Also construct an adversarially tampered store where every bar AFTER cutoff_date
            # is multiplied by 10x to catch any subtle future leakage.
            tampered_bars = []
            for d in dates:
                for sym in full_store.symbols:
                    b = full_store.get_bar(d, sym)
                    if b is None:
                        continue
                    if d > cutoff_date:
                        tampered_bars.append(
                            MarketBar(
                                trade_date=b.trade_date,
                                as_of_ts=b.as_of_ts,
                                symbol=b.symbol,
                                raw_open_gbp=b.raw_open_gbp * Decimal("10"),
                                raw_close_gbp=b.raw_close_gbp * Decimal("10"),
                                adj_open_gbp=b.adj_open_gbp * Decimal("10"),
                                adj_close_gbp=b.adj_close_gbp * Decimal("10"),
                                volume_shares=b.volume_shares,
                                adv_20d_gbp=b.adv_20d_gbp,
                                bid_ask_spread_bps=b.bid_ask_spread_bps,
                                is_stale=b.is_stale,
                                stale_days=b.stale_days,
                            )
                        )
                    else:
                        tampered_bars.append(b)

            tampered_store = MarketDataStore(
                provenance=full_store.provenance,
                instruments=[full_store.get_instrument(s) for s in full_store.symbols],
                memberships=full_store._memberships,
                corporate_actions=full_store.get_corporate_actions(),
                bars=tampered_bars,
                borrow_quotes=list(full_store._borrow_by_key.values()),
                scenario_markers=full_store.scenario_markers,
                prefer_duckdb=False,
            )

            try:
                # 1. Pair selection strictly identical across full, truncated, and tampered stores
                sel_full = select_pairs_on_training_window(full_store, cfg, dates[0], cutoff_date)
                sel_trunc = select_pairs_on_training_window(truncated_store, cfg, dates[0], cutoff_date)
                sel_tamp = select_pairs_on_training_window(tampered_store, cfg, dates[0], cutoff_date)
                self.assertEqual(sel_full, sel_trunc)
                self.assertEqual(sel_full, sel_tamp)

                # 2. Rolling z-score strictly identical up to cutoff_date
                eval_start = dates[80]
                roll_full = compute_causal_rolling_estimates(
                    full_store, "ALBN", "BRMR", 60, eval_start, cutoff_date
                )
                roll_trunc = compute_causal_rolling_estimates(
                    truncated_store, "ALBN", "BRMR", 60, eval_start, cutoff_date
                )
                roll_tamp = compute_causal_rolling_estimates(
                    tampered_store, "ALBN", "BRMR", 60, eval_start, cutoff_date
                )
                self.assertEqual(roll_full, roll_trunc)
                self.assertEqual(roll_full, roll_tamp)

                # 3. Every rolling estimate window ends STRICTLY before trade_date
                for d, est in roll_full.items():
                    self.assertLess(est.window_end, d)
            finally:
                truncated_store.close()
                tampered_store.close()
        finally:
            full_store.close()

    def test_cointegration_separates_mean_reverting_from_random_walks(self) -> None:
        rng = random.Random(777)
        n = 250
        x = [0.0]
        s = [0.0]
        rw = [0.0]
        for _ in range(1, n):
            x.append(x[-1] + 0.015 * rng.gauss(0.0, 1.0))
            s.append(0.75 * s[-1] + 0.01 * rng.gauss(0.0, 1.0))
            rw.append(rw[-1] + 0.015 * rng.gauss(0.0, 1.0))
        y_coint = [0.5 + 1.2 * xi + si for xi, si in zip(x, s)]

        res_coint = engle_granger_coint(y_coint, x, max_lags=2, prefer_statsmodels=False)
        res_indep = engle_granger_coint(rw, x, max_lags=2, prefer_statsmodels=False)

        self.assertAlmostEqual(res_coint.beta, 1.2, delta=0.10)
        self.assertLess(res_coint.pvalue, 0.01)
        hl = estimate_half_life(res_coint.residuals)
        self.assertGreater(hl, 1.0)
        self.assertLess(hl, 10.0)
        self.assertGreater(res_indep.pvalue, 0.15)

    def test_multiple_testing_adjustments_monotonicity(self) -> None:
        raw = [0.002, 0.015, 0.045, 0.20, 0.80]
        none_p = adjust_pvalues(raw, "none")
        bh_p = adjust_pvalues(raw, "benjamini_hochberg")
        bonf_p = adjust_pvalues(raw, "bonferroni")

        for r, b, f in zip(none_p, bh_p, bonf_p):
            self.assertLessEqual(r, b + 1e-12)
            self.assertLessEqual(b, f + 1e-12)
            self.assertLessEqual(f, 1.0)


if __name__ == "__main__":
    unittest.main()
