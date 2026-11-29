"""Deterministic constrained portfolio optimizer with transaction costs and exact rounding repair.

Solves a convex quadratic + asymmetric L1 transaction cost rebalance problem using
projected proximal gradient descent with Dykstra alternating projections onto:
  1. Box-constrained simplex (sum w_i = 1, l_i <= w_i <= u_i)
  2. One-way turnover L1 ball (||w - w_0||_1 <= 2 * T_max)
  3. Linear group exposure half-spaces (asset-class caps, sector caps, non-GBP cap, cash bounds)

After continuous convergence, a deterministic Decimal rounding & 1-ULP repair pass
ensures the final rounded weights sum to 1.0000 and satisfy every policy constraint.
"""

from __future__ import annotations

import math
from decimal import Decimal
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

from portfolio_agent.io_loader import quantize_decimal
from portfolio_agent.models import (
    MarketDataSnapshot,
    NormalizedHolding,
    OptimizationResult,
    PolicyConfig,
    TradeOrder,
    ValuationResult,
)
from portfolio_agent.risk import (
    build_covariance_matrix,
    compute_one_way_turnover,
    compute_risk_metrics,
    evaluate_constraints,
    mat_vec_mul,
    quadratic_form,
)


def _project_box_simplex(
    x: Sequence[float],
    lowers: Sequence[float],
    uppers: Sequence[float],
    target_sum: float = 1.0,
) -> List[float]:
    """Exact Euclidean projection onto {w : sum(w)=target_sum, lowers <= w <= uppers}."""
    n = len(x)
    sum_lo = sum(lowers)
    sum_hi = sum(uppers)
    if sum_lo > target_sum + 1e-12:
        return list(lowers)
    if sum_hi < target_sum - 1e-12:
        return list(uppers)

    lo_lam = min(x[i] - uppers[i] for i in range(n)) - 1.0
    hi_lam = max(x[i] - lowers[i] for i in range(n)) + 1.0

    for _ in range(48):
        mid = 0.5 * (lo_lam + hi_lam)
        s = 0.0
        for i in range(n):
            v = x[i] - mid
            if v < lowers[i]:
                v = lowers[i]
            elif v > uppers[i]:
                v = uppers[i]
            s += v
        if abs(s - target_sum) < 1e-13:
            lo_lam = hi_lam = mid
            break
        if s > target_sum:
            lo_lam = mid
        else:
            hi_lam = mid
        if hi_lam - lo_lam < 1e-13:
            break

    lam = 0.5 * (lo_lam + hi_lam)
    return [min(uppers[i], max(lowers[i], x[i] - lam)) for i in range(n)]


def _project_l1_ball(diff: Sequence[float], radius: float) -> List[float]:
    """Exact Euclidean projection of ``diff`` onto the L1 ball {d : ||d||_1 <= radius}."""
    abs_d = [abs(v) for v in diff]
    if sum(abs_d) <= radius + 1e-15:
        return list(diff)
    if radius <= 0.0:
        return [0.0] * len(diff)

    u = sorted(abs_d, reverse=True)
    cssv = 0.0
    rho = -1
    theta = 0.0
    for j, uj in enumerate(u):
        cssv += uj
        t = (cssv - radius) / float(j + 1)
        if uj - t > 0.0:
            rho = j
            theta = t
    if rho < 0:
        return [0.0] * len(diff)

    out = []
    for v in diff:
        mag = max(abs(v) - theta, 0.0)
        out.append(math.copysign(mag, v) if mag > 0.0 else 0.0)
    return out


def _project_halfspace(x: Sequence[float], coeffs: Sequence[float], rhs: float) -> List[float]:
    """Exact Euclidean projection onto {w : coeffs^T w <= rhs}."""
    dot = sum(c * v for c, v in zip(coeffs, x))
    if dot <= rhs:
        return list(x)
    norm_sq = sum(c * c for c in coeffs)
    if norm_sq <= 1e-18:
        return list(x)
    scale = (dot - rhs) / norm_sq
    return [v - scale * c for v, c in zip(x, coeffs)]


