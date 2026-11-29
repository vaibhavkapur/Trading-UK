"""Deterministic portfolio risk calculations and policy constraint engine."""

from __future__ import annotations

import math
from decimal import Decimal
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

from portfolio_agent.io_loader import quantize_decimal
from portfolio_agent.models import (
    ConstraintCheck,
    ConstraintReport,
    MarketDataSnapshot,
    NormalizedHolding,
    PolicyConfig,
    RiskMetrics,
    RiskModel,
)

# 95% one-tailed standard normal quantile for parametric annual VaR
Z_95 = 1.6448536269514722


def build_covariance_matrix(
    tickers: Sequence[str],
    risk_model: RiskModel,
) -> List[List[float]]:
    """Build symmetric N x N annual covariance matrix from vols and correlations."""
    n = len(tickers)
    cov = [[0.0] * n for _ in range(n)]
    for i, ti in enumerate(tickers):
        vi = risk_model.volatilities.get(ti)
        if vi is None or vi < 0.0:
            raise ValueError(f"Missing or negative volatility in risk model for ticker '{ti}'.")
        row_corr = risk_model.correlations.get(ti, {})
        for j, tj in enumerate(tickers):
            vj = risk_model.volatilities.get(tj)
            if vj is None or vj < 0.0:
                raise ValueError(f"Missing or negative volatility in risk model for ticker '{tj}'.")
            if i == j:
                rho = 1.0
            else:
                rho_ij = row_corr.get(tj)
                rho_ji = risk_model.correlations.get(tj, {}).get(ti)
                if rho_ij is not None and rho_ji is not None:
                    rho = 0.5 * (rho_ij + rho_ji)
                elif rho_ij is not None:
                    rho = rho_ij
                elif rho_ji is not None:
                    rho = rho_ji
                else:
                    rho = 0.0
            cov[i][j] = vi * vj * rho
    return cov


def quadratic_form(vec: Sequence[float], matrix: Sequence[Sequence[float]]) -> float:
    """Compute v^T M v cleanly in pure Python."""
    total = 0.0
    n = len(vec)
    for i in range(n):
        vi = vec[i]
        if vi == 0.0:
            continue
        row = matrix[i]
        row_sum = 0.0
        for j in range(n):
            row_sum += row[j] * vec[j]
        total += vi * row_sum
    return total


def mat_vec_mul(matrix: Sequence[Sequence[float]], vec: Sequence[float]) -> List[float]:
    return [sum(row[j] * vec[j] for j in range(len(vec))) for row in matrix]


def compute_one_way_turnover(
    current_weights: Mapping[str, Decimal],
    target_weights: Mapping[str, Decimal],
    weight_dp: int = 4,
    rounding_mode: str = "ROUND_HALF_EVEN",
) -> Decimal:
    tickers = sorted(set(current_weights.keys()) | set(target_weights.keys()))
    total_abs = sum(
        abs(target_weights.get(t, Decimal("0")) - current_weights.get(t, Decimal("0")))
        for t in tickers
    )
    return quantize_decimal(total_abs / Decimal("2"), weight_dp, rounding_mode)


