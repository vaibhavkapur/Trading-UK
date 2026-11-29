"""Training-window pair selection and strictly causal rolling hedge-ratio / z-score engine."""

from __future__ import annotations

from datetime import date
import math
from typing import Dict, List, Optional, Sequence, Tuple

from ..config import EngineConfig
from ..controls.filters import check_training_window_eligibility
from ..data.store import MarketDataStore
from ..models import PairCandidate, RollingEstimate
from .stats import (
    adjust_pvalues,
    engle_granger_coint,
    estimate_half_life,
    ols_simple,
    pearson_correlation,
)


def select_pairs_on_training_window(
    store: MarketDataStore,
    config: EngineConfig,
    train_start: date,
    train_end: date,
    multiple_testing_override: Optional[str] = None,
    prefer_statsmodels: bool = True,
) -> List[PairCandidate]:
    """Evaluate all candidate pairs strictly on [train_start, train_end].

    Guarantees:
    - Zero future observations beyond `train_end` are read.
    - Point-in-time index constituency is enforced as of `train_end`.
    - Both liquidity and borrow eligibility are checked on the training window.
    - Multiple-testing adjustment (Bonferroni or Benjamini-Hochberg) is applied
      across all statistically tested pairs before final selection.
    """
    rcfg = config.research
    method = multiple_testing_override or rcfg.multiple_testing_method
    symbols = store.symbols

    # Build candidate symbol pairs
    raw_pairs: List[Tuple[str, str, str]] = []
    for i in range(len(symbols)):
        for j in range(i + 1, len(symbols)):
            sym_a = symbols[i]
            sym_b = symbols[j]
            inst_a = store.get_instrument(sym_a)
            inst_b = store.get_instrument(sym_b)
            if rcfg.same_sector_only and inst_a.sector != inst_b.sector:
                continue
            raw_pairs.append((sym_a, sym_b, inst_a.sector))

    prelim: List[Dict[str, object]] = []
    tested_indices: List[int] = []
    tested_pvalues: List[float] = []

    for sym_a, sym_b, sector in raw_pairs:
        reasons: List[str] = []

        # Point-in-time universe, liquidity, and borrow eligibility on training window
        elig_a = check_training_window_eligibility(store, config, sym_a, train_start, train_end)
        elig_b = check_training_window_eligibility(store, config, sym_b, train_start, train_end)
        reasons.extend(f"{sym_a}:{r}" for r in elig_a)
        reasons.extend(f"{sym_b}:{r}" for r in elig_b)

        dates, px_a, px_b = store.get_aligned_adjusted_closes(sym_a, sym_b, train_start, train_end)
        n_obs = len(dates)

        if n_obs < rcfg.min_overlap_days:
            reasons.append(f"insufficient_overlap:{n_obs}<{rcfg.min_overlap_days}")
            prelim.append({
                "leg_a": sym_a,
                "leg_b": sym_b,
                "sector": sector,
                "n_obs": n_obs,
                "alpha": 0.0,
                "beta": 0.0,
                "adf_stat": 0.0,
                "adf_pvalue": 1.0,
                "half_life": float("inf"),
                "spread_mean": 0.0,
                "spread_std": 0.0,
                "corr": 0.0,
                "reasons": reasons,
                "backend": "none",
                "tested": False,
            })
            continue

        log_a = [math.log(p) for p in px_a]
        log_b = [math.log(p) for p in px_b]
        corr = pearson_correlation(log_a, log_b)

        coint = engle_granger_coint(
            y=log_a,
            x=log_b,
            max_lags=rcfg.adf_max_lags,
            prefer_statsmodels=prefer_statsmodels,
        )
        res = coint.residuals
        mean_s = sum(res) / len(res)
        var_s = sum((v - mean_s) ** 2 for v in res) / max(1, len(res) - 1)
        std_s = math.sqrt(max(var_s, 0.0))
        half_life = estimate_half_life(res)

        if coint.beta <= 0.1 or coint.beta >= 5.0:
            reasons.append(f"hedge_ratio_out_of_bounds:{coint.beta:.3f}")
        if half_life < rcfg.min_half_life_days or half_life > rcfg.max_half_life_days:
            reasons.append(f"half_life_out_of_bounds:{half_life:.2f}d")
        if std_s <= rcfg.numerical_tolerance:
            reasons.append("degenerate_spread_std")

        idx = len(prelim)
        tested_indices.append(idx)
        tested_pvalues.append(coint.pvalue)
        prelim.append({
            "leg_a": sym_a,
            "leg_b": sym_b,
            "sector": sector,
            "n_obs": n_obs,
            "alpha": coint.alpha,
            "beta": coint.beta,
            "adf_stat": coint.adf_stat,
            "adf_pvalue": coint.pvalue,
            "half_life": half_life,
            "spread_mean": mean_s,
            "spread_std": std_s,
            "corr": corr,
            "reasons": reasons,
            "backend": coint.backend,
            "tested": True,
        })

    # Apply multiple-testing adjustment across all statistically tested pairs
    adjusted_vals = adjust_pvalues(tested_pvalues, method=method)
    adj_map = {idx: adj_p for idx, adj_p in zip(tested_indices, adjusted_vals)}

    threshold = rcfg.fdr_alpha if method == "benjamini_hochberg" else rcfg.coint_pvalue_threshold

    candidates: List[PairCandidate] = []
    for idx, item in enumerate(prelim):
        reasons = list(item["reasons"])  # type: ignore[arg-type]
        raw_p = float(item["adf_pvalue"])  # type: ignore[arg-type]
        adj_p = adj_map.get(idx, 1.0)
        if item["tested"]:
            if raw_p > rcfg.coint_pvalue_threshold:
                reasons.append(f"raw_coint_pvalue:{raw_p:.4f}>{rcfg.coint_pvalue_threshold}")
            if adj_p > threshold:
                reasons.append(f"adjusted_pvalue_{method}:{adj_p:.4f}>{threshold}")

        selected = len(reasons) == 0
        candidates.append(
            PairCandidate(
                leg_a=str(item["leg_a"]),
                leg_b=str(item["leg_b"]),
                sector=str(item["sector"]),
                train_start=train_start,
                train_end=train_end,
                n_obs=int(item["n_obs"]),  # type: ignore[arg-type]
                alpha=float(item["alpha"]),  # type: ignore[arg-type]
                beta=float(item["beta"]),  # type: ignore[arg-type]
                adf_stat=float(item["adf_stat"]),  # type: ignore[arg-type]
                adf_pvalue=raw_p,
                adjusted_pvalue=adj_p,
                half_life_days=float(item["half_life"]),  # type: ignore[arg-type]
                spread_mean=float(item["spread_mean"]),  # type: ignore[arg-type]
                spread_std=float(item["spread_std"]),  # type: ignore[arg-type]
                correlation=float(item["corr"]),  # type: ignore[arg-type]
                selected=selected,
                rejection_reasons=tuple(reasons),
                backend=str(item["backend"]),
            )
        )

    candidates.sort(key=lambda c: (not c.selected, c.adjusted_pvalue, c.adf_pvalue, c.leg_a, c.leg_b))
    return candidates


