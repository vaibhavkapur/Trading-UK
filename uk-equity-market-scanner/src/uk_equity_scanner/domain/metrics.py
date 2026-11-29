"""Null-safe volume, volatility, momentum, and point-in-time financial ratio engine.

All monetary values use exact Decimal arithmetic normalized to GBP.
Statistical metrics (annualized volatility, momentum, ratios) use documented
floating-point tolerances and strictly return None rather than raising or
producing NaN/Inf when denominators are zero/negative or history is insufficient.
"""

from __future__ import annotations

import math
from decimal import Decimal
from typing import List, Optional, Sequence

from uk_equity_scanner.domain.currency import (
    compute_market_cap_gbp,
    compute_notional_gbp,
    normalize_to_gbp,
)
from uk_equity_scanner.domain.models import (
    EquityMetrics,
    FinancialStatement,
    Instrument,
    OHLCVBar,
    Quote,
    ScannerConfig,
)


def _safe_round(value: Optional[float], digits: int = 6) -> Optional[float]:
    if value is None or not math.isfinite(value):
        return None
    return round(value, digits)


def _adjusted_close_gbp(bar: OHLCVBar, config: ScannerConfig) -> Decimal:
    """Normalize bar close to GBP and apply split adjustment factor."""
    close_gbp = normalize_to_gbp(
        bar.close_native,
        bar.currency,
        quantize_to=config.price_gbp_places,
        rounding=config.rounding_mode,
    )
    adjusted = close_gbp * bar.adjustment_factor
    return adjusted.quantize(config.price_gbp_places, rounding=config.rounding_mode)


def _compute_momentum(
    adjusted_closes: Sequence[Decimal],
    current_price_gbp: Optional[Decimal],
    window_days: int,
) -> Optional[float]:
    """Compute simple percentage return over `window_days` trading bars.

    If `current_price_gbp` is provided, measures return from the close `window_days`
    bars prior to the latest point up to `current_price_gbp` (or latest close).
    """
    if window_days <= 0 or len(adjusted_closes) < window_days:
        return None
    base_price = adjusted_closes[-window_days]
    end_price = current_price_gbp if current_price_gbp is not None else adjusted_closes[-1]
    if base_price <= Decimal("0") or end_price <= Decimal("0"):
        return None
    ret = float((end_price - base_price) / base_price)
    return _safe_round(ret, 6)


def _compute_annualized_volatility(
    adjusted_closes: Sequence[Decimal],
    window_days: int,
    trading_days_per_year: int,
    min_observations: int,
) -> Optional[float]:
    """Compute sample annualized log-return volatility over trailing `window_days` returns."""
    if len(adjusted_closes) < min_observations + 1:
        return None
    series = adjusted_closes[-(window_days + 1) :]
    returns: List[float] = []
    for prev_p, curr_p in zip(series[:-1], series[1:]):
        if prev_p <= Decimal("0") or curr_p <= Decimal("0"):
            return None
        returns.append(math.log(float(curr_p) / float(prev_p)))
    if len(returns) < min_observations:
        return None
    mean_ret = sum(returns) / len(returns)
    variance = sum((r - mean_ret) ** 2 for r in returns) / (len(returns) - 1)
    if variance < 0:
        return None
    ann_vol = math.sqrt(variance) * math.sqrt(trading_days_per_year)
    return _safe_round(ann_vol, 6)


def _safe_ratio(
    numerator: Optional[Decimal],
    denominator: Optional[Decimal],
    *,
    require_positive_denominator: bool = True,
    scale: float = 1.0,
    digits: int = 4,
) -> Optional[float]:
    if numerator is None or denominator is None:
        return None
    if require_positive_denominator:
        if denominator <= Decimal("0"):
            return None
    else:
        if denominator == Decimal("0"):
            return None
    val = (float(numerator) / float(denominator)) * scale
    return _safe_round(val, digits)