def _build_linear_inequalities(
    holdings: Sequence[NormalizedHolding],
    policy: PolicyConfig,
) -> Tuple[List[float], List[float], List[Tuple[List[float], float]]]:
    """Construct box bounds and linear upper-bound half-spaces a^T w <= b."""
    c = policy.constraints
    n = len(holdings)
    lowers: List[float] = []
    uppers: List[float] = []
    halfspaces: List[Tuple[List[float], float]] = []

    for h in holdings:
        lo = float(c.min_cash_weight if h.asset_class == "cash" else c.min_asset_weight)
        hi = float(c.max_cash_weight if h.asset_class == "cash" else c.max_single_asset_weight)
        if c.long_only:
            lo = max(0.0, lo)
        lowers.append(lo)
        uppers.append(hi)

    # Aggregate cash min/max (important if multiple cash lines exist)
    cash_mask = [1.0 if h.asset_class == "cash" else 0.0 for h in holdings]
    if sum(cash_mask) > 0:
        halfspaces.append(([-v for v in cash_mask], -float(c.min_cash_weight)))
        halfspaces.append((cash_mask, float(c.max_cash_weight)))

    # Non-GBP exposure cap
    non_gbp_mask = [1.0 if h.currency != policy.base_currency else 0.0 for h in holdings]
    if sum(non_gbp_mask) > 0:
        halfspaces.append((non_gbp_mask, float(c.max_non_gbp_exposure)))

    # Asset-class caps
    for ac, cap in sorted(c.asset_class_caps.items()):
        mask = [1.0 if h.asset_class == ac else 0.0 for h in holdings]
        if sum(mask) > 0:
            halfspaces.append((mask, float(cap)))

    # Sector caps
    for sec, cap in sorted(c.sector_caps.items()):
        mask = [1.0 if h.sector == sec else 0.0 for h in holdings]
        if sum(mask) > 0:
            halfspaces.append((mask, float(cap)))

    return lowers, uppers, halfspaces


def _project_feasible_set(
    x: Sequence[float],
    w0: Sequence[float],
    lowers: Sequence[float],
    uppers: Sequence[float],
    halfspaces: Sequence[Tuple[List[float], float]],
    max_one_way_turnover: float,
    dykstra_iters: int = 80,
) -> List[float]:
    """Dykstra's alternating projection onto the intersection of all convex constraints."""
    n = len(x)
    num_sets = 2 + len(halfspaces)  # simplex+box, turnover ball, each halfspace
    increments = [[0.0] * n for _ in range(num_sets)]
    y = list(x)
    l1_radius = 2.0 * max_one_way_turnover

    for _ in range(dykstra_iters):
        max_change = 0.0

        # Set 0: box-constrained simplex
        z = [y[i] + increments[0][i] for i in range(n)]
        y_new = _project_box_simplex(z, lowers, uppers, 1.0)
        for i in range(n):
            increments[0][i] = z[i] - y_new[i]
            max_change = max(max_change, abs(y_new[i] - y[i]))
        y = y_new

        # Set 1: turnover L1 ball around w0
        z = [y[i] + increments[1][i] for i in range(n)]
        diff = [z[i] - w0[i] for i in range(n)]
        proj_diff = _project_l1_ball(diff, l1_radius)
        y_new = [w0[i] + proj_diff[i] for i in range(n)]
        for i in range(n):
            increments[1][i] = z[i] - y_new[i]
            max_change = max(max_change, abs(y_new[i] - y[i]))
        y = y_new

        # Sets 2..k: linear halfspaces
        for idx, (coeffs, rhs) in enumerate(halfspaces):
            s_idx = 2 + idx
            z = [y[i] + increments[s_idx][i] for i in range(n)]
            y_new = _project_halfspace(z, coeffs, rhs)
            for i in range(n):
                increments[s_idx][i] = z[i] - y_new[i]
                max_change = max(max_change, abs(y_new[i] - y[i]))
            y = y_new

        if max_change < 1e-11:
            break

    # Final exact simplex+box polish if within tolerance
    return y