def compute_risk_metrics(
    weights: Mapping[str, Decimal],
    holdings: Sequence[NormalizedHolding],
    market_data: MarketDataSnapshot,
    policy: PolicyConfig,
    nav_gbp: Optional[Decimal],
) -> RiskMetrics:
    """Compute deterministic portfolio risk, concentration, and exposure analytics."""
    tickers = [h.ticker for h in holdings]
    w_vec = [float(weights.get(t, Decimal("0"))) for t in tickers]
    b_vec = [float(market_data.benchmark.weights.get(t, Decimal("0"))) for t in tickers]
    active_vec = [w_vec[i] - b_vec[i] for i in range(len(tickers))]

    rm = market_data.risk_model
    cov = build_covariance_matrix(tickers, rm)

    expected_return = sum(
        w_vec[i] * rm.expected_returns.get(t, 0.0) for i, t in enumerate(tickers)
    )
    # Propagate return estimation uncertainty conservatively assuming independent alpha errors
    ret_se = math.sqrt(
        sum((w_vec[i] * rm.return_uncertainty_se.get(t, 0.02)) ** 2 for i, t in enumerate(tickers))
    )

    variance = max(0.0, quadratic_form(w_vec, cov))
    volatility = math.sqrt(variance)

    te_var = max(0.0, quadratic_form(active_vec, cov))
    tracking_error = math.sqrt(te_var)

    # Risk-free rate proxy from GBP cash expected return
    rf = rm.expected_returns.get("GBP_CASH", 0.04)
    sharpe_proxy = (expected_return - rf) / volatility if volatility > 1e-12 else 0.0

    active_share = 0.5 * sum(abs(a) for a in active_vec)
    hhi = sum(w * w for w in w_vec)
    effective_n = (1.0 / hhi) if hhi > 1e-12 else 0.0

    # Parametric 95% 1-year loss (floored at 0 if expected return > Z*vol)
    var_95_pct = max(0.0, Z_95 * volatility - expected_return)
    var_95_gbp: Optional[Decimal] = None
    if nav_gbp is not None:
        var_95_gbp = quantize_decimal(
            nav_gbp * Decimal(f"{var_95_pct:.8f}"),
            policy.rounding.money_dp,
            policy.rounding.mode,
        )

    wdp = policy.rounding.weight_dp
    rmode = policy.rounding.mode

    asset_class_exp: Dict[str, Decimal] = {}
    sector_exp: Dict[str, Decimal] = {}
    currency_exp: Dict[str, Decimal] = {}
    cash_weight = Decimal("0")
    non_gbp = Decimal("0")

    for h in holdings:
        w = quantize_decimal(weights.get(h.ticker, Decimal("0")), wdp, rmode)
        asset_class_exp[h.asset_class] = quantize_decimal(
            asset_class_exp.get(h.asset_class, Decimal("0")) + w, wdp, rmode
        )
        sector_exp[h.sector] = quantize_decimal(
            sector_exp.get(h.sector, Decimal("0")) + w, wdp, rmode
        )
        currency_exp[h.currency] = quantize_decimal(
            currency_exp.get(h.currency, Decimal("0")) + w, wdp, rmode
        )
        if h.asset_class == "cash":
            cash_weight = quantize_decimal(cash_weight + w, wdp, rmode)
        if h.currency != policy.base_currency:
            non_gbp = quantize_decimal(non_gbp + w, wdp, rmode)

    sorted_w = sorted((weights.get(t, Decimal("0")) for t in tickers), reverse=True)
    max_single = quantize_decimal(sorted_w[0] if sorted_w else Decimal("0"), wdp, rmode)
    top3 = quantize_decimal(sum(sorted_w[:3], Decimal("0")), wdp, rmode)

    return RiskMetrics(
        expected_return=round(expected_return, 6),
        expected_return_se=round(ret_se, 6),
        volatility=round(volatility, 6),
        sharpe_proxy=round(sharpe_proxy, 4),
        tracking_error=round(tracking_error, 6),
        active_share=round(active_share, 6),
        hhi=round(hhi, 6),
        effective_n=round(effective_n, 4),
        parametric_var_95_pct=round(var_95_pct, 6),
        parametric_var_95_gbp=var_95_gbp,
        cash_weight=cash_weight,
        non_gbp_exposure=non_gbp,
        max_single_weight=max_single,
        top3_weight=top3,
        asset_class_exposure=dict(sorted(asset_class_exp.items())),
        sector_exposure=dict(sorted(sector_exp.items())),
        currency_exposure=dict(sorted(currency_exp.items())),
    )


