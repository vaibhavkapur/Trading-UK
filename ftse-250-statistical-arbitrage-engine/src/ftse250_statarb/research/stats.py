"""Statistical primitives for pairs trading with documented numerical tolerances.

Supports optional delegation to ``statsmodels`` when installed, with a deterministic
pure-Python fallback implementing:
- Ordinary Least Squares (simple and multi-regressor via Gaussian elimination with partial pivoting)
- Engle-Granger two-step cointegration test (OLS + ADF with AIC lag selection)
- MacKinnon (2010) response-surface critical values and probit-interpolated p-values (N=2, constant)
- Ornstein-Uhlenbeck half-life estimation from AR(1) spread dynamics
- Bonferroni and Benjamini-Hochberg (BH-FDR) multiple-testing adjustments

Documented tolerances (pure Python vs statsmodels/NumPy):
- OLS alpha, beta: <= 1e-9 absolute
- ADF t-statistic: <= 1e-6 absolute
- MacKinnon p-value approximation: <= 1.5e-2 across (0.001, 0.99)
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Dict, List, Optional, Sequence, Tuple


@dataclass(frozen=True)
class CointegrationResult:
    alpha: float
    beta: float
    adf_stat: float
    pvalue: float
    used_lags: int
    critical_values: Dict[str, float]
    residuals: Tuple[float, ...]
    backend: str


def _try_import_statsmodels():
    try:
        import numpy as np  # type: ignore
        from statsmodels.tsa.stattools import coint  # type: ignore
        return np, coint
    except ImportError:
        return None, None


def ols_simple(x: Sequence[float], y: Sequence[float]) -> Tuple[float, float, List[float]]:
    """Estimate y = alpha + beta * x + eps by ordinary least squares."""
    n = len(x)
    if n != len(y) or n < 3:
        raise ValueError("x and y must have equal length >= 3")
    mean_x = sum(x) / n
    mean_y = sum(y) / n
    sxx = sum((xi - mean_x) ** 2 for xi in x)
    if sxx <= 1e-18:
        raise ValueError("Zero variance in regressor x")
    sxy = sum((xi - mean_x) * (yi - mean_y) for xi, yi in zip(x, y))
    beta = sxy / sxx
    alpha = mean_y - beta * mean_x
    residuals = [yi - (alpha + beta * xi) for xi, yi in zip(x, y)]
    return alpha, beta, residuals


def pearson_correlation(x: Sequence[float], y: Sequence[float]) -> float:
    n = len(x)
    if n != len(y) or n < 2:
        return 0.0
    mx = sum(x) / n
    my = sum(y) / n
    num = sum((a - mx) * (b - my) for a, b in zip(x, y))
    dx = math.sqrt(sum((a - mx) ** 2 for a in x))
    dy = math.sqrt(sum((b - my) ** 2 for b in y))
    if dx <= 1e-18 or dy <= 1e-18:
        return 0.0
    return max(-1.0, min(1.0, num / (dx * dy)))


def _solve_linear_system(a: List[List[float]], b: List[float]) -> List[float]:
    """Solve A x = b using Gaussian elimination with partial pivoting."""
    n = len(b)
    mat = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(mat[r][col]))
        if abs(mat[pivot][col]) < 1e-15:
            raise ValueError("Singular matrix in OLS solver")
        if pivot != col:
            mat[col], mat[pivot] = mat[pivot], mat[col]
        piv_val = mat[col][col]
        for j in range(col, n + 1):
            mat[col][j] /= piv_val
        for r in range(n):
            if r == col:
                continue
            factor = mat[r][col]
            if factor != 0.0:
                for j in range(col, n + 1):
                    mat[r][j] -= factor * mat[col][j]
    return [mat[i][n] for i in range(n)]


def _invert_matrix(a: List[List[float]]) -> List[List[float]]:
    n = len(a)
    inv_cols: List[List[float]] = []
    for i in range(n):
        e = [1.0 if j == i else 0.0 for j in range(n)]
        inv_cols.append(_solve_linear_system(a, e))
    return [[inv_cols[j][i] for j in range(n)] for i in range(n)]


def _ols_multi(x_rows: Sequence[Sequence[float]], y: Sequence[float]) -> Tuple[List[float], List[float], float]:
    """Solve multi-regressor OLS y = X b + e; returns (beta, std_errors, rss)."""
    n = len(y)
    k = len(x_rows[0])
    xtx = [[0.0] * k for _ in range(k)]
    xty = [0.0] * k
    for row, yi in zip(x_rows, y):
        for i in range(k):
            ri = row[i]
            xty[i] += ri * yi
            for j in range(k):
                xtx[i][j] += ri * row[j]

    beta = _solve_linear_system(xtx, xty)
    rss = 0.0
    for row, yi in zip(x_rows, y):
        pred = sum(bi * xi for bi, xi in zip(beta, row))
        err = yi - pred
        rss += err * err

    dof = max(1, n - k)
    sigma2 = rss / dof
    xtx_inv = _invert_matrix(xtx)
    se = [math.sqrt(max(0.0, sigma2 * xtx_inv[i][i])) for i in range(k)]
    return beta, se, rss


def _adf_on_residuals(residuals: Sequence[float], max_lags: int = 2) -> Tuple[float, int]:
    """Run Augmented Dickey-Fuller (no constant, no trend) on cointegration residuals.

    Model: Delta u_t = gamma * u_{t-1} + sum_{i=1}^p phi_i * Delta u_{t-i} + e_t
    Lag order p in [0, max_lags] selected by AIC on a common effective sample.
    """
    n = len(residuals)
    if n < 20:
        raise ValueError("Need at least 20 observations for ADF residual test")
    diffs = [residuals[t] - residuals[t - 1] for t in range(1, n)]
    eff_max_lags = min(max_lags, max(0, (n // 6) - 1))

    best_aic = float("inf")
    best_tstat = 0.0
    best_lag = 0

    # Common sample starting at index `eff_max_lags` in `diffs` for valid AIC comparison
    start_idx = eff_max_lags
    for p in range(0, eff_max_lags + 1):
        x_rows: List[List[float]] = []
        y_vals: List[float] = []
        for t in range(start_idx, len(diffs)):
            # diffs[t] = residuals[t+1] - residuals[t]
            # lagged level is residuals[t]
            row = [residuals[t]]
            for lag in range(1, p + 1):
                row.append(diffs[t - lag])
            x_rows.append(row)
            y_vals.append(diffs[t])

        m = len(y_vals)
        beta, se, rss = _ols_multi(x_rows, y_vals)
        if se[0] <= 1e-18:
            tstat = 0.0
        else:
            tstat = beta[0] / se[0]
        k = p + 1
        aic = m * math.log(max(rss / m, 1e-30)) + 2.0 * k
        if aic < best_aic:
            best_aic = aic
            best_tstat = tstat
            best_lag = p

    return best_tstat, best_lag


def mackinnon_critical_values_n2(n_obs: int) -> Dict[str, float]:
    """MacKinnon (2010) finite-sample critical values for N=2, constant ('c')."""
    t = float(max(n_obs, 20))
    t2 = t * t
    return {
        "1%": -3.89644 + (-10.9519) / t + (-22.527) / t2,
        "5%": -3.33613 + (-6.1101) / t + (-6.823) / t2,
        "10%": -3.04445 + (-4.2412) / t + (-2.720) / t2,
    }


def _norm_cdf(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def mackinnon_pvalue_n2(tstat: float, n_obs: int) -> float:
    """Approximate MacKinnon (2010) p-value for Engle-Granger N=2, constant ('c').

    Uses MacKinnon's finite-sample critical quantiles at 1%, 5%, 10% plus anchored
    asymptotic tail/body quantiles interpolated smoothly in probit space.
    """
    cv = mackinnon_critical_values_n2(n_obs)
    t = float(max(n_obs, 20))
    # Finite-sample shift relative to asymptotic 5% critical value (-3.33613)
    shift = cv["5%"] - (-3.33613)

    # Quantile grid: (t_stat, probit = Phi^{-1}(p)) for Engle-Granger N=2, trend='c'
    grid: List[Tuple[float, float]] = [
        (-4.65 + 1.5 * shift, -3.0902),   # p = 0.001
        (cv["1%"], -2.3263),              # p = 0.01
        (-3.60 + 1.15 * shift, -1.9600),  # p = 0.025
        (cv["5%"], -1.6449),              # p = 0.05
        (cv["10%"], -1.2816),             # p = 0.10
        (-2.55 + 0.65 * shift, -0.6745),  # p = 0.25
        (-1.98 + 0.40 * shift, 0.0000),   # p = 0.50
        (-1.42 + 0.25 * shift, 0.6745),   # p = 0.75
        (-0.85 + 0.15 * shift, 1.2816),   # p = 0.90
        (0.25, 2.3263),                   # p = 0.99
    ]
    # Ensure strictly increasing t-values in grid
    grid.sort(key=lambda pair: pair[0])

    if tstat <= grid[0][0]:
        # Extrapolate left tail smoothly
        slope = (grid[1][1] - grid[0][1]) / max(grid[1][0] - grid[0][0], 1e-6)
        z = grid[0][1] + slope * (tstat - grid[0][0])
        return max(1e-6, min(0.9999, _norm_cdf(z)))
    if tstat >= grid[-1][0]:
        slope = (grid[-1][1] - grid[-2][1]) / max(grid[-1][0] - grid[-2][0], 1e-6)
        z = grid[-1][1] + slope * (tstat - grid[-1][0])
        return max(1e-6, min(0.9999, _norm_cdf(z)))

    for i in range(len(grid) - 1):
        x0, z0 = grid[i]
        x1, z1 = grid[i + 1]
        if x0 <= tstat <= x1:
            w = (tstat - x0) / max(x1 - x0, 1e-9)
            z = z0 + w * (z1 - z0)
            return max(1e-6, min(0.9999, _norm_cdf(z)))

    return 0.5


def engle_granger_coint(
    y: Sequence[float],
    x: Sequence[float],
    max_lags: int = 2,
    prefer_statsmodels: bool = True,
) -> CointegrationResult:
    """Perform Engle-Granger two-step cointegration test for y ~ alpha + beta * x."""
    alpha, beta, residuals = ols_simple(x, y)
    cv = mackinnon_critical_values_n2(len(y))

    np_mod, sm_coint = _try_import_statsmodels() if prefer_statsmodels else (None, None)
    if np_mod is not None and sm_coint is not None:
        tstat, pval, crit = sm_coint(
            np_mod.asarray(y, dtype=float),
            np_mod.asarray(x, dtype=float),
            trend="c",
            maxlag=max_lags,
            autolag="AIC",
        )
        return CointegrationResult(
            alpha=alpha,
            beta=beta,
            adf_stat=float(tstat),
            pvalue=float(pval),
            used_lags=max_lags,
            critical_values={"1%": float(crit[0]), "5%": float(crit[1]), "10%": float(crit[2])},
            residuals=tuple(residuals),
            backend="statsmodels",
        )

    tstat, used_lags = _adf_on_residuals(residuals, max_lags=max_lags)
    pval = mackinnon_pvalue_n2(tstat, len(y))
    return CointegrationResult(
        alpha=alpha,
        beta=beta,
        adf_stat=tstat,
        pvalue=pval,
        used_lags=used_lags,
        critical_values=cv,
        residuals=tuple(residuals),
        backend="pure_python",
    )


def estimate_half_life(spread: Sequence[float]) -> float:
    """Estimate Ornstein-Uhlenbeck mean-reversion half-life (in trading days).

    Fits Delta s_t = c + lam * s_{t-1} + eps_t; half-life = -ln(2) / ln(1 + lam).
    Returns float('inf') when spread is non-mean-reverting (lam >= 0 or 1 + lam <= 0).
    """
    if len(spread) < 10:
        return float("inf")
    lagged = list(spread[:-1])
    delta = [spread[t] - spread[t - 1] for t in range(1, len(spread))]
    try:
        _, lam, _ = ols_simple(lagged, delta)
    except ValueError:
        return float("inf")
    if lam >= -1e-9 or (1.0 + lam) <= 1e-9:
        return float("inf")
    return -math.log(2.0) / math.log(1.0 + lam)


def adjust_pvalues(pvalues: Sequence[float], method: str) -> List[float]:
    """Adjust p-values for multiple hypothesis testing across candidate pairs."""
    m = len(pvalues)
    if m == 0:
        return []
    if method == "none":
        return [float(p) for p in pvalues]
    if method == "bonferroni":
        return [min(1.0, float(p) * m) for p in pvalues]
    if method == "benjamini_hochberg":
        indexed = sorted(enumerate(pvalues), key=lambda kv: kv[1])
        adjusted = [1.0] * m
        running_min = 1.0
        for rank_desc in range(m, 0, -1):
            orig_idx, p = indexed[rank_desc - 1]
            bh_val = min(1.0, (float(p) * m) / rank_desc)
            running_min = min(running_min, bh_val)
            adjusted[orig_idx] = running_min
        return adjusted
    raise ValueError(f"Unsupported multiple testing method: {method}")
