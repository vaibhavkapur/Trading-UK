"""Portfolio Greek aggregation with exact Decimal money quantities and limit checks."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Dict, List, Optional, Sequence

from options_engine.config import EngineConfig
from options_engine.math_utils import quantize_decimal, quantize_money
from options_engine.models import Currency, PortfolioPosition, PricingResult
from options_engine.pricing.dispatcher import price_option
from options_engine.validation import (
    compute_time_to_expiry,
    resolve_pricing_model,
    validate_contract,
    validate_market_data,
)


@dataclass(frozen=True)
class PositionValuation:
    position_id: str
    book: str
    contract_id: str
    underlying: str
    currency: Currency
    quantity: Decimal
    multiplier: Decimal
    unit_price: Decimal
    market_value: Decimal
    gross_notional: Decimal
    delta_units: float
    delta_notional: Decimal
    gamma_1pct_cash: Decimal
    vega_per_1pct_cash: Decimal
    theta_per_day_cash: Decimal
    rho_per_1bp_cash: Decimal
    pricing_result: PricingResult

    def to_dict(self) -> Dict[str, object]:
        return {
            "position_id": self.position_id,
            "book": self.book,
            "contract_id": self.contract_id,
            "underlying": self.underlying,
            "currency": self.currency.value,
            "quantity": str(self.quantity),
            "multiplier": str(self.multiplier),
            "unit_price": str(self.unit_price),
            "market_value": str(self.market_value),
            "gross_notional": str(self.gross_notional),
            "delta_units": self.delta_units,
            "delta_notional": str(self.delta_notional),
            "gamma_1pct_cash": str(self.gamma_1pct_cash),
            "vega_per_1pct_cash": str(self.vega_per_1pct_cash),
            "theta_per_day_cash": str(self.theta_per_day_cash),
            "rho_per_1bp_cash": str(self.rho_per_1bp_cash),
            "model": self.pricing_result.model.value,
        }


@dataclass(frozen=True)
class CurrencyPortfolioTotals:
    currency: Currency
    position_count: int
    total_market_value: Decimal
    total_gross_notional: Decimal
    net_delta_notional: Decimal
    net_gamma_1pct_cash: Decimal
    net_vega_per_1pct_cash: Decimal
    net_theta_per_day_cash: Decimal
    net_rho_per_1bp_cash: Decimal

    def to_dict(self) -> Dict[str, object]:
        return {
            "currency": self.currency.value,
            "position_count": self.position_count,
            "total_market_value": str(self.total_market_value),
            "total_gross_notional": str(self.total_gross_notional),
            "net_delta_notional": str(self.net_delta_notional),
            "net_gamma_1pct_cash": str(self.net_gamma_1pct_cash),
            "net_vega_per_1pct_cash": str(self.net_vega_per_1pct_cash),
            "net_theta_per_day_cash": str(self.net_theta_per_day_cash),
            "net_rho_per_1bp_cash": str(self.net_rho_per_1bp_cash),
        }


@dataclass(frozen=True)
class PortfolioValuationReport:
    correlation_id: str
    config_version: str
    positions: List[PositionValuation]
    totals_by_currency: Dict[str, CurrencyPortfolioTotals]
    totals_by_underlying: Dict[str, Dict[str, str]]
    limit_breaches: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, object]:
        return {
            "correlation_id": self.correlation_id,
            "config_version": self.config_version,
            "position_count": len(self.positions),
            "positions": [p.to_dict() for p in self.positions],
            "totals_by_currency": {k: v.to_dict() for k, v in self.totals_by_currency.items()},
            "totals_by_underlying": self.totals_by_underlying,
            "limit_breaches": list(self.limit_breaches),
            "warnings": list(self.warnings),
        }


def aggregate_portfolio(
    positions: Sequence[PortfolioPosition],
    valuation_time: datetime,
    config: EngineConfig,
    correlation_id: str,
) -> PortfolioValuationReport:
    """Price and aggregate a European options portfolio grouped by currency and underlying."""
    rounding_mode = config.money_rounding.rounding_mode
    unit_decimals = config.money_rounding.unit_price_decimals

    valuations: List[PositionValuation] = []
    warnings: List[str] = []

    for pos in positions:
        validate_contract(pos.contract, config)
        md_warnings = validate_market_data(pos.contract, pos.market, valuation_time, config)
        model = resolve_pricing_model(pos.contract)
        t_years, is_expired, exp_warnings = compute_time_to_expiry(pos.contract, valuation_time)
        pos_warnings = md_warnings + exp_warnings
        warnings.extend(pos_warnings)

        raw = price_option(
            model=model,
            spot_or_forward=pos.market.spot_or_forward,
            strike=float(pos.contract.strike),
            time_to_expiry=t_years,
            risk_free_rate=pos.market.risk_free_rate,
            dividend_yield=pos.market.dividend_yield,
            volatility=pos.market.volatility,
            option_type=pos.contract.option_type,
        )

        ccy = pos.contract.currency
        ccy_decimals = config.money_rounding.currency_decimals.get(ccy.value, 2)
        unit_price_dec = quantize_money(raw.price, unit_decimals, rounding_mode)
        contract_value = quantize_decimal(unit_price_dec * pos.contract.multiplier, ccy_decimals, rounding_mode)
        market_value = quantize_decimal(
            Decimal(str(raw.price)) * pos.contract.multiplier * pos.quantity,
            ccy_decimals,
            rounding_mode,
        )
        gross_notional = quantize_decimal(
            abs(pos.quantity) * pos.contract.multiplier * Decimal(str(pos.market.spot_or_forward)),
            ccy_decimals,
            rounding_mode,
        )

        scale = float(pos.quantity * pos.contract.multiplier)
        spot = pos.market.spot_or_forward
        delta_units = raw.greeks.delta * scale
        delta_notional = quantize_money(delta_units * spot, ccy_decimals, rounding_mode)
        # Cash gamma for a 1% move in spot: 0.5 * Gamma * (0.01 * S)^2 * scale (or linear delta cash change: Gamma * 0.01 * S^2 * scale)
        # Standard desk convention: 1% Gamma Cash (change in cash delta for 1% spot move) = Gamma * (0.01 * S) * S * scale
        gamma_1pct_cash = quantize_money(raw.greeks.gamma * (0.01 * spot) * spot * scale, ccy_decimals, rounding_mode)
        vega_1pct_cash = quantize_money(raw.greeks.vega_per_1pct * scale, ccy_decimals, rounding_mode)
        theta_day_cash = quantize_money(raw.greeks.theta_per_day * scale, ccy_decimals, rounding_mode)
        rho_1bp_cash = quantize_money(raw.greeks.rho_per_1bp * scale, ccy_decimals, rounding_mode)

        pricing_res = PricingResult(
            contract_id=pos.contract.contract_id,
            model=model,
            currency=ccy,
            unit_price=raw.price,
            unit_price_decimal=unit_price_dec,
            contract_value=contract_value,
            intrinsic_value=raw.intrinsic_value,
            time_value=raw.time_value,
            time_to_expiry_years=t_years,
            forward_price=raw.forward_price,
            discount_factor=raw.discount_factor,
            greeks=raw.greeks,
            d1=raw.d1,
            d2=raw.d2,
            is_expired=is_expired,
            correlation_id=correlation_id,
            config_version=config.config_version,
            warnings=pos_warnings,
        )

        valuations.append(
            PositionValuation(
                position_id=pos.position_id,
                book=pos.book,
                contract_id=pos.contract.contract_id,
                underlying=pos.contract.underlying,
                currency=ccy,
                quantity=pos.quantity,
                multiplier=pos.contract.multiplier,
                unit_price=unit_price_dec,
                market_value=market_value,
                gross_notional=gross_notional,
                delta_units=delta_units,
                delta_notional=delta_notional,
                gamma_1pct_cash=gamma_1pct_cash,
                vega_per_1pct_cash=vega_1pct_cash,
                theta_per_day_cash=theta_day_cash,
                rho_per_1bp_cash=rho_1bp_cash,
                pricing_result=pricing_res,
            )
        )

    # Aggregate by currency (never sum GBP and EUR into a mixed-currency total)
    by_ccy_buckets: Dict[Currency, List[PositionValuation]] = {}
    by_underlying_buckets: Dict[str, List[PositionValuation]] = {}
    for val in valuations:
        by_ccy_buckets.setdefault(val.currency, []).append(val)
        by_underlying_buckets.setdefault(val.underlying, []).append(val)

    totals_by_currency: Dict[str, CurrencyPortfolioTotals] = {}
    limit_breaches: List[str] = []
    limits = config.portfolio_limits

    for ccy, items in sorted(by_ccy_buckets.items(), key=lambda kv: kv[0].value):
        dec = config.money_rounding.currency_decimals.get(ccy.value, 2)
        tot_mv = quantize_decimal(sum((p.market_value for p in items), Decimal("0")), dec, rounding_mode)
        tot_gross = quantize_decimal(sum((p.gross_notional for p in items), Decimal("0")), dec, rounding_mode)
        net_delta = quantize_decimal(sum((p.delta_notional for p in items), Decimal("0")), dec, rounding_mode)
        net_gamma = quantize_decimal(sum((p.gamma_1pct_cash for p in items), Decimal("0")), dec, rounding_mode)
        net_vega = quantize_decimal(sum((p.vega_per_1pct_cash for p in items), Decimal("0")), dec, rounding_mode)
        net_theta = quantize_decimal(sum((p.theta_per_day_cash for p in items), Decimal("0")), dec, rounding_mode)
        net_rho = quantize_decimal(sum((p.rho_per_1bp_cash for p in items), Decimal("0")), dec, rounding_mode)

        totals_by_currency[ccy.value] = CurrencyPortfolioTotals(
            currency=ccy,
            position_count=len(items),
            total_market_value=tot_mv,
            total_gross_notional=tot_gross,
            net_delta_notional=net_delta,
            net_gamma_1pct_cash=net_gamma,
            net_vega_per_1pct_cash=net_vega,
            net_theta_per_day_cash=net_theta,
            net_rho_per_1bp_cash=net_rho,
        )

        if abs(net_delta) > limits.max_abs_net_delta_notional:
            limit_breaches.append(
                f"[{ccy.value}] Net delta notional {net_delta} exceeds limit {limits.max_abs_net_delta_notional}."
            )
        if abs(net_vega) > limits.max_abs_net_vega_per_1pct:
            limit_breaches.append(
                f"[{ccy.value}] Net vega/1% {net_vega} exceeds limit {limits.max_abs_net_vega_per_1pct}."
            )
        if tot_gross > limits.max_gross_notional:
            limit_breaches.append(
                f"[{ccy.value}] Gross notional {tot_gross} exceeds limit {limits.max_gross_notional}."
            )

    totals_by_underlying: Dict[str, Dict[str, str]] = {}
    for und, items in sorted(by_underlying_buckets.items()):
        ccy = items[0].currency
        dec = config.money_rounding.currency_decimals.get(ccy.value, 2)
        totals_by_underlying[und] = {
            "currency": ccy.value,
            "market_value": str(quantize_decimal(sum((p.market_value for p in items), Decimal("0")), dec, rounding_mode)),
            "delta_notional": str(quantize_decimal(sum((p.delta_notional for p in items), Decimal("0")), dec, rounding_mode)),
            "vega_per_1pct_cash": str(quantize_decimal(sum((p.vega_per_1pct_cash for p in items), Decimal("0")), dec, rounding_mode)),
            "theta_per_day_cash": str(quantize_decimal(sum((p.theta_per_day_cash for p in items), Decimal("0")), dec, rounding_mode)),
        }

    return PortfolioValuationReport(
        correlation_id=correlation_id,
        config_version=config.config_version,
        positions=valuations,
        totals_by_currency=totals_by_currency,
        totals_by_underlying=totals_by_underlying,
        limit_breaches=limit_breaches,
        warnings=warnings,
    )
