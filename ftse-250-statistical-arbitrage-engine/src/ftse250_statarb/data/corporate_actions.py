"""Corporate action adjustment engine (splits and cash dividends).

Adjustment convention:
- Backwards-adjusted total-return series anchored to the latest trading date.
- For a SPLIT with ratio R (new_shares / old_shares, e.g. 2.0 for 2-for-1) on ex_date:
  all prices strictly prior to ex_date are divided by R; volumes are multiplied by R
  in adjusted-share space (raw volume is preserved on the bar).
- For a CASH_DIVIDEND of D GBP on ex_date with prior close P_{t-1}:
  all prices strictly prior to ex_date are multiplied by (P_{t-1} - D) / P_{t-1}.
- Note: raw prices remain untouched on each MarketBar for exact cash/share fill
  simulation, while adj_close_gbp is used for cointegration and spread research so
  splits and dividends never create artificial spread jumps.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Dict, List, Sequence

from ..models import CorporateAction, CorporateActionType, MarketBar, q_price


def apply_corporate_actions(
    raw_bars: Sequence[MarketBar],
    actions: Sequence[CorporateAction],
) -> List[MarketBar]:
    """Return new MarketBar records with backwards-adjusted adj_open_gbp and adj_close_gbp."""
    bars_by_symbol: Dict[str, List[MarketBar]] = defaultdict(list)
    for bar in raw_bars:
        bars_by_symbol[bar.symbol].append(bar)

    actions_by_symbol: Dict[str, Dict[date, List[CorporateAction]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for act in actions:
        actions_by_symbol[act.symbol][act.ex_date].append(act)

    adjusted_all: List[MarketBar] = []
    for symbol, sym_bars in sorted(bars_by_symbol.items()):
        sym_bars.sort(key=lambda b: b.trade_date)
        sym_actions = actions_by_symbol.get(symbol, {})

        # Compute cumulative backwards adjustment factor for each index i.
        # Factor at latest bar is 1.0; walking backwards across ex_dates multiplies factor.
        n = len(sym_bars)
        factors: List[Decimal] = [Decimal("1")] * n
        running_factor = Decimal("1")

        for i in range(n - 1, -1, -1):
            factors[i] = running_factor
            bar = sym_bars[i]
            day_actions = sym_actions.get(bar.trade_date, [])
            if day_actions and i > 0:
                prev_raw_close = sym_bars[i - 1].raw_close_gbp
                for act in day_actions:
                    if act.action_type == CorporateActionType.SPLIT:
                        if act.ratio <= Decimal("0"):
                            raise ValueError(f"Invalid split ratio {act.ratio} for {symbol}")
                        running_factor = running_factor / act.ratio
                    elif act.action_type == CorporateActionType.CASH_DIVIDEND:
                        if prev_raw_close <= act.cash_dividend_gbp:
                            raise ValueError(
                                f"Dividend {act.cash_dividend_gbp} >= prior close {prev_raw_close} for {symbol}"
                            )
                        div_factor = (prev_raw_close - act.cash_dividend_gbp) / prev_raw_close
                        running_factor = running_factor * div_factor

        for bar, factor in zip(sym_bars, factors):
            adjusted_all.append(
                MarketBar(
                    trade_date=bar.trade_date,
                    as_of_ts=bar.as_of_ts,
                    symbol=bar.symbol,
                    raw_open_gbp=bar.raw_open_gbp,
                    raw_close_gbp=bar.raw_close_gbp,
                    adj_open_gbp=q_price(bar.raw_open_gbp * factor),
                    adj_close_gbp=q_price(bar.raw_close_gbp * factor),
                    volume_shares=bar.volume_shares,
                    adv_20d_gbp=bar.adv_20d_gbp,
                    bid_ask_spread_bps=bar.bid_ask_spread_bps,
                    is_stale=bar.is_stale,
                    stale_days=bar.stale_days,
                )
            )

    adjusted_all.sort(key=lambda b: (b.trade_date, b.symbol))
    return adjusted_all