def _asymmetric_prox_step(
    y: Sequence[float],
    w0: Sequence[float],
    buy_cost_rates: Sequence[float],
    sell_cost_rates: Sequence[float],
    step_size: float,
) -> List[float]:
    """Proximal operator for sum_i (c_buy_i * max(w_i - w0_i, 0) + c_sell_i * max(w0_i - w_i, 0))."""
    out = []
    for yi, w0i, cb, cs in zip(y, w0, buy_cost_rates, sell_cost_rates):
        delta = yi - w0i
        if delta > step_size * cb:
            out.append(w0i + delta - step_size * cb)
        elif delta < -step_size * cs:
            out.append(w0i + delta + step_size * cs)
        else:
            out.append(w0i)
    return out


def _estimate_trade_cost_rates(
    holdings: Sequence[NormalizedHolding],
    policy: PolicyConfig,
) -> Tuple[List[float], List[float]]:
    """Per-asset fractional transaction cost rates for BUY and SELL."""
    opt = policy.optimizer
    buy_rates: List[float] = []
    sell_rates: List[float] = []
    for h in holdings:
        if h.asset_class == "cash":
            buy_rates.append(0.0)
            sell_rates.append(0.0)
            continue
        half_spread = 0.5 * h.bid_ask_spread_bps
        comm = opt.default_commission_bps
        sdrt = opt.uk_sdrt_bps if h.uk_stamp_duty_applicable else 0.0
        buy_rates.append((comm + half_spread + sdrt) / 10000.0)
        sell_rates.append((comm + half_spread) / 10000.0)
    return buy_rates, sell_rates


def compute_objective_value(
    w: Sequence[float],
    w0: Sequence[float],
    b: Sequence[float],
    mu: Sequence[float],
    cov: Sequence[Sequence[float]],
    buy_rates: Sequence[float],
    sell_rates: Sequence[float],
    policy: PolicyConfig,
) -> float:
    """Convex portfolio disutility (lower is better)."""
    opt = policy.optimizer
    active = [w[i] - b[i] for i in range(len(w))]
    te_var = quadratic_form(active, cov)
    port_var = quadratic_form(w, cov)
    exp_ret = sum(w[i] * mu[i] for i in range(len(w)))
    tx_cost = 0.0
    for wi, w0i, cb, cs in zip(w, w0, buy_rates, sell_rates):
        d = wi - w0i
        if d > 0.0:
            tx_cost += cb * d
        elif d < 0.0:
            tx_cost += cs * (-d)
    return (
        0.5 * opt.tracking_error_weight * te_var
        + 0.5 * opt.risk_aversion * port_var
        - opt.expected_return_weight * exp_ret
        + tx_cost
    )


def _compute_smooth_gradient(
    w: Sequence[float],
    b: Sequence[float],
    mu: Sequence[float],
    cov: Sequence[Sequence[float]],
    policy: PolicyConfig,
) -> List[float]:
    opt = policy.optimizer
    active = [w[i] - b[i] for i in range(len(w))]
    cov_active = mat_vec_mul(cov, active)
    cov_w = mat_vec_mul(cov, w)
    return [
        opt.tracking_error_weight * cov_active[i]
        + opt.risk_aversion * cov_w[i]
        - opt.expected_return_weight * mu[i]
        for i in range(len(w))
    ]


def _estimate_lipschitz_constant(
    cov: Sequence[Sequence[float]],
    policy: PolicyConfig,
) -> float:
    """Tight spectral-norm upper bound on smooth gradient Lipschitz constant via power iteration."""
    n = len(cov)
    scale = policy.optimizer.tracking_error_weight + policy.optimizer.risk_aversion
    if n == 0:
        return 1.0
    v = [1.0 / math.sqrt(n)] * n
    lam = 1e-4
    for _ in range(25):
        mv = mat_vec_mul(cov, v)
        norm = math.sqrt(sum(x * x for x in mv))
        if norm < 1e-15:
            return 1e-4
        v = [x / norm for x in mv]
        lam = norm
    return max(scale * lam * 1.05, 1e-4)


