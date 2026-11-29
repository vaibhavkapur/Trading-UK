"""Position normalization, GBP FX conversion, staleness checks, and NAV calculation.

All currency conversions and NAV valuations use exact ``Decimal`` arithmetic with
explicit UTC staleness validation. Any missing price, missing FX quote, non-positive
price/FX rate, currency mismatch, or stale quote blocks NAV-dependent recommendations.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Dict, List, Optional

from portfolio_agent.io_loader import parse_utc_timestamp, quantize_decimal
from portfolio_agent.models import (
    DataQualityIssue,
    MarketDataSnapshot,
    NormalizedHolding,
    PolicyConfig,
    PortfolioSnapshot,
    ValuationResult,
)


def _normalize_weights_exact(
    gbp_values: Dict[str, Decimal],
    nav_gbp: Decimal,
    weight_dp: int,
    rounding_mode: str,
) -> Dict[str, Decimal]:
    """Convert exact GBP values to rounded Decimal weights summing exactly to 1."""
    if nav_gbp <= Decimal("0"):
        return {}
    raw_weights = {t: (val / nav_gbp) for t, val in gbp_values.items()}
    rounded = {
        t: quantize_decimal(w, weight_dp, rounding_mode) for t, w in raw_weights.items()
    }
    target_sum = quantize_decimal(Decimal("1"), weight_dp, rounding_mode)
    residual = target_sum - sum(rounded.values(), Decimal("0"))
    if residual != Decimal("0"):
        # Deterministic largest-remainder / largest-weight adjustment of 1-ULP units.
        step = Decimal("10") ** (-weight_dp)
        direction = step if residual > 0 else -step
        steps_needed = int(abs(residual) / step)
        # Sort by fractional remainder in the direction of adjustment, then ticker.
        ordered = sorted(
            raw_weights.keys(),
            key=lambda t: (
                (raw_weights[t] - rounded[t]) if residual > 0 else (rounded[t] - raw_weights[t]),
                gbp_values[t],
                t,
            ),
            reverse=True,
        )
        for idx in range(steps_needed):
            chosen = ordered[idx % len(ordered)]
            rounded[chosen] = quantize_decimal(
                rounded[chosen] + direction, weight_dp, rounding_mode
            )
    return rounded


def evaluate_portfolio_valuation(
    portfolio: PortfolioSnapshot,
    market_data: MarketDataSnapshot,
    policy: PolicyConfig,
) -> ValuationResult:
    """Normalize holdings to GBP, enforce FX/price quality controls, and compute NAV."""
    issues: List[DataQualityIssue] = []
    as_of_dt = parse_utc_timestamp(market_data.as_of_utc)
    portfolio_dt = parse_utc_timestamp(portfolio.as_of_utc)

    if portfolio.base_currency != policy.base_currency:
        issues.append(
            DataQualityIssue(
                code="BASE_CURRENCY_MISMATCH",
                severity="ERROR",
                blocking=True,
                subject=portfolio.portfolio_id,
                message=(
                    f"Portfolio base currency {portfolio.base_currency} does not match "
                    f"policy base currency {policy.base_currency}."
                ),
            )
        )

    if market_data.base_currency != policy.base_currency:
        issues.append(
            DataQualityIssue(
                code="MARKET_BASE_CURRENCY_MISMATCH",
                severity="ERROR",
                blocking=True,
                subject=market_data.market_data_id,
                message=(
                    f"Market data base currency {market_data.base_currency} does not match "
                    f"policy base currency {policy.base_currency}."
                ),
            )
        )

    # Validate benchmark weight sum
    bench_sum = sum(market_data.benchmark.weights.values(), Decimal("0"))
    if abs(bench_sum - Decimal("1")) > policy.tolerances.weight_sum_tolerance:
        issues.append(
            DataQualityIssue(
                code="BENCHMARK_WEIGHTS_INVALID",
                severity="ERROR",
                blocking=True,
                subject=market_data.benchmark.benchmark_id,
                message=(
                    f"Benchmark weights sum to {bench_sum}, outside tolerance "
                    f"{policy.tolerances.weight_sum_tolerance} from 1.0."
                ),
            )
        )

    # Check valuation clock skew between portfolio and market snapshot
    clock_diff_hours = abs((as_of_dt - portfolio_dt).total_seconds()) / 3600.0
    if clock_diff_hours > policy.data_quality.max_price_age_hours:
        issues.append(
            DataQualityIssue(
                code="SNAPSHOT_CLOCK_SKEW",
                severity="ERROR",
                blocking=policy.data_quality.block_on_stale_data,
                subject=portfolio.portfolio_id,
                message=(
                    f"Portfolio snapshot ({portfolio.as_of_utc}) and market snapshot "
                    f"({market_data.as_of_utc}) differ by {clock_diff_hours:.1f}h "
                    f"(max {policy.data_quality.max_price_age_hours:.1f}h)."
                ),
            )
        )

    temp_records = []
    gbp_values: Dict[str, Decimal] = {}
    rounding_mode = policy.rounding.mode
    money_dp = policy.rounding.money_dp
    weight_dp = policy.rounding.weight_dp

    for pos in portfolio.positions:
        if pos.quantity < Decimal("0") and policy.constraints.long_only:
            issues.append(
                DataQualityIssue(
                    code="NEGATIVE_POSITION_QUANTITY",
                    severity="ERROR",
                    blocking=True,
                    subject=pos.ticker,
                    message=f"Long-only policy forbids negative quantity {pos.quantity} for {pos.ticker}.",
                )
            )

        price_quote = market_data.prices.get(pos.ticker)
        fx_quote = market_data.fx_rates_to_gbp.get(pos.currency)

        local_price: Optional[Decimal] = None
        local_value: Optional[Decimal] = None
        fx_rate: Optional[Decimal] = None
        gbp_value: Optional[Decimal] = None
        spread_bps = 0.0
        price_ts: Optional[str] = None
        fx_ts: Optional[str] = None

        if price_quote is None:
            issues.append(
                DataQualityIssue(
                    code="MISSING_PRICE",
                    severity="ERROR",
                    blocking=policy.data_quality.block_on_missing_price,
                    subject=pos.ticker,
                    message=f"Missing market price quote for holding {pos.ticker}.",
                )
            )
        else:
            price_ts = price_quote.timestamp_utc
            spread_bps = price_quote.bid_ask_spread_bps
            if price_quote.currency != pos.currency:
                issues.append(
                    DataQualityIssue(
                        code="PRICE_CURRENCY_MISMATCH",
                        severity="ERROR",
                        blocking=True,
                        subject=pos.ticker,
                        message=(
                            f"Holding {pos.ticker} currency {pos.currency} differs from "
                            f"price quote currency {price_quote.currency}."
                        ),
                    )
                )
            if price_quote.price <= Decimal("0"):
                issues.append(
                    DataQualityIssue(
                        code="NON_POSITIVE_PRICE",
                        severity="ERROR",
                        blocking=True,
                        subject=pos.ticker,
                        message=f"Price for {pos.ticker} must be positive (got {price_quote.price}).",
                    )
                )
            else:
                local_price = price_quote.price
                local_value = quantize_decimal(pos.quantity * local_price, money_dp, rounding_mode)

            # Staleness check for price
            try:
                p_dt = parse_utc_timestamp(price_quote.timestamp_utc)
                age_hours = (as_of_dt - p_dt).total_seconds() / 3600.0
                if age_hours < -0.25:
                    issues.append(
                        DataQualityIssue(
                            code="FUTURE_PRICE_TIMESTAMP",
                            severity="ERROR",
                            blocking=policy.data_quality.block_on_stale_data,
                            subject=pos.ticker,
                            message=(
                                f"Price timestamp {price_quote.timestamp_utc} is in the future "
                                f"relative to valuation timestamp {market_data.as_of_utc}."
                            ),
                        )
                    )
                elif age_hours > policy.data_quality.max_price_age_hours:
                    issues.append(
                        DataQualityIssue(
                            code="STALE_PRICE",
                            severity="ERROR",
                            blocking=policy.data_quality.block_on_stale_data,
                            subject=pos.ticker,
                            message=(
                                f"Price for {pos.ticker} is {age_hours:.1f}h old "
                                f"(max allowed {policy.data_quality.max_price_age_hours:.1f}h)."
                            ),
                        )
                    )
            except ValueError as exc:
                issues.append(
                    DataQualityIssue(
                        code="INVALID_PRICE_TIMESTAMP",
                        severity="ERROR",
                        blocking=True,
                        subject=pos.ticker,
                        message=str(exc),
                    )
                )

        if pos.currency == policy.base_currency:
            fx_rate = Decimal("1.000000")
            fx_ts = market_data.as_of_utc
            if fx_quote is not None:
                fx_ts = fx_quote.timestamp_utc
                if fx_quote.rate_to_gbp != Decimal("1"):
                    issues.append(
                        DataQualityIssue(
                            code="INVALID_BASE_FX_RATE",
                            severity="ERROR",
                            blocking=True,
                            subject=pos.currency,
                            message=f"Base currency {pos.currency} FX rate must be 1.0 (got {fx_quote.rate_to_gbp}).",
                        )
                    )
        else:
            if fx_quote is None:
                issues.append(
                    DataQualityIssue(
                        code="MISSING_FX_RATE",
                        severity="ERROR",
                        blocking=policy.data_quality.block_on_missing_fx,
                        subject=pos.currency,
                        message=(
                            f"Missing {pos.currency}/{policy.base_currency} FX rate required "
                            f"to value {pos.ticker}."
                        ),
                    )
                )
            else:
                fx_ts = fx_quote.timestamp_utc
                if fx_quote.rate_to_gbp <= Decimal("0"):
                    issues.append(
                        DataQualityIssue(
                            code="NON_POSITIVE_FX_RATE",
                            severity="ERROR",
                            blocking=True,
                            subject=pos.currency,
                            message=(
                                f"FX rate for {pos.currency}/{policy.base_currency} must be positive "
                                f"(got {fx_quote.rate_to_gbp})."
                            ),
                        )
                    )
                else:
                    fx_rate = fx_quote.rate_to_gbp

                try:
                    fx_dt = parse_utc_timestamp(fx_quote.timestamp_utc)
                    fx_age_hours = (as_of_dt - fx_dt).total_seconds() / 3600.0
                    if fx_age_hours < -0.25:
                        issues.append(
                            DataQualityIssue(
                                code="FUTURE_FX_TIMESTAMP",
                                severity="ERROR",
                                blocking=policy.data_quality.block_on_stale_data,
                                subject=pos.currency,
                                message=(
                                    f"FX timestamp {fx_quote.timestamp_utc} is in the future "
                                    f"relative to valuation timestamp {market_data.as_of_utc}."
                                ),
                            )
                        )
                    elif fx_age_hours > policy.data_quality.max_fx_age_hours:
                        issues.append(
                            DataQualityIssue(
                                code="STALE_FX_RATE",
                                severity="ERROR",
                                blocking=policy.data_quality.block_on_stale_data,
                                subject=pos.currency,
                                message=(
                                    f"FX rate for {pos.currency} is {fx_age_hours:.1f}h old "
                                    f"(max allowed {policy.data_quality.max_fx_age_hours:.1f}h)."
                                ),
                            )
                        )
                except ValueError as exc:
                    issues.append(
                        DataQualityIssue(
                            code="INVALID_FX_TIMESTAMP",
                            severity="ERROR",
                            blocking=True,
                            subject=pos.currency,
                            message=str(exc),
                        )
                    )

        if local_price is not None and fx_rate is not None:
            gbp_value = quantize_decimal(
                pos.quantity * local_price * fx_rate, money_dp, rounding_mode
            )
            gbp_values[pos.ticker] = gbp_value

        temp_records.append(
            (pos, local_price, local_value, fx_rate, gbp_value, spread_bps, price_ts, fx_ts)
        )

    # Deduplicate issues by (code, subject, message) while preserving order.
    dedup_issues: List[DataQualityIssue] = []
    seen_issue_keys = set()
    for iss in issues:
        key = (iss.code, iss.subject, iss.message)
        if key not in seen_issue_keys:
            seen_issue_keys.add(key)
            dedup_issues.append(iss)

    has_blocking = any(iss.blocking for iss in dedup_issues)
    all_valued = len(gbp_values) == len(portfolio.positions)

    nav_gbp: Optional[Decimal] = None
    weights: Dict[str, Decimal] = {}

    if not has_blocking and all_valued:
        nav_candidate = quantize_decimal(
            sum(gbp_values.values(), Decimal("0")), money_dp, rounding_mode
        )
        if nav_candidate <= Decimal("0"):
            dedup_issues.append(
                DataQualityIssue(
                    code="NON_POSITIVE_NAV",
                    severity="ERROR",
                    blocking=True,
                    subject=portfolio.portfolio_id,
                    message=f"Computed portfolio NAV must be positive (got {nav_candidate}).",
                )
            )
            has_blocking = True
        else:
            nav_gbp = nav_candidate
            weights = _normalize_weights_exact(gbp_values, nav_gbp, weight_dp, rounding_mode)

    holdings: List[NormalizedHolding] = []
    for pos, local_price, local_value, fx_rate, gbp_value, spread_bps, price_ts, fx_ts in temp_records:
        b_weight = quantize_decimal(
            market_data.benchmark.weights.get(pos.ticker, Decimal("0")),
            weight_dp,
            rounding_mode,
        )
        w = weights.get(pos.ticker)
        active_w = (
            quantize_decimal(w - b_weight, weight_dp, rounding_mode)
            if w is not None
            else None
        )
        holdings.append(
            NormalizedHolding(
                ticker=pos.ticker,
                name=pos.name,
                asset_class=pos.asset_class,
                sector=pos.sector,
                currency=pos.currency,
                quantity=quantize_decimal(pos.quantity, policy.rounding.quantity_dp, rounding_mode),
                local_price=local_price,
                local_value=local_value,
                fx_rate_to_gbp=fx_rate,
                gbp_value=gbp_value,
                weight=w,
                benchmark_weight=b_weight,
                active_weight=active_w,
                bid_ask_spread_bps=spread_bps,
                uk_stamp_duty_applicable=pos.uk_stamp_duty_applicable,
                price_timestamp_utc=price_ts,
                fx_timestamp_utc=fx_ts,
            )
        )

    return ValuationResult(
        portfolio_id=portfolio.portfolio_id,
        portfolio_name=portfolio.portfolio_name,
        base_currency=policy.base_currency,
        as_of_utc=market_data.as_of_utc,
        nav_gbp=nav_gbp,
        holdings=tuple(holdings),
        weights=weights,
        is_valid_for_nav=(not has_blocking and nav_gbp is not None),
        issues=tuple(dedup_issues),
    )
