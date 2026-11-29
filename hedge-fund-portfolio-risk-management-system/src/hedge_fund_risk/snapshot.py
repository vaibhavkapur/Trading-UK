"""Position and market data snapshot loader, data quality controls, and GBP valuation."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import RiskConfig
from .models import (
    CashBalance,
    DataIssueSeverity,
    DataQualityIssue,
    FxQuote,
    MarketQuote,
    PositionInput,
    ValuationSnapshot,
    ValuedCash,
    ValuedPosition,
    parse_iso_timestamp,
    round_money,
    to_decimal,
)


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def load_positions_payload(path: Path) -> Tuple[Dict[str, Any], str]:
    raw = path.read_bytes()
    return json.loads(raw.decode("utf-8")), hashlib.sha256(raw).hexdigest()[:16]


def load_market_payload(path: Path) -> Tuple[Dict[str, Any], str]:
    raw = path.read_bytes()
    return json.loads(raw.decode("utf-8")), hashlib.sha256(raw).hexdigest()[:16]


def build_valuation_snapshot(
    positions_payload: Dict[str, Any],
    market_payload: Dict[str, Any],
    config: RiskConfig,
    input_hashes: Optional[Dict[str, str]] = None,
) -> ValuationSnapshot:
    """Validate snapshot completeness/staleness and value all positions & cash into GBP."""
    fund_id = str(positions_payload.get("fund_id", config.fund_id))
    as_of_date = dt.date.fromisoformat(str(positions_payload["as_of_date"]))
    as_of_ts = parse_iso_timestamp(str(positions_payload["as_of_timestamp"]))
    base_ccy = str(positions_payload.get("base_currency", config.base_currency)).upper()
    if base_ccy != config.base_currency:
        raise ValueError(
            f"Snapshot base currency {base_ccy} does not match config base currency {config.base_currency}"
        )

    issues: List[DataQualityIssue] = []
    missing_prices: List[str] = []
    missing_fx: List[str] = []
    stale_quotes: List[str] = []

    # Parse FX quotes
    fx_quotes: Dict[str, FxQuote] = {}
    for ccy_raw, fx_raw in market_payload.get("fx_rates_to_gbp", {}).items():
        ccy = str(ccy_raw).upper()
        rate = to_decimal(fx_raw["rate"])
        if rate <= Decimal("0"):
            issues.append(
                DataQualityIssue(
                    code="INVALID_FX_RATE",
                    severity=DataIssueSeverity.ERROR,
                    subject=ccy,
                    message=f"Non-positive FX rate {rate} for {ccy}->{base_ccy}.",
                )
            )
            missing_fx.append(ccy)
            continue
        ts = parse_iso_timestamp(str(fx_raw["timestamp"]))
        age_minutes = (as_of_ts - ts).total_seconds() / 60.0
        if age_minutes > config.data_quality.max_fx_age_minutes:
            stale_quotes.append(f"FX:{ccy}")
            issues.append(
                DataQualityIssue(
                    code="STALE_FX_QUOTE",
                    severity=(
                        DataIssueSeverity.ERROR
                        if config.data_quality.block_report_on_stale_data
                        else DataIssueSeverity.WARNING
                    ),
                    subject=f"FX:{ccy}",
                    message=(
                        f"FX quote {ccy}/{base_ccy} is stale ({age_minutes:.1f}m old; "
                        f"limit {config.data_quality.max_fx_age_minutes}m)."
                    ),
                )
            )
        fx_quotes[ccy] = FxQuote(
            currency=ccy,
            rate_to_gbp=rate,
            timestamp=ts,
            source=str(fx_raw.get("source", "UNKNOWN")),
        )

    # Parse market quotes
    market_quotes: Dict[str, MarketQuote] = {}
    for inst_id, q_raw in market_payload.get("quotes", {}).items():
        if q_raw is None or q_raw.get("price") is None:
            continue
        price = to_decimal(q_raw["price"])
        if price <= Decimal("0"):
            issues.append(
                DataQualityIssue(
                    code="INVALID_PRICE",
                    severity=DataIssueSeverity.ERROR,
                    subject=inst_id,
                    message=f"Non-positive market price {price} for {inst_id}.",
                )
            )
            missing_prices.append(inst_id)
            continue
        ts = parse_iso_timestamp(str(q_raw["timestamp"]))
        age_minutes = (as_of_ts - ts).total_seconds() / 60.0
        if age_minutes > config.data_quality.max_price_age_minutes:
            stale_quotes.append(inst_id)
            issues.append(
                DataQualityIssue(
                    code="STALE_MARKET_PRICE",
                    severity=(
                        DataIssueSeverity.ERROR
                        if config.data_quality.block_report_on_stale_data
                        else DataIssueSeverity.WARNING
                    ),
                    subject=inst_id,
                    message=(
                        f"Market price for {inst_id} is stale ({age_minutes:.1f}m old; "
                        f"limit {config.data_quality.max_price_age_minutes}m)."
                    ),
                )
            )
        underlying_raw = q_raw.get("underlying_price")
        market_quotes[inst_id] = MarketQuote(
            instrument_id=inst_id,
            price=price,
            currency=str(q_raw["currency"]).upper(),
            timestamp=ts,
            adv_units=to_decimal(q_raw.get("adv_units", "0")),
            bid_ask_bps=float(q_raw.get("bid_ask_bps", 0.0)),
            modified_duration=float(q_raw.get("modified_duration", 0.0)),
            delta=float(q_raw.get("delta", 1.0)),
            gamma=float(q_raw.get("gamma", 0.0)),
            underlying_price=to_decimal(underlying_raw) if underlying_raw is not None else price,
            factor_betas={str(k): float(v) for k, v in q_raw.get("factor_betas", {}).items()},
        )

    # Value cash balances into GBP
    valued_cash: List[ValuedCash] = []
    total_cash_gbp = Decimal("0.00")
    for raw_cash in positions_payload.get("cash_balances", []):
        cb = CashBalance(
            currency=str(raw_cash["currency"]).upper(),
            amount=to_decimal(raw_cash["amount"]),
        )
        fx = fx_quotes.get(cb.currency)
        if fx is None:
            if cb.currency not in missing_fx:
                missing_fx.append(cb.currency)
            issues.append(
                DataQualityIssue(
                    code="MISSING_FX_RATE",
                    severity=DataIssueSeverity.ERROR,
                    subject=f"CASH:{cb.currency}",
                    message=f"Missing FX rate to convert cash balance in {cb.currency} to {base_ccy}.",
                )
            )
            continue
        gbp_val = round_money(
            cb.amount * fx.rate_to_gbp,
            decimal_places=config.money_decimal_places,
            rounding_mode=config.rounding_mode,
        )
        valued_cash.append(
            ValuedCash(
                currency=cb.currency,
                local_amount=round_money(cb.amount, config.money_decimal_places, config.rounding_mode),
                fx_rate_to_gbp=fx.rate_to_gbp,
                gbp_value=gbp_val,
                fx_timestamp=fx.timestamp,
            )
        )
        total_cash_gbp += gbp_val

    # Value positions into GBP
    prelim_positions: List[Tuple[PositionInput, MarketQuote, FxQuote, Decimal, Decimal, Decimal]] = []
    total_positions_mv_gbp = Decimal("0.00")

    for raw_pos in positions_payload.get("positions", []):
        pos = PositionInput(
            instrument_id=str(raw_pos["instrument_id"]),
            name=str(raw_pos["name"]),
            asset_class=str(raw_pos["asset_class"]),
            sector=str(raw_pos["sector"]),
            region=str(raw_pos["region"]),
            currency=str(raw_pos["currency"]).upper(),
            quantity=to_decimal(raw_pos["quantity"]),
            contract_multiplier=to_decimal(raw_pos.get("contract_multiplier", "1")),
            is_nonlinear=bool(raw_pos.get("is_nonlinear", False)),
            strategy_book=str(raw_pos.get("strategy_book", "CORE")),
        )
        quote = market_quotes.get(pos.instrument_id)
        if quote is None:
            if pos.instrument_id not in missing_prices:
                missing_prices.append(pos.instrument_id)
            issues.append(
                DataQualityIssue(
                    code="MISSING_MARKET_PRICE",
                    severity=DataIssueSeverity.ERROR,
                    subject=pos.instrument_id,
                    message=f"Missing market price for position {pos.instrument_id}.",
                )
            )
            continue

        if quote.currency != pos.currency:
            issues.append(
                DataQualityIssue(
                    code="CURRENCY_MISMATCH",
                    severity=DataIssueSeverity.ERROR,
                    subject=pos.instrument_id,
                    message=(
                        f"Position currency {pos.currency} does not match quote currency {quote.currency} "
                        f"for {pos.instrument_id}."
                    ),
                )
            )
            if pos.instrument_id not in missing_prices:
                missing_prices.append(pos.instrument_id)
            continue

        fx = fx_quotes.get(pos.currency)
        if fx is None:
            if pos.currency not in missing_fx:
                missing_fx.append(pos.currency)
            issues.append(
                DataQualityIssue(
                    code="MISSING_FX_RATE",
                    severity=DataIssueSeverity.ERROR,
                    subject=pos.instrument_id,
                    message=f"Missing FX rate {pos.currency}/{base_ccy} for position {pos.instrument_id}.",
                )
            )
            continue

        mv_local = round_money(
            pos.quantity * quote.price * pos.contract_multiplier,
            decimal_places=config.money_decimal_places,
            rounding_mode=config.rounding_mode,
        )
        mv_gbp = round_money(
            pos.quantity * quote.price * pos.contract_multiplier * fx.rate_to_gbp,
            decimal_places=config.money_decimal_places,
            rounding_mode=config.rounding_mode,
        )
        if pos.is_nonlinear and quote.underlying_price is not None:
            delta_exp_gbp = round_money(
                pos.quantity
                * to_decimal(quote.delta)
                * quote.underlying_price
                * pos.contract_multiplier
                * fx.rate_to_gbp,
                decimal_places=config.money_decimal_places,
                rounding_mode=config.rounding_mode,
            )
        else:
            delta_exp_gbp = mv_gbp

        total_positions_mv_gbp += mv_gbp
        prelim_positions.append((pos, quote, fx, mv_local, mv_gbp, delta_exp_gbp))

    total_cash_gbp = round_money(total_cash_gbp, config.money_decimal_places, config.rounding_mode)
    total_positions_mv_gbp = round_money(
        total_positions_mv_gbp, config.money_decimal_places, config.rounding_mode
    )
    nav_gbp = round_money(
        total_cash_gbp + total_positions_mv_gbp,
        config.money_decimal_places,
        config.rounding_mode,
    )

    valued_positions: List[ValuedPosition] = []
    nav_float = float(nav_gbp)
    for pos, quote, fx, mv_local, mv_gbp, delta_exp_gbp in prelim_positions:
        weight_pct = (float(mv_gbp) / nav_float) if nav_float != 0.0 else 0.0
        valued_positions.append(
            ValuedPosition(
                position=pos,
                price_local=quote.price,
                fx_rate_to_gbp=fx.rate_to_gbp,
                market_value_local=mv_local,
                market_value_gbp=mv_gbp,
                delta_exposure_gbp=delta_exp_gbp,
                weight_nav_pct=weight_pct,
                price_timestamp=quote.timestamp,
                fx_timestamp=fx.timestamp,
                quote=quote,
            )
        )

    has_blocking_errors = any(issue.severity == DataIssueSeverity.ERROR for issue in issues)
    is_complete = (not missing_prices) and (not missing_fx) and (not has_blocking_errors)

    return ValuationSnapshot(
        fund_id=fund_id,
        as_of_date=as_of_date,
        as_of_timestamp=as_of_ts,
        base_currency=base_ccy,
        valued_positions=tuple(valued_positions),
        valued_cash=tuple(valued_cash),
        total_cash_gbp=total_cash_gbp,
        total_positions_mv_gbp=total_positions_mv_gbp,
        nav_gbp=nav_gbp,
        data_issues=tuple(issues),
        missing_prices=tuple(sorted(set(missing_prices))),
        missing_fx=tuple(sorted(set(missing_fx))),
        stale_quotes=tuple(sorted(set(stale_quotes))),
        is_complete=is_complete,
        input_hashes=dict(input_hashes or {}),
    )