def _round_and_repair_weights(
    raw_weights: Mapping[str, float],
    current_weights: Mapping[str, Decimal],
    holdings: Sequence[NormalizedHolding],
    nav_gbp: Decimal,
    policy: PolicyConfig,
) -> Tuple[Dict[str, Decimal], bool]:
    """Round continuous weights to exact Decimal and deterministically repair any constraint drift."""
    wdp = policy.rounding.weight_dp
    rmode = policy.rounding.mode
    step = Decimal("10") ** (-wdp)
    tickers = [h.ticker for h in holdings]
    repair_applied = False

    # Initial quantization
    rounded: Dict[str, Decimal] = {
        t: quantize_decimal(Decimal(f"{raw_weights[t]:.10f}"), wdp, rmode)
        for t in tickers
    }

    # Optional dust-trade suppression: snap tiny trades back to current weight if safe.
    min_w_delta = policy.optimizer.min_trade_weight_delta
    min_gbp = policy.optimizer.min_trade_gbp
    snapped = dict(rounded)
    for t in tickers:
        delta = abs(snapped[t] - current_weights[t])
        gbp_delta = delta * nav_gbp
        if Decimal("0") < delta < min_w_delta or (Decimal("0") < gbp_delta < min_gbp):
            snapped[t] = current_weights[t]

    # Only adopt dust snapping if sum can be balanced cleanly without introducing violations
    snapped_candidate = _repair_sum_and_constraints(snapped, current_weights, holdings, policy, step)
    if snapped_candidate is not None:
        return snapped_candidate, (snapped_candidate != rounded)

    repaired = _repair_sum_and_constraints(rounded, current_weights, holdings, policy, step)
    if repaired is not None:
        repair_applied = repaired != rounded
        return repaired, repair_applied

    return rounded, repair_applied


