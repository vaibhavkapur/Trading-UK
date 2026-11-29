"""Historical and parametric VaR/Expected Shortfall analytics with assumption metadata."""

from __future__ import annotations

import csv
import hashlib
import math
from pathlib import Path
from statistics import NormalDist
from typing import Any, Dict, List, Sequence, Tuple

from .config import RiskConfig
from .models import ValuationSnapshot, VarEsMetric, VarEsSummary

_STANDARD_NORMAL = NormalDist(0.0, 1.0)


def load_historical_returns(path: Path) -> Tuple[List[str], Dict[str, List[float]], str]:
    """Load daily historical GBP-basis returns CSV into dates and column-oriented series."""
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()[:16]
    dates: List[str] = []
    series: Dict[str, List[float]] = {}

    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames or "date" not in reader.fieldnames:
            raise ValueError("historical_returns.csv must contain a 'date' column")
        columns = [col for col in reader.fieldnames if col != "date"]
        for col in columns:
            series[col] = []
        for row in reader:
            dates.append(row["date"])
            for col in columns:
                val = float(row[col])
                if not math.isfinite(val):
                    raise ValueError(f"Non-finite return value for {col} on {row['date']}")
                series[col].append(val)

    return dates, series, digest


def historical_var_es_from_losses(
    losses: Sequence[float],
    confidence_level: float,
    horizon_days: int = 1,
) -> Tuple[float, float]:
    """Compute historical VaR and Expected Shortfall from a 1-day loss series.

    Loss sign convention: positive values denote portfolio losses; negative values denote gains.
    Quantile uses linear interpolation (Hyndman-Fan Type 7). ES uses the exact continuous
    empirical tail expectation (Rockafellar-Uryasev), guaranteeing ES >= VaR.
    """
    n = len(losses)
    if n < 2:
        raise ValueError("At least 2 loss observations are required for historical VaR/ES")
    if not (0.5 < confidence_level < 1.0):
        raise ValueError("confidence_level must be strictly between 0.5 and 1.0")
    if horizon_days < 1:
        raise ValueError("horizon_days must be >= 1")

    ordered = sorted(float(x) for x in losses)
    idx_f = confidence_level * (n - 1)
    lo = int(math.floor(idx_f))
    hi = int(math.ceil(idx_f))
    frac = idx_f - lo
    var_1d = ordered[lo] + frac * (ordered[hi] - ordered[lo])

    # Exact empirical CVaR / Expected Shortfall ensuring ES >= VaR
    tail_prob = 1.0 - confidence_level
    exceedances = [x for x in ordered if x > var_1d]
    exceed_prob = len(exceedances) / float(n)
    rem_prob = max(0.0, tail_prob - exceed_prob)
    if tail_prob > 0.0:
        es_1d = (sum(exceedances) / float(n) + rem_prob * var_1d) / tail_prob
    else:
        es_1d = ordered[-1]
    es_1d = max(es_1d, var_1d)

    scale = math.sqrt(float(horizon_days))
    return var_1d * scale, es_1d * scale


def parametric_normal_var_es(
    mean_return_gbp: float,
    std_return_gbp: float,
    confidence_level: float,
    horizon_days: int = 1,
) -> Tuple[float, float]:
    """Closed-form Normal VaR and ES (positive = loss in GBP)."""
    if std_return_gbp < 0.0:
        raise ValueError("Standard deviation must be non-negative")
    if not (0.5 < confidence_level < 1.0):
        raise ValueError("confidence_level must be strictly between 0.5 and 1.0")
    if horizon_days < 1:
        raise ValueError("horizon_days must be >= 1")

    z = _STANDARD_NORMAL.inv_cdf(confidence_level)
    pdf_z = _STANDARD_NORMAL.pdf(z)
    tail_factor = pdf_z / (1.0 - confidence_level)

    mean_h = mean_return_gbp * float(horizon_days)
    std_h = std_return_gbp * math.sqrt(float(horizon_days))

    var_loss = -mean_h + z * std_h
    es_loss = -mean_h + tail_factor * std_h
    return var_loss, es_loss


