from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import List, Optional, Tuple

from fca_control_engine.domain.models import (
    CheckResult,
    MarketQuote,
    OrderIntent,
    PolicyVersion,
    StrategyLimits,
    StrategyRecord,
    StrategyStatus,
    TEN_THOUSAND,
    format_utc,
    quantize_bps,
    quantize_money,
)

MAX_FUTURE_CLOCK_SKEW_SECONDS = 2


def compute_order_notional(intent: OrderIntent, policy: PolicyVersion) -> Decimal:
    """Compute exact Decimal notional in GBP using the policy rounding mode."""
    return quantize_money(intent.quantity * intent.limit_price, policy.rounding_mode)


def check_strategy_approval(
    intent: OrderIntent,
    strategy_record: Optional[StrategyRecord],
    policy: PolicyVersion,
) -> CheckResult:
    if strategy_record is None:
        return CheckResult(
            control_id="FCA-GOV-01",
            check_name="strategy_approval",
            passed=False,
            code="STRATEGY_UNREGISTERED",
            message=f"Strategy {intent.strategy_id!r} is not registered in the approval registry.",
        )
    if strategy_record.status != StrategyStatus.APPROVED:
        return CheckResult(
            control_id="FCA-GOV-01",
            check_name="strategy_approval",
            passed=False,
            code="STRATEGY_NOT_APPROVED",
            message=f"Strategy {intent.strategy_id!r} has status {strategy_record.status.value}; only APPROVED strategies may trade.",
            details={"status": strategy_record.status.value, "strategy_version": strategy_record.strategy_version},
        )
    if intent.strategy_id not in policy.strategy_limits:
        return CheckResult(
            control_id="FCA-GOV-01",
            check_name="strategy_approval",
            passed=False,
            code="STRATEGY_MISSING_POLICY_LIMITS",
            message=f"Strategy {intent.strategy_id!r} has no configured limits in policy {policy.policy_version!r}.",
        )
    return CheckResult(
        control_id="FCA-GOV-01",
        check_name="strategy_approval",
        passed=True,
        code="OK",
        message="Strategy is approved and configured in active policy.",
        details={"strategy_version": strategy_record.strategy_version, "change_id": strategy_record.change_id},
    )


def check_order_economics(intent: OrderIntent, policy: PolicyVersion) -> CheckResult:
    if intent.currency != policy.base_currency:
        return CheckResult(
            control_id="FCA-PTC-01",
            check_name="order_economics",
            passed=False,
            code="CURRENCY_MISMATCH",
            message=f"Order currency {intent.currency!r} does not match policy base currency {policy.base_currency!r}.",
        )
    if intent.quantity <= Decimal("0"):
        return CheckResult(
            control_id="FCA-PTC-01",
            check_name="order_economics",
            passed=False,
            code="INVALID_QUANTITY",
            message=f"Order quantity must be positive (got {intent.quantity}).",
        )
    if intent.limit_price <= Decimal("0"):
        return CheckResult(
            control_id="FCA-PTC-01",
            check_name="order_economics",
            passed=False,
            code="INVALID_LIMIT_PRICE",
            message=f"Order limit price must be positive (got {intent.limit_price}).",
        )
    notional = compute_order_notional(intent, policy)
    return CheckResult(
        control_id="FCA-PTC-01",
        check_name="order_economics",
        passed=True,
        code="OK",
        message="Order currency, quantity, and limit price are valid.",
        details={"notional_gbp": str(notional), "rounding_mode": policy.rounding_mode},
    )