def _repair_sum_and_constraints(
    weights_in: Mapping[str, Decimal],
    current_weights: Mapping[str, Decimal],
    holdings: Sequence[NormalizedHolding],
    policy: PolicyConfig,
    step: Decimal,
) -> Optional[Dict[str, Decimal]]:
    """Deterministically adjust weights by 1-ULP steps until sum == 1.0 and all constraints pass."""
    wdp = policy.rounding.weight_dp
    rmode = policy.rounding.mode
    w = dict(weights_in)
    tickers = [h.ticker for h in holdings]
    c = policy.constraints

    def _bounds(h: NormalizedHolding) -> Tuple[Decimal, Decimal]:
        lo = c.min_cash_weight if h.asset_class == "cash" else c.min_asset_weight
        hi = c.max_cash_weight if h.asset_class == "cash" else c.max_single_asset_weight
        if c.long_only:
            lo = max(Decimal("0"), lo)
        return lo, hi

    holding_map = {h.ticker: h for h in holdings}

    # First clamp per-asset bounds
    for h in holdings:
        lo, hi = _bounds(h)
        if w[h.ticker] < lo:
            w[h.ticker] = lo
        elif w[h.ticker] > hi:
            w[h.ticker] = hi

    # Balance sum to exactly 1.0000
    target_one = quantize_decimal(Decimal("1"), wdp, rmode)
    for _ in range(500):
        residual = target_one - sum(w.values(), Decimal("0"))
        if residual == Decimal("0"):
            break
        delta_dir = step if residual > 0 else -step
        # Choose candidate ticker that minimizes constraint violation penalty
        best_ticker: Optional[str] = None
        best_score: Optional[Tuple[int, Decimal, str]] = None
        for t in tickers:
            lo, hi = _bounds(holding_map[t])
            cand_val = quantize_decimal(w[t] + delta_dir, wdp, rmode)
            if cand_val < lo or cand_val > hi:
                continue
            trial = dict(w)
            trial[t] = cand_val
            report = evaluate_constraints(trial, holdings, policy, current_weights)
            # Exclude weights_sum_to_one from violation count during balancing
            other_viols = [v for v in report.violations if v.name != "weights_sum_to_one"]
            turnover = compute_one_way_turnover(current_weights, trial, wdp, rmode)
            score = (len(other_viols), turnover, t)
            if best_score is None or score < best_score:
                best_score = score
                best_ticker = t
        if best_ticker is None:
            return None
        w[best_ticker] = quantize_decimal(w[best_ticker] + delta_dir, wdp, rmode)

    # Pairwise 1-ULP transfers if any constraint still has a tiny rounding violation
    for _ in range(200):
        report = evaluate_constraints(w, holdings, policy, current_weights)
        if report.all_passed:
            return w

        current_total_slack_violation = sum(
            (abs(v.slack) for v in report.violations), Decimal("0")
        )
        improved = False
        best_pair: Optional[Tuple[str, str]] = None
        best_metric = (len(report.violations), current_total_slack_violation)

        for t_from in tickers:
            lo_f, _ = _bounds(holding_map[t_from])
            if w[t_from] - step < lo_f:
                continue
            for t_to in tickers:
                if t_to == t_from:
                    continue
                _, hi_t = _bounds(holding_map[t_to])
                if w[t_to] + step > hi_t:
                    continue
                trial = dict(w)
                trial[t_from] = quantize_decimal(w[t_from] - step, wdp, rmode)
                trial[t_to] = quantize_decimal(w[t_to] + step, wdp, rmode)
                t_rep = evaluate_constraints(trial, holdings, policy, current_weights)
                t_slack = sum((abs(v.slack) for v in t_rep.violations), Decimal("0"))
                metric = (len(t_rep.violations), t_slack)
                if metric < best_metric:
                    best_metric = metric
                    best_pair = (t_from, t_to)
                    improved = True

        if not improved or best_pair is None:
            break
        t_from, t_to = best_pair
        w[t_from] = quantize_decimal(w[t_from] - step, wdp, rmode)
        w[t_to] = quantize_decimal(w[t_to] + step, wdp, rmode)

    final_report = evaluate_constraints(w, holdings, policy, current_weights)
    return w if final_report.all_passed else None