def _sample_covariance_matrix(
    columns: List[List[float]],
    ewma_lambda: float = 0.0,
) -> Tuple[List[float], List[List[float]]]:
    """Compute sample (ddof=1) or EWMA mean vector and covariance matrix in pure Python."""
    m = len(columns)
    if m == 0:
        return [], []
    n = len(columns[0])
    if n < 2:
        raise ValueError("At least 2 observations required for covariance estimation")

    means = [sum(col) / float(n) for col in columns]
    cov = [[0.0 for _ in range(m)] for _ in range(m)]

    if ewma_lambda > 0.0:
        # Exponentially weighted covariance (more recent observations get higher weight)
        raw_weights = [(1.0 - ewma_lambda) * (ewma_lambda ** (n - 1 - t)) for t in range(n)]
        w_sum = sum(raw_weights)
        weights = [w / w_sum for w in raw_weights]
        w_means = [
            sum(weights[t] * columns[i][t] for t in range(n))
            for i in range(m)
        ]
        for i in range(m):
            for j in range(i, m):
                val = sum(
                    weights[t] * (columns[i][t] - w_means[i]) * (columns[j][t] - w_means[j])
                    for t in range(n)
                )
                cov[i][j] = val
                cov[j][i] = val
        return w_means, cov

    denom = float(n - 1)
    for i in range(m):
        ci = columns[i]
        mi = means[i]
        for j in range(i, m):
            cj = columns[j]
            mj = means[j]
            val = sum((ci[t] - mi) * (cj[t] - mj) for t in range(n)) / denom
            cov[i][j] = val
            cov[j][i] = val
    return means, cov


def build_portfolio_pnl_series(
    snapshot: ValuationSnapshot,
    return_series: Dict[str, List[float]],
) -> Tuple[List[str], List[float], List[List[float]], List[float]]:
    """Map valued positions and non-GBP cash into aligned exposures, return series, and daily GBP P&L."""
    labels: List[str] = []
    exposures: List[float] = []
    columns: List[List[float]] = []

    sample_len = None
    for vp in snapshot.valued_positions:
        inst_id = vp.position.instrument_id
        if inst_id not in return_series:
            raise KeyError(f"Missing historical return series for instrument {inst_id}")
        col = return_series[inst_id]
        if sample_len is None:
            sample_len = len(col)
        elif len(col) != sample_len:
            raise ValueError(f"Return series length mismatch for {inst_id}")
        labels.append(inst_id)
        exposures.append(float(vp.market_value_gbp))
        columns.append(col)

    for vc in snapshot.valued_cash:
        if vc.currency == snapshot.base_currency:
            continue
        fx_col_name = f"FX_{vc.currency}_{snapshot.base_currency}"
        if fx_col_name not in return_series:
            continue
        col = return_series[fx_col_name]
        if sample_len is None:
            sample_len = len(col)
        elif len(col) != sample_len:
            raise ValueError(f"FX return series length mismatch for {fx_col_name}")
        labels.append(f"CASH_{vc.currency}")
        exposures.append(float(vc.gbp_value))
        columns.append(col)

    if sample_len is None or sample_len < 2:
        raise ValueError("Insufficient historical return observations to construct portfolio P&L")

    pnl_series: List[float] = []
    for t in range(sample_len):
        day_pnl = 0.0
        for i in range(len(exposures)):
            day_pnl += exposures[i] * columns[i][t]
        pnl_series.append(day_pnl)

    return labels, exposures, columns, pnl_series