def check_restricted_instrument(
    intent: OrderIntent,
    policy: PolicyVersion,
    strategy_limits: Optional[StrategyLimits],
) -> CheckResult:
    if intent.instrument in policy.restricted_instruments:
        return CheckResult(
            control_id="FCA-PTC-03",
            check_name="restricted_instrument",
            passed=False,
            code="INSTRUMENT_RESTRICTED",
            message=f"Instrument {intent.instrument!r} is on the policy restricted list.",
            details={"instrument": intent.instrument},
        )
    if strategy_limits and strategy_limits.allowed_instruments:
        if intent.instrument not in strategy_limits.allowed_instruments:
            return CheckResult(
                control_id="FCA-PTC-03",
                check_name="restricted_instrument",
                passed=False,
                code="INSTRUMENT_NOT_PERMITTED_FOR_STRATEGY",
                message=f"Instrument {intent.instrument!r} is not in strategy {intent.strategy_id!r} permitted universe.",
                details={"instrument": intent.instrument},
            )
    return CheckResult(
        control_id="FCA-PTC-03",
        check_name="restricted_instrument",
        passed=True,
        code="OK",
        message="Instrument is permitted.",
        details={"instrument": intent.instrument},
    )


def check_market_data_freshness(
    intent: OrderIntent,
    quote: Optional[MarketQuote],
    policy: PolicyVersion,
    now_utc: datetime,
) -> CheckResult:
    if quote is None:
        return CheckResult(
            control_id="FCA-REL-01",
            check_name="market_data_freshness",
            passed=False,
            code="MARKET_DATA_MISSING",
            message=f"No reference market quote available for {intent.instrument!r}; failing closed.",
            details={"instrument": intent.instrument},
        )
    if quote.currency != policy.base_currency:
        return CheckResult(
            control_id="FCA-REL-01",
            check_name="market_data_freshness",
            passed=False,
            code="QUOTE_CURRENCY_MISMATCH",
            message=f"Reference quote currency {quote.currency!r} mismatches policy currency {policy.base_currency!r}.",
        )
    if quote.mid <= Decimal("0") or quote.bid <= Decimal("0") or quote.ask <= Decimal("0") or quote.bid > quote.ask:
        return CheckResult(
            control_id="FCA-REL-01",
            check_name="market_data_freshness",
            passed=False,
            code="QUOTE_INVALID_PRICES",
            message=f"Reference quote for {intent.instrument!r} has invalid bid/ask/mid values.",
        )

    age_seconds = (now_utc - quote.timestamp_utc).total_seconds()
    if age_seconds < -MAX_FUTURE_CLOCK_SKEW_SECONDS:
        return CheckResult(
            control_id="FCA-REL-01",
            check_name="market_data_freshness",
            passed=False,
            code="QUOTE_FUTURE_TIMESTAMP",
            message=f"Reference quote timestamp {format_utc(quote.timestamp_utc)} is ahead of evaluation clock {format_utc(now_utc)}.",
            details={"age_seconds": round(age_seconds, 6)},
        )
    if age_seconds > policy.max_quote_age_seconds:
        return CheckResult(
            control_id="FCA-REL-01",
            check_name="market_data_freshness",
            passed=False,
            code="STALE_MARKET_DATA",
            message=(
                f"Reference quote for {intent.instrument!r} is stale: age {age_seconds:.3f}s exceeds "
                f"max_quote_age_seconds={policy.max_quote_age_seconds}s."
            ),
            details={
                "quote_timestamp_utc": format_utc(quote.timestamp_utc),
                "evaluation_utc": format_utc(now_utc),
                "age_seconds": round(age_seconds, 6),
                "max_quote_age_seconds": policy.max_quote_age_seconds,
            },
        )
    return CheckResult(
        control_id="FCA-REL-01",
        check_name="market_data_freshness",
        passed=True,
        code="OK",
        message="Reference market quote is fresh and valid.",
        details={
            "quote_timestamp_utc": format_utc(quote.timestamp_utc),
            "age_seconds": round(age_seconds, 6),
            "reference_mid": str(quote.mid),
        },
    )


