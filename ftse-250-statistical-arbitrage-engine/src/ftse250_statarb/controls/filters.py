"""Point-in-time liquidity, stale-data, borrow locate, and exposure limit gates."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import List, Tuple

from ..config import EngineConfig
from ..data.store import MarketDataStore
from ..models import LocateStatus, PairDirection


@dataclass(frozen=True)
class PreTradeCheckResult:
    allowed: bool
    reasons: Tuple[str, ...] = ()


def check_training_window_eligibility(
    store: MarketDataStore,
    config: EngineConfig,
    symbol: str,
    train_start: date,
    train_end: date,
) -> List[str]:
    """Check point-in-time index membership, liquidity, and borrow feasibility on training window."""
    reasons: List[str] = []
    ucfg = config.universe
    bcfg = config.borrow

    if ucfg.require_index_member and not store.is_index_member(symbol, train_end):
        reasons.append("not_index_member_at_train_end")

    # Inspect trailing bars within [train_start, train_end]
    adv_vals: List[Decimal] = []
    spread_vals: List[Decimal] = []
    avail_days = 0
    total_days = 0
    fee_vals: List[Decimal] = []

    for d in store.trading_dates:
        if d < train_start:
            continue
        if d > train_end:
            break
        bar = store.get_bar(d, symbol)
        if bar is None:
            continue
        total_days += 1
        adv_vals.append(bar.adv_20d_gbp)
        spread_vals.append(bar.bid_ask_spread_bps)
        bq = store.get_borrow(d, symbol)
        if bq is not None:
            if bq.locate_status != LocateStatus.UNAVAILABLE and bq.available_shares > 0:
                avail_days += 1
            fee_vals.append(bq.borrow_fee_bps)

    if total_days == 0:
        reasons.append("no_training_bars")
        return reasons

    # Use median ADV and spread on the trailing 20 training sessions
    recent_adv = sorted(adv_vals[-20:])
    med_adv = recent_adv[len(recent_adv) // 2]
    if med_adv < ucfg.min_adv_gbp:
        reasons.append(f"illiquid_adv:{med_adv}<{ucfg.min_adv_gbp}")

    recent_spread = sorted(spread_vals[-20:])
    med_spread = recent_spread[len(recent_spread) // 2]
    if med_spread > ucfg.max_spread_bps:
        reasons.append(f"wide_spread:{med_spread}bps>{ucfg.max_spread_bps}bps")

    if bcfg.require_locate:
        locate_ratio = avail_days / max(1, total_days)
        if locate_ratio < 0.80:
            reasons.append(f"unreliable_borrow_locate:{locate_ratio:.0%}<80%")
        if fee_vals:
            recent_fees = sorted(fee_vals[-20:])
            med_fee = recent_fees[len(recent_fees) // 2]
            if med_fee > bcfg.max_borrow_fee_bps:
                reasons.append(f"excessive_borrow_fee:{med_fee}bps>{bcfg.max_borrow_fee_bps}bps")

    return reasons


def check_pair_open_gates(
    store: MarketDataStore,
    config: EngineConfig,
    trade_date: date,
    leg_a: str,
    leg_b: str,
    direction: PairDirection,
    target_shares_a: int,
    target_shares_b: int,
    current_gross_exposure_gbp: Decimal,
    current_net_exposure_gbp: Decimal,
    current_open_pairs: int,
    current_drawdown_pct: Decimal,
) -> PreTradeCheckResult:
    """Enforce all pre-trade controls before opening a pair trade.

    Blocks entry if:
    - Either leg is missing, stale, outside point-in-time index, or fails liquidity filters
    - Short leg lacks an available borrow locate, has insufficient locate shares, or exceeds fee cap
    - Portfolio exposure, open-pair count, or drawdown circuit-breaker limits would be breached
    """
    reasons: List[str] = []
    ucfg = config.universe
    bcfg = config.borrow
    rcfg = config.risk

    if current_drawdown_pct >= rcfg.max_drawdown_pct:
        reasons.append(
            f"drawdown_halt:{current_drawdown_pct:.4f}>={rcfg.max_drawdown_pct:.4f}"
        )

    if current_open_pairs >= rcfg.max_open_pairs:
        reasons.append(f"max_open_pairs_reached:{current_open_pairs}>={rcfg.max_open_pairs}")

    bar_a = store.get_bar(trade_date, leg_a)
    bar_b = store.get_bar(trade_date, leg_b)
    if bar_a is None:
        reasons.append(f"{leg_a}:missing_bar")
    if bar_b is None:
        reasons.append(f"{leg_b}:missing_bar")
    if bar_a is None or bar_b is None:
        return PreTradeCheckResult(allowed=False, reasons=tuple(reasons))

    # Point-in-time index, stale-data, and liquidity checks for both legs
    for sym, bar in ((leg_a, bar_a), (leg_b, bar_b)):
        if ucfg.require_index_member and not store.is_index_member(sym, trade_date):
            reasons.append(f"{sym}:not_index_member")
        if bar.is_stale or bar.stale_days > ucfg.max_stale_days:
            reasons.append(f"{sym}:stale_data({bar.stale_days}d)")
        if bar.raw_close_gbp < ucfg.min_price_gbp:
            reasons.append(f"{sym}:below_min_price({bar.raw_close_gbp})")
        if bar.adv_20d_gbp < ucfg.min_adv_gbp:
            reasons.append(f"{sym}:illiquid_adv({bar.adv_20d_gbp}<{ucfg.min_adv_gbp})")
        if bar.bid_ask_spread_bps > ucfg.max_spread_bps:
            reasons.append(
                f"{sym}:wide_spread({bar.bid_ask_spread_bps}>{ucfg.max_spread_bps})"
            )

    # Identify short leg and enforce borrow locate & fee cap
    if direction == PairDirection.LONG_SPREAD:
        short_sym, short_shares = leg_b, target_shares_b
        signed_a = Decimal(target_shares_a) * bar_a.raw_close_gbp
        signed_b = -Decimal(target_shares_b) * bar_b.raw_close_gbp
    else:
        short_sym, short_shares = leg_a, target_shares_a
        signed_a = -Decimal(target_shares_a) * bar_a.raw_close_gbp
        signed_b = Decimal(target_shares_b) * bar_b.raw_close_gbp

    if bcfg.require_locate:
        bq = store.get_borrow(trade_date, short_sym)
        if bq is None:
            reasons.append(f"{short_sym}:missing_borrow_quote")
        else:
            if bq.locate_status == LocateStatus.UNAVAILABLE:
                reasons.append(f"{short_sym}:missing_borrow_locate")
            if bq.available_shares < short_shares:
                reasons.append(
                    f"{short_sym}:insufficient_locate({bq.available_shares}<{short_shares})"
                )
            if bq.borrow_fee_bps > bcfg.max_borrow_fee_bps:
                reasons.append(
                    f"{short_sym}:borrow_fee_too_high({bq.borrow_fee_bps}>{bcfg.max_borrow_fee_bps})"
                )

    # Portfolio & pair exposure caps
    pair_gross = abs(signed_a) + abs(signed_b)
    if pair_gross > rcfg.max_pair_notional_gbp:
        reasons.append(f"pair_notional_cap({pair_gross}>{rcfg.max_pair_notional_gbp})")

    projected_gross = current_gross_exposure_gbp + pair_gross
    if projected_gross > rcfg.max_gross_exposure_gbp:
        reasons.append(
            f"gross_exposure_cap({projected_gross}>{rcfg.max_gross_exposure_gbp})"
        )

    projected_net = abs(current_net_exposure_gbp + signed_a + signed_b)
    if projected_net > rcfg.max_net_exposure_gbp:
        reasons.append(
            f"net_exposure_cap({projected_net}>{rcfg.max_net_exposure_gbp})"
        )

    return PreTradeCheckResult(allowed=(len(reasons) == 0), reasons=tuple(reasons))