def compute_var_es_summary(
    snapshot: ValuationSnapshot,
    return_series: Dict[str, List[float]],
    config: RiskConfig,
) -> VarEsSummary:
    """Compute historical and parametric VaR/ES, component VaR, and nonlinear position disclosures."""
    nav_float = float(snapshot.nav_gbp)
    if nav_float <= 0.0:
        raise ValueError(f"Portfolio NAV must be positive for VaR/ES calculation; got {nav_float}")

    labels, exposures, columns, pnl_series = build_portfolio_pnl_series(snapshot, return_series)
    sample_size = len(pnl_series)
    if sample_size < config.data_quality.min_return_observations:
        raise ValueError(
            f"Historical return sample size {sample_size} is below configured minimum "
            f"{config.data_quality.min_return_observations}"
        )

    losses = [-p for p in pnl_series]
    horizon_days = config.var_settings.horizon_days

    use_ewma = config.var_settings.parametric_method == "ewma_covariance"
    ewma_lam = config.var_settings.ewma_lambda if use_ewma else 0.0
    means, cov = _sample_covariance_matrix(columns, ewma_lambda=ewma_lam)

    # Portfolio daily mean and variance in GBP
    m = len(exposures)
    sigma_w = [
        sum(cov[i][j] * exposures[j] for j in range(m))
        for i in range(m)
    ]
    port_var_gbp2 = sum(exposures[i] * sigma_w[i] for i in range(m))
    port_std_gbp = math.sqrt(max(0.0, port_var_gbp2))
    port_mean_gbp = sum(exposures[i] * means[i] for i in range(m))

    metrics: List[VarEsMetric] = []
    for cl in config.var_settings.confidence_levels:
        h_var, h_es = historical_var_es_from_losses(losses, cl, horizon_days=horizon_days)
        metrics.append(
            VarEsMetric(
                confidence_level=cl,
                horizon_days=horizon_days,
                method="historical",
                var_gbp=round(h_var, 2),
                es_gbp=round(h_es, 2),
                var_pct_nav=h_var / nav_float,
                es_pct_nav=h_es / nav_float,
                sample_size=sample_size,
            )
        )

        # Standard institutional zero-mean parametric VaR/ES for short horizons (1-10d)
        p_var, p_es = parametric_normal_var_es(
            mean_return_gbp=0.0,
            std_return_gbp=port_std_gbp,
            confidence_level=cl,
            horizon_days=horizon_days,
        )
        metrics.append(
            VarEsMetric(
                confidence_level=cl,
                horizon_days=horizon_days,
                method="parametric_normal",
                var_gbp=round(p_var, 2),
                es_gbp=round(p_es, 2),
                var_pct_nav=p_var / nav_float,
                es_pct_nav=p_es / nav_float,
                sample_size=sample_size,
            )
        )

    # Component and marginal 99% parametric VaR (Euler decomposition)
    z99 = _STANDARD_NORMAL.inv_cdf(0.99)
    scale_h = math.sqrt(float(horizon_days))
    component_var: Dict[str, float] = {}
    marginal_var: Dict[str, float] = {}
    if port_std_gbp > 0.0:
        for i, label in enumerate(labels):
            mvar = z99 * scale_h * (sigma_w[i] / port_std_gbp)
            cvar = exposures[i] * mvar
            marginal_var[label] = round(mvar, 6)
            component_var[label] = round(cvar, 2)
    else:
        for label in labels:
            marginal_var[label] = 0.0
            component_var[label] = 0.0

    # Detect nonlinear instruments and attach explicit methodology warnings
    nonlinear_ids: List[str] = []
    nonlinear_warnings: List[str] = []
    for vp in snapshot.valued_positions:
        if vp.position.is_nonlinear or abs(vp.quote.gamma) > 0.0:
            nonlinear_ids.append(vp.position.instrument_id)
            nonlinear_warnings.append(
                f"Position {vp.position.instrument_id} ({vp.position.asset_class}, delta={vp.quote.delta:.3f}, "
                f"gamma={vp.quote.gamma:.5f}) is nonlinear: parametric variance-covariance VaR/ES uses a linear "
                f"return approximation and omits full option revaluation (gamma/vega/theta)."
            )

    daily_vol = port_std_gbp / nav_float
    annual_vol = daily_vol * math.sqrt(float(config.var_settings.annualization_days))

    assumption_metadata: Dict[str, Any] = {
        "loss_sign_convention": "positive_values_represent_losses_in_GBP",
        "horizon_days": horizon_days,
        "horizon_scaling": "sqrt_time_iid_approximation" if horizon_days > 1 else "native_1d",
        "confidence_levels": list(config.var_settings.confidence_levels),
        "historical_quantile_method": config.var_settings.historical_quantile_method,
        "historical_es_method": "rockafellar_uryasev_empirical_tail_expectation",
        "parametric_distribution": "multivariate_normal_zero_mean_short_horizon",
        "parametric_covariance_method": config.var_settings.parametric_method,
        "ewma_lambda": config.var_settings.ewma_lambda if use_ewma else None,
        "sample_mean_daily_pnl_gbp": round(port_mean_gbp, 2),
        "sample_size_days": sample_size,
        "annualization_days": config.var_settings.annualization_days,
        "numerical_tolerance": config.var_settings.numerical_tolerance,
        "nonlinear_positions_present": len(nonlinear_ids) > 0,
        "nonlinear_treatment": (
            "linear_return_proxy_for_var_delta_gamma_for_stress_full_reval_required_for_production"
            if nonlinear_ids
            else "all_positions_linear"
        ),
    }

    return VarEsSummary(
        metrics=tuple(metrics),
        component_var_99_gbp=component_var,
        marginal_var_99_gbp=marginal_var,
        portfolio_daily_vol=daily_vol,
        portfolio_annual_vol=annual_vol,
        assumption_metadata=assumption_metadata,
        nonlinear_instruments=tuple(nonlinear_ids),
        nonlinear_warnings=tuple(nonlinear_warnings),
    )