def compute_causal_rolling_estimates(
    store: MarketDataStore,
    leg_a: str,
    leg_b: str,
    window_days: int,
    eval_start: date,
    eval_end: date,
    numerical_tolerance: float = 1e-9,
) -> Dict[date, RollingEstimate]:
    """Compute strictly causal rolling hedge-ratio and z-score series on [eval_start, eval_end].

    At each evaluation date t:
    - OLS (alpha_t, beta_t) and rolling spread mean/std are estimated ONLY from the
      trailing `window_days` observations ending at t-1 (strictly prior to t).
    - Spread s_t = log(P_{A,t}) - (alpha_t + beta_t * log(P_{B,t})) is scored against
      that trailing mean and std to produce z_t.
    - Therefore observation t is never leaked into its own parameter estimate, and NO
      observation > t is ever accessed.
    """
    all_dates = store.trading_dates
    if not all_dates:
        return {}

    # Gather aligned non-stale history up to eval_end ONLY
    dates, px_a, px_b = store.get_aligned_adjusted_closes(
        leg_a, leg_b, all_dates[0], eval_end
    )
    log_a = [math.log(p) for p in px_a]
    log_b = [math.log(p) for p in px_b]

    estimates: Dict[date, RollingEstimate] = {}
    for idx in range(window_days, len(dates)):
        d = dates[idx]
        if d < eval_start:
            continue
        if d > eval_end:
            break

        # Trailing window strictly prior to idx: [idx - window_days, idx - 1]
        w_start = idx - window_days
        w_end = idx
        w_la = log_a[w_start:w_end]
        w_lb = log_b[w_start:w_end]

        try:
            alpha, beta, residuals = ols_simple(w_lb, w_la)
        except ValueError:
            continue

        mean_s = sum(residuals) / len(residuals)
        var_s = sum((r - mean_s) ** 2 for r in residuals) / max(1, len(residuals) - 1)
        std_s = math.sqrt(max(var_s, 0.0))
        if std_s <= numerical_tolerance:
            continue

        curr_spread = log_a[idx] - (alpha + beta * log_b[idx])
        z_score = (curr_spread - mean_s) / std_s

        estimates[d] = RollingEstimate(
            trade_date=d,
            leg_a=leg_a,
            leg_b=leg_b,
            window_start=dates[w_start],
            window_end=dates[w_end - 1],
            alpha=alpha,
            beta=beta,
            spread=curr_spread,
            spread_mean=mean_s,
            spread_std=std_s,
            z_score=z_score,
        )

    return estimates