def build_trade_orders(
    current_weights: Mapping[str, Decimal],
    target_weights: Mapping[str, Decimal],
    holdings: Sequence[NormalizedHolding],
    nav_gbp: Decimal,
    policy: PolicyConfig,
) -> Tuple[Tuple[TradeOrder, ...], Decimal, float]:
    """Construct exact Decimal trade orders and transaction cost estimates."""
    mdp = policy.rounding.money_dp
    qdp = policy.rounding.quantity_dp
    wdp = policy.rounding.weight_dp
    rmode = policy.rounding.mode
    opt = policy.optimizer

    orders: List[TradeOrder] = []
    total_cost = Decimal("0")

    for h in holdings:
        cw = current_weights[h.ticker]
        tw = target_weights[h.ticker]
        w_delta = quantize_decimal(tw - cw, wdp, rmode)
        if w_delta == Decimal("0"):
            continue
        side = "BUY" if w_delta > 0 else "SELL"
        curr_gbp = h.gbp_value if h.gbp_value is not None else Decimal("0")
        tgt_gbp = quantize_decimal(nav_gbp * tw, mdp, rmode)
        trade_gbp = quantize_decimal(abs(tgt_gbp - curr_gbp), mdp, rmode)
        if trade_gbp == Decimal("0"):
            continue

        assert h.local_price is not None and h.fx_rate_to_gbp is not None
        gbp_per_unit = h.local_price * h.fx_rate_to_gbp
        signed_gbp = tgt_gbp - curr_gbp
        est_qty_delta = quantize_decimal(signed_gbp / gbp_per_unit, qdp, rmode)

        if h.asset_class == "cash":
            comm = Decimal("0.00")
            spread = Decimal("0.00")
            sdrt = Decimal("0.00")
        else:
            comm = quantize_decimal(
                trade_gbp * Decimal(f"{opt.default_commission_bps / 10000.0:.8f}"),
                mdp,
                rmode,
            )
            spread = quantize_decimal(
                trade_gbp * Decimal(f"{(0.5 * h.bid_ask_spread_bps) / 10000.0:.8f}"),
                mdp,
                rmode,
            )
            sdrt = (
                quantize_decimal(
                    trade_gbp * Decimal(f"{opt.uk_sdrt_bps / 10000.0:.8f}"),
                    mdp,
                    rmode,
                )
                if (side == "BUY" and h.uk_stamp_duty_applicable)
                else Decimal("0.00")
            )
        order_cost = quantize_decimal(comm + spread + sdrt, mdp, rmode)
        total_cost = quantize_decimal(total_cost + order_cost, mdp, rmode)

        orders.append(
            TradeOrder(
                ticker=h.ticker,
                side=side,
                current_weight=cw,
                target_weight=tw,
                weight_delta=w_delta,
                current_gbp=curr_gbp,
                target_gbp=tgt_gbp,
                trade_gbp=trade_gbp,
                estimated_quantity_delta=est_qty_delta,
                local_price=h.local_price,
                currency=h.currency,
                fx_rate_to_gbp=h.fx_rate_to_gbp,
                commission_gbp=comm,
                spread_cost_gbp=spread,
                stamp_duty_gbp=sdrt,
                total_cost_gbp=order_cost,
            )
        )

    # Sort deterministic: SELLs before BUYs (funding order), then largest GBP trade descending
    orders.sort(key=lambda o: (0 if o.side == "SELL" else 1, -o.trade_gbp, o.ticker))
    cost_bps = float((total_cost / nav_gbp) * Decimal("10000")) if nav_gbp > 0 else 0.0
    return tuple(orders), total_cost, round(cost_bps, 2)