def compute_equity_metrics(
    instrument: Instrument,
    quote: Optional[Quote],
    pit_bars: Sequence[OHLCVBar],
    pit_statement: Optional[FinancialStatement],
    config: ScannerConfig,
) -> EquityMetrics:
    """Compute all normalized GBP market, liquidity, volatility, momentum, and ratio metrics."""
    # Price normalization
    price_native: Optional[Decimal] = None
    native_currency = instrument.exchange_currency
    price_gbp: Optional[Decimal] = None
    bid_gbp: Optional[Decimal] = None
    ask_gbp: Optional[Decimal] = None
    spread_bps: Optional[float] = None
    latest_volume: Optional[int] = None
    latest_value_traded_gbp: Optional[Decimal] = None

    if quote is not None and quote.price_native > Decimal("0") and quote.currency.upper() in config.supported_exchange_currencies:
        price_native = quote.price_native
        native_currency = quote.currency.upper()
        price_gbp = normalize_to_gbp(
            quote.price_native,
            quote.currency,
            quantize_to=config.price_gbp_places,
            rounding=config.rounding_mode,
        )
        if quote.bid_native > Decimal("0") and quote.ask_native > Decimal("0"):
            bid_gbp = normalize_to_gbp(
                quote.bid_native,
                quote.currency,
                quantize_to=config.price_gbp_places,
                rounding=config.rounding_mode,
            )
            ask_gbp = normalize_to_gbp(
                quote.ask_native,
                quote.currency,
                quantize_to=config.price_gbp_places,
                rounding=config.rounding_mode,
            )
            mid = (bid_gbp + ask_gbp) / Decimal("2")
            if mid > Decimal("0") and ask_gbp >= bid_gbp:
                spread_bps = _safe_round(float((ask_gbp - bid_gbp) / mid) * 10000.0, 2)
        latest_volume = quote.volume
        if quote.volume >= 0:
            latest_value_traded_gbp = compute_notional_gbp(
                quote.price_native, quote.currency, quote.volume, config
            )
    elif pit_bars:
        last_bar = pit_bars[-1]
        if last_bar.close_native > Decimal("0") and last_bar.currency.upper() in config.supported_exchange_currencies:
            price_native = last_bar.close_native
            native_currency = last_bar.currency.upper()
            price_gbp = _adjusted_close_gbp(last_bar, config)
            latest_volume = last_bar.volume
            latest_value_traded_gbp = compute_notional_gbp(
                last_bar.close_native, last_bar.currency, last_bar.volume, config
            )

    # OHLCV derived metrics (null-safe)
    adjusted_closes: List[Decimal] = []
    bar_volumes: List[int] = []
    bar_notional_gbp: List[Decimal] = []
    for bar in pit_bars:
        if bar.close_native <= Decimal("0") or bar.currency.upper() not in config.supported_exchange_currencies:
            continue
        adj_close = _adjusted_close_gbp(bar, config)
        adjusted_closes.append(adj_close)
        bar_volumes.append(max(0, bar.volume))
        bar_notional_gbp.append(
            (adj_close * Decimal(max(0, bar.volume))).quantize(
                config.money_gbp_places, rounding=config.rounding_mode
            )
        )

    adv_window = config.adv_window_days
    adv_20d: Optional[float] = None
    adv_value_gbp_20d: Optional[Decimal] = None
    rel_volume: Optional[float] = None
    sma_20_gbp: Optional[Decimal] = None
    price_vs_sma20: Optional[float] = None

    if len(bar_volumes) >= min(5, adv_window):
        recent_vols = bar_volumes[-adv_window:]
        recent_vals = bar_notional_gbp[-adv_window:]
        adv_20d = _safe_round(sum(recent_vols) / len(recent_vols), 2)
        adv_value_gbp_20d = (
            sum(recent_vals, Decimal("0")) / Decimal(len(recent_vals))
        ).quantize(config.money_gbp_places, rounding=config.rounding_mode)
        if latest_volume is not None and adv_20d is not None and adv_20d > 0:
            rel_volume = _safe_round(latest_volume / adv_20d, 4)

    if len(adjusted_closes) >= adv_window:
        recent_closes = adjusted_closes[-adv_window:]
        sma_20_gbp = (
            sum(recent_closes, Decimal("0")) / Decimal(len(recent_closes))
        ).quantize(config.price_gbp_places, rounding=config.rounding_mode)
        if price_gbp is not None and sma_20_gbp > Decimal("0"):
            price_vs_sma20 = _safe_round(float((price_gbp - sma_20_gbp) / sma_20_gbp), 6)

    volatility_20d = _compute_annualized_volatility(
        adjusted_closes,
        window_days=config.volatility_window_days,
        trading_days_per_year=config.trading_days_per_year,
        min_observations=config.min_volatility_observations,
    )

    momentum_5d = _compute_momentum(adjusted_closes, price_gbp, 5)
    momentum_20d = _compute_momentum(adjusted_closes, price_gbp, 20)
    momentum_60d = _compute_momentum(adjusted_closes, price_gbp, 60)

    # Shares outstanding: prefer PIT filing shares when available, else instrument master
    shares_out = instrument.shares_outstanding
    if pit_statement is not None and pit_statement.shares_outstanding is not None and pit_statement.shares_outstanding > 0:
        shares_out = pit_statement.shares_outstanding

    market_cap_gbp: Optional[Decimal] = None
    if price_native is not None and shares_out > 0 and native_currency in config.supported_exchange_currencies:
        market_cap_gbp = compute_market_cap_gbp(
            price_native, native_currency, shares_out, config
        )

    # Financial ratios (null-safe; never divide by <= 0 for valuation multiples)
    pe_ratio: Optional[float] = None
    pb_ratio: Optional[float] = None
    ev_ebitda: Optional[float] = None
    dividend_yield_pct: Optional[float] = None
    debt_to_equity: Optional[float] = None
    roe_pct: Optional[float] = None

    if pit_statement is not None:
        if market_cap_gbp is not None:
            pe_ratio = _safe_ratio(
                market_cap_gbp,
                pit_statement.net_income_gbp,
                require_positive_denominator=True,
                digits=2,
            )
            pb_ratio = _safe_ratio(
                market_cap_gbp,
                pit_statement.total_equity_gbp,
                require_positive_denominator=True,
                digits=2,
            )
            if (
                pit_statement.total_debt_gbp is not None
                and pit_statement.cash_and_equivalents_gbp is not None
                and pit_statement.ebitda_gbp is not None
            ):
                enterprise_value = (
                    market_cap_gbp
                    + pit_statement.total_debt_gbp
                    - pit_statement.cash_and_equivalents_gbp
                )
                if enterprise_value > Decimal("0"):
                    ev_ebitda = _safe_ratio(
                        enterprise_value,
                        pit_statement.ebitda_gbp,
                        require_positive_denominator=True,
                        digits=2,
                    )

        if price_gbp is not None and pit_statement.dividends_per_share_gbp is not None:
            if pit_statement.dividends_per_share_gbp >= Decimal("0"):
                dividend_yield_pct = _safe_ratio(
                    pit_statement.dividends_per_share_gbp,
                    price_gbp,
                    require_positive_denominator=True,
                    scale=100.0,
                    digits=2,
                )

        debt_to_equity = _safe_ratio(
            pit_statement.total_debt_gbp,
            pit_statement.total_equity_gbp,
            require_positive_denominator=True,
            digits=3,
        )
        roe_pct = _safe_ratio(
            pit_statement.net_income_gbp,
            pit_statement.total_equity_gbp,
            require_positive_denominator=True,
            scale=100.0,
            digits=2,
        )

    return EquityMetrics(
        price_native=price_native,
        native_currency=native_currency,
        price_gbp=price_gbp,
        bid_gbp=bid_gbp,
        ask_gbp=ask_gbp,
        spread_bps=spread_bps,
        latest_volume=latest_volume,
        latest_value_traded_gbp=latest_value_traded_gbp,
        adv_20d=adv_20d,
        adv_value_gbp_20d=adv_value_gbp_20d,
        rel_volume=rel_volume,
        volatility_20d=volatility_20d,
        momentum_5d=momentum_5d,
        momentum_20d=momentum_20d,
        momentum_60d=momentum_60d,
        sma_20_gbp=sma_20_gbp,
        price_vs_sma20=price_vs_sma20,
        shares_outstanding=shares_out,
        market_cap_gbp=market_cap_gbp,
        pe_ratio=pe_ratio,
        pb_ratio=pb_ratio,
        ev_ebitda=ev_ebitda,
        dividend_yield_pct=dividend_yield_pct,
        debt_to_equity=debt_to_equity,
        roe_pct=roe_pct,
    )