def evaluate_constraints(
    weights: Mapping[str, Decimal],
    holdings: Sequence[NormalizedHolding],
    policy: PolicyConfig,
    reference_weights: Optional[Mapping[str, Decimal]] = None,
) -> ConstraintReport:
    """Evaluate all portfolio policy constraints on a candidate weight vector."""
    checks: List[ConstraintCheck] = []
    wdp = policy.rounding.weight_dp
    rmode = policy.rounding.mode
    tol = policy.tolerances.constraint_tolerance
    sum_tol = policy.tolerances.weight_sum_tolerance
    c = policy.constraints

    # 1. Weight sum == 1.0
    total_w = quantize_decimal(sum(weights.values(), Decimal("0")), wdp, rmode)
    sum_slack = Decimal("1") - total_w
    checks.append(
        ConstraintCheck(
            name="weights_sum_to_one",
            category="budget",
            metric_value=total_w,
            limit_value=quantize_decimal(Decimal("1"), wdp, rmode),
            operator="==",
            passed=(abs(total_w - Decimal("1")) <= sum_tol),
            slack=quantize_decimal(sum_slack, wdp, rmode),
            detail=f"Sum of portfolio weights is {total_w} (tolerance +/-{sum_tol}).",
        )
    )

    # 2. Per-asset min/max bounds
    for h in holdings:
        w = quantize_decimal(weights.get(h.ticker, Decimal("0")), wdp, rmode)
        lo = c.min_cash_weight if h.asset_class == "cash" else c.min_asset_weight
        hi = c.max_cash_weight if h.asset_class == "cash" else c.max_single_asset_weight

        if c.long_only:
            lo = max(lo, Decimal("0"))

        checks.append(
            ConstraintCheck(
                name=f"min_weight:{h.ticker}",
                category="position_bound" if h.asset_class != "cash" else "cash",
                metric_value=w,
                limit_value=lo,
                operator=">=",
                passed=(w >= lo - tol),
                slack=quantize_decimal(w - lo, wdp, rmode),
                detail=f"{h.ticker} weight {w} vs min {lo}.",
            )
        )
        checks.append(
            ConstraintCheck(
                name=f"max_weight:{h.ticker}",
                category="concentration" if h.asset_class != "cash" else "cash",
                metric_value=w,
                limit_value=hi,
                operator="<=",
                passed=(w <= hi + tol),
                slack=quantize_decimal(hi - w, wdp, rmode),
                detail=f"{h.ticker} weight {w} vs max {hi}.",
            )
        )

    # 3. Aggregate cash floor & ceiling
    cash_w = quantize_decimal(
        sum((weights.get(h.ticker, Decimal("0")) for h in holdings if h.asset_class == "cash"), Decimal("0")),
        wdp,
        rmode,
    )
    checks.append(
        ConstraintCheck(
            name="min_total_cash",
            category="cash",
            metric_value=cash_w,
            limit_value=c.min_cash_weight,
            operator=">=",
            passed=(cash_w >= c.min_cash_weight - tol),
            slack=quantize_decimal(cash_w - c.min_cash_weight, wdp, rmode),
            detail=f"Total cash weight {cash_w} vs floor {c.min_cash_weight}.",
        )
    )
    checks.append(
        ConstraintCheck(
            name="max_total_cash",
            category="cash",
            metric_value=cash_w,
            limit_value=c.max_cash_weight,
            operator="<=",
            passed=(cash_w <= c.max_cash_weight + tol),
            slack=quantize_decimal(c.max_cash_weight - cash_w, wdp, rmode),
            detail=f"Total cash weight {cash_w} vs ceiling {c.max_cash_weight}.",
        )
    )

    # 4. Non-GBP FX exposure cap
    non_gbp = quantize_decimal(
        sum(
            (weights.get(h.ticker, Decimal("0")) for h in holdings if h.currency != policy.base_currency),
            Decimal("0"),
        ),
        wdp,
        rmode,
    )
    checks.append(
        ConstraintCheck(
            name="max_non_gbp_exposure",
            category="fx_exposure",
            metric_value=non_gbp,
            limit_value=c.max_non_gbp_exposure,
            operator="<=",
            passed=(non_gbp <= c.max_non_gbp_exposure + tol),
            slack=quantize_decimal(c.max_non_gbp_exposure - non_gbp, wdp, rmode),
            detail=f"Non-{policy.base_currency} exposure {non_gbp} vs cap {c.max_non_gbp_exposure}.",
        )
    )

    # 5. Asset-class caps
    ac_totals: Dict[str, Decimal] = {}
    for h in holdings:
        ac_totals[h.asset_class] = quantize_decimal(
            ac_totals.get(h.asset_class, Decimal("0")) + weights.get(h.ticker, Decimal("0")),
            wdp,
            rmode,
        )
    for ac, cap in sorted(c.asset_class_caps.items()):
        val = ac_totals.get(ac, Decimal("0"))
        checks.append(
            ConstraintCheck(
                name=f"asset_class_cap:{ac}",
                category="exposure",
                metric_value=val,
                limit_value=cap,
                operator="<=",
                passed=(val <= cap + tol),
                slack=quantize_decimal(cap - val, wdp, rmode),
                detail=f"Asset class '{ac}' weight {val} vs cap {cap}.",
            )
        )

    # 6. Sector caps
    sec_totals: Dict[str, Decimal] = {}
    for h in holdings:
        sec_totals[h.sector] = quantize_decimal(
            sec_totals.get(h.sector, Decimal("0")) + weights.get(h.ticker, Decimal("0")),
            wdp,
            rmode,
        )
    for sec, cap in sorted(c.sector_caps.items()):
        val = sec_totals.get(sec, Decimal("0"))
        checks.append(
            ConstraintCheck(
                name=f"sector_cap:{sec}",
                category="concentration",
                metric_value=val,
                limit_value=cap,
                operator="<=",
                passed=(val <= cap + tol),
                slack=quantize_decimal(cap - val, wdp, rmode),
                detail=f"Sector '{sec}' weight {val} vs cap {cap}.",
            )
        )

    # 7. Turnover cap (only when reference weights provided)
    if reference_weights is not None:
        turnover = compute_one_way_turnover(reference_weights, weights, wdp, rmode)
        checks.append(
            ConstraintCheck(
                name="max_one_way_turnover",
                category="turnover",
                metric_value=turnover,
                limit_value=c.max_one_way_turnover,
                operator="<=",
                passed=(turnover <= c.max_one_way_turnover + tol),
                slack=quantize_decimal(c.max_one_way_turnover - turnover, wdp, rmode),
                detail=f"One-way turnover {turnover} vs cap {c.max_one_way_turnover}.",
            )
        )

    violations = tuple(chk for chk in checks if not chk.passed)
    return ConstraintReport(
        all_passed=(len(violations) == 0),
        violations=violations,
        checks=tuple(checks),
    )