def optimize_rebalance(
    valuation: ValuationResult,
    market_data: MarketDataSnapshot,
    policy: PolicyConfig,
) -> OptimizationResult:
    """Compute a deterministic constrained rebalance allocation or NO_TRADE / BLOCKED result."""
    if not valuation.is_valid_for_nav or valuation.nav_gbp is None:
        blocking_codes = tuple(
            sorted({iss.code for iss in valuation.issues if iss.blocking})
        ) or ("INVALID_VALUATION",)
        return OptimizationResult(
            status="BLOCKED",
            reason_codes=blocking_codes,
            current_weights=dict(valuation.weights),
            target_weights={},
            trades=(),
            one_way_turnover=Decimal("0.0000"),
            two_way_turnover=Decimal("0.0000"),
            estimated_total_cost_gbp=Decimal("0.00"),
            estimated_cost_bps=0.0,
            current_risk=None,
            target_risk=None,
            current_constraints=None,
            target_constraints=None,
            utility_before=None,
            utility_after=None,
            net_utility_gain_bps=None,
            solver_iterations=0,
            solver_converged=False,
            solver_backend="blocked_pre_solver",
            constraint_repair_applied=False,
        )

    holdings = valuation.holdings
    tickers = [h.ticker for h in holdings]
    nav_gbp = valuation.nav_gbp
    current_weights = dict(valuation.weights)

    current_risk = compute_risk_metrics(current_weights, holdings, market_data, policy, nav_gbp)
    current_constraints = evaluate_constraints(current_weights, holdings, policy, current_weights)

    # Check drift-band NO_TRADE gate when portfolio is already fully compliant
    max_drift = max(
        (abs(current_weights[t] - market_data.benchmark.weights.get(t, Decimal("0"))) for t in tickers),
        default=Decimal("0"),
    )
    if current_constraints.all_passed and max_drift <= policy.optimizer.no_trade_drift_band:
        return OptimizationResult(
            status="NO_TRADE",
            reason_codes=("WITHIN_DRIFT_BAND", "ALL_CONSTRAINTS_SATISFIED"),
            current_weights=current_weights,
            target_weights=dict(current_weights),
            trades=(),
            one_way_turnover=Decimal("0.0000"),
            two_way_turnover=Decimal("0.0000"),
            estimated_total_cost_gbp=Decimal("0.00"),
            estimated_cost_bps=0.0,
            current_risk=current_risk,
            target_risk=current_risk,
            current_constraints=current_constraints,
            target_constraints=current_constraints,
            utility_before=0.0,
            utility_after=0.0,
            net_utility_gain_bps=0.0,
            solver_iterations=0,
            solver_converged=True,
            solver_backend="deterministic_prox_dykstra",
            constraint_repair_applied=False,
        )

    # Prepare convex problem vectors
    w0 = [float(current_weights[t]) for t in tickers]
    b = [float(market_data.benchmark.weights.get(t, Decimal("0"))) for t in tickers]
    mu = [market_data.risk_model.expected_returns.get(t, 0.0) for t in tickers]
    cov = build_covariance_matrix(tickers, market_data.risk_model)
    buy_rates, sell_rates = _estimate_trade_cost_rates(holdings, policy)
    lowers, uppers, halfspaces = _build_linear_inequalities(holdings, policy)
    max_turn = float(policy.constraints.max_one_way_turnover)

    # Start from feasible projection of benchmark (or current weights)
    w = _project_feasible_set(b, w0, lowers, uppers, halfspaces, max_turn, dykstra_iters=150)

    lipschitz = _estimate_lipschitz_constant(cov, policy)
    step = 0.95 / lipschitz
    tol = max(policy.tolerances.optimizer_convergence_tol, 1e-7)
    max_iters = min(policy.optimizer.max_iterations, 600)

    best_w = list(w)
    best_obj = compute_objective_value(w, w0, b, mu, cov, buy_rates, sell_rates, policy)
    converged = False
    iters_done = 0

    for k in range(1, max_iters + 1):
        iters_done = k
        grad = _compute_smooth_gradient(w, b, mu, cov, policy)
        # Gradient step -> asymmetric L1 proximal step -> Dykstra feasible projection
        y = [w[i] - step * grad[i] for i in range(len(w))]
        y_prox = _asymmetric_prox_step(y, w0, buy_rates, sell_rates, step)
        w_next = _project_feasible_set(
            y_prox, w0, lowers, uppers, halfspaces, max_turn, dykstra_iters=20
        )

        obj_next = compute_objective_value(w_next, w0, b, mu, cov, buy_rates, sell_rates, policy)
        if obj_next < best_obj:
            best_obj = obj_next
            best_w = list(w_next)

        diff_norm = max(abs(w_next[i] - w[i]) for i in range(len(w)))
        w = w_next
        if diff_norm < tol:
            converged = True
            break

    # Final deep Dykstra polish on best solution
    best_w = _project_feasible_set(
        best_w, w0, lowers, uppers, halfspaces, max_turn, dykstra_iters=200
    )
    raw_map = {tickers[i]: best_w[i] for i in range(len(tickers))}

    # Round to exact Decimal and deterministically repair constraints
    target_weights, repair_applied = _round_and_repair_weights(
        raw_map, current_weights, holdings, nav_gbp, policy
    )
    target_constraints = evaluate_constraints(target_weights, holdings, policy, current_weights)

    if not target_constraints.all_passed:
        return OptimizationResult(
            status="BLOCKED",
            reason_codes=("INFEASIBLE_CONSTRAINTS",),
            current_weights=current_weights,
            target_weights={},
            trades=(),
            one_way_turnover=Decimal("0.0000"),
            two_way_turnover=Decimal("0.0000"),
            estimated_total_cost_gbp=Decimal("0.00"),
            estimated_cost_bps=0.0,
            current_risk=current_risk,
            target_risk=None,
            current_constraints=current_constraints,
            target_constraints=target_constraints,
            utility_before=None,
            utility_after=None,
            net_utility_gain_bps=None,
            solver_iterations=iters_done,
            solver_converged=converged,
            solver_backend="deterministic_prox_dykstra",
            constraint_repair_applied=repair_applied,
        )

    w_target_float = [float(target_weights[t]) for t in tickers]
    obj_before = compute_objective_value(w0, w0, b, mu, cov, buy_rates, sell_rates, policy)
    obj_after = compute_objective_value(w_target_float, w0, b, mu, cov, buy_rates, sell_rates, policy)
    net_gain_bps = round((obj_before - obj_after) * 10000.0, 2)

    # Cost-benefit no-trade hurdle when already compliant
    if current_constraints.all_passed and net_gain_bps < policy.optimizer.min_net_utility_gain_bps:
        return OptimizationResult(
            status="NO_TRADE",
            reason_codes=("BELOW_COST_HURDLE", "ALL_CONSTRAINTS_SATISFIED"),
            current_weights=current_weights,
            target_weights=dict(current_weights),
            trades=(),
            one_way_turnover=Decimal("0.0000"),
            two_way_turnover=Decimal("0.0000"),
            estimated_total_cost_gbp=Decimal("0.00"),
            estimated_cost_bps=0.0,
            current_risk=current_risk,
            target_risk=current_risk,
            current_constraints=current_constraints,
            target_constraints=current_constraints,
            utility_before=round(obj_before, 8),
            utility_after=round(obj_before, 8),
            net_utility_gain_bps=net_gain_bps,
            solver_iterations=iters_done,
            solver_converged=converged,
            solver_backend="deterministic_prox_dykstra",
            constraint_repair_applied=repair_applied,
        )

    trades, total_cost_gbp, cost_bps = build_trade_orders(
        current_weights, target_weights, holdings, nav_gbp, policy
    )
    one_way = compute_one_way_turnover(
        current_weights, target_weights, policy.rounding.weight_dp, policy.rounding.mode
    )
    two_way = quantize_decimal(
        one_way * Decimal("2"), policy.rounding.weight_dp, policy.rounding.mode
    )
    target_risk = compute_risk_metrics(target_weights, holdings, market_data, policy, nav_gbp)

    if not trades:
        return OptimizationResult(
            status="NO_TRADE",
            reason_codes=("NO_MATERIAL_TRADES",),
            current_weights=current_weights,
            target_weights=dict(current_weights),
            trades=(),
            one_way_turnover=Decimal("0.0000"),
            two_way_turnover=Decimal("0.0000"),
            estimated_total_cost_gbp=Decimal("0.00"),
            estimated_cost_bps=0.0,
            current_risk=current_risk,
            target_risk=current_risk,
            current_constraints=current_constraints,
            target_constraints=current_constraints,
            utility_before=round(obj_before, 8),
            utility_after=round(obj_before, 8),
            net_utility_gain_bps=0.0,
            solver_iterations=iters_done,
            solver_converged=converged,
            solver_backend="deterministic_prox_dykstra",
            constraint_repair_applied=repair_applied,
        )

    reasons: List[str] = []
    if not current_constraints.all_passed:
        reasons.append("CONSTRAINT_REMEDIATION")
    if current_risk.tracking_error > target_risk.tracking_error:
        reasons.append("TRACKING_ERROR_REDUCTION")
    if not reasons:
        reasons.append("RISK_RETURN_OPTIMIZATION")

    return OptimizationResult(
        status="PROPOSED",
        reason_codes=tuple(reasons),
        current_weights=current_weights,
        target_weights=target_weights,
        trades=trades,
        one_way_turnover=one_way,
        two_way_turnover=two_way,
        estimated_total_cost_gbp=total_cost_gbp,
        estimated_cost_bps=cost_bps,
        current_risk=current_risk,
        target_risk=target_risk,
        current_constraints=current_constraints,
        target_constraints=target_constraints,
        utility_before=round(obj_before, 8),
        utility_after=round(obj_after, 8),
        net_utility_gain_bps=net_gain_bps,
        solver_iterations=iters_done,
        solver_converged=converged,
        solver_backend="deterministic_prox_dykstra",
        constraint_repair_applied=repair_applied,
    )