def check_size_and_notional_limits(
    intent: OrderIntent,
    strategy_limits: StrategyLimits,
    policy: PolicyVersion,
) -> List[CheckResult]:
    results: List[CheckResult] = []
    if intent.quantity > strategy_limits.max_order_quantity:
        results.append(
            CheckResult(
                control_id="FCA-PTC-01",
                check_name="max_order_quantity",
                passed=False,
                code="ORDER_SIZE_LIMIT_EXCEEDED",
                message=(
                    f"Order quantity {intent.quantity} exceeds strategy limit "
                    f"{strategy_limits.max_order_quantity}."
                ),
                details={
                    "quantity": str(intent.quantity),
                    "limit": str(strategy_limits.max_order_quantity),
                },
            )
        )
    else:
        results.append(
            CheckResult(
                control_id="FCA-PTC-01",
                check_name="max_order_quantity",
                passed=True,
                code="OK",
                message="Order quantity within limit.",
                details={
                    "quantity": str(intent.quantity),
                    "limit": str(strategy_limits.max_order_quantity),
                },
            )
        )

    notional = compute_order_notional(intent, policy)
    if notional > strategy_limits.max_order_notional_gbp:
        results.append(
            CheckResult(
                control_id="FCA-PTC-01",
                check_name="max_order_notional",
                passed=False,
                code="ORDER_NOTIONAL_LIMIT_EXCEEDED",
                message=(
                    f"Order notional {notional} {policy.base_currency} exceeds strategy limit "
                    f"{strategy_limits.max_order_notional_gbp} {policy.base_currency}."
                ),
                details={
                    "notional_gbp": str(notional),
                    "limit_gbp": str(strategy_limits.max_order_notional_gbp),
                },
            )
        )
    else:
        results.append(
            CheckResult(
                control_id="FCA-PTC-01",
                check_name="max_order_notional",
                passed=True,
                code="OK",
                message="Order notional within limit.",
                details={
                    "notional_gbp": str(notional),
                    "limit_gbp": str(strategy_limits.max_order_notional_gbp),
                },
            )
        )
    return results


def check_price_collar(
    intent: OrderIntent,
    quote: MarketQuote,
    strategy_limits: StrategyLimits,
    policy: PolicyVersion,
) -> CheckResult:
    collar_bps = strategy_limits.price_collar_bps or policy.default_price_collar_bps
    deviation_bps = quantize_bps(
        (abs(intent.limit_price - quote.mid) / quote.mid) * TEN_THOUSAND,
        policy.rounding_mode,
    )
    if deviation_bps > collar_bps:
        return CheckResult(
            control_id="FCA-PTC-02",
            check_name="price_collar",
            passed=False,
            code="PRICE_COLLAR_BREACHED",
            message=(
                f"Limit price {intent.limit_price} deviates {deviation_bps} bps from reference mid "
                f"{quote.mid} (collar {collar_bps} bps)."
            ),
            details={
                "limit_price": str(intent.limit_price),
                "reference_mid": str(quote.mid),
                "deviation_bps": str(deviation_bps),
                "collar_bps": str(collar_bps),
            },
        )
    return CheckResult(
        control_id="FCA-PTC-02",
        check_name="price_collar",
        passed=True,
        code="OK",
        message="Limit price within reference price collar.",
        details={
            "limit_price": str(intent.limit_price),
            "reference_mid": str(quote.mid),
            "deviation_bps": str(deviation_bps),
            "collar_bps": str(collar_bps),
        },
    )


def evaluate_stateless_checks(
    intent: OrderIntent,
    strategy_record: Optional[StrategyRecord],
    quote: Optional[MarketQuote],
    policy: PolicyVersion,
    now_utc: datetime,
) -> Tuple[List[CheckResult], Optional[Decimal]]:
    """Run deterministic pre-trade checks that do not mutate stateful exposure or rate counters.

    Returns (checks, computed_notional_or_none).
    """
    checks: List[CheckResult] = []

    strat_check = check_strategy_approval(intent, strategy_record, policy)
    checks.append(strat_check)

    econ_check = check_order_economics(intent, policy)
    checks.append(econ_check)
    notional = compute_order_notional(intent, policy) if econ_check.passed else None

    strategy_limits = policy.strategy_limits.get(intent.strategy_id)
    checks.append(check_restricted_instrument(intent, policy, strategy_limits))

    freshness_check = check_market_data_freshness(intent, quote, policy, now_utc)
    checks.append(freshness_check)

    if strategy_limits is not None and econ_check.passed:
        checks.extend(check_size_and_notional_limits(intent, strategy_limits, policy))
        if freshness_check.passed and quote is not None:
            checks.append(check_price_collar(intent, quote, strategy_limits, policy))

    return checks, notional
