from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Dict, Mapping, Optional

from gbp_fx.calendar import count_rollover_days
from gbp_fx.config import CostAssumptions
from gbp_fx.models import FXQuote, RolloverEvent, get_pair_spec, quantize_money
from gbp_fx.rates import position_notional_gbp


@dataclass(frozen=True)
class RolloverQuote:
    annual_rate_diff: Decimal
    effective_annual_rate: Decimal
    swap_days: int
    rollover_pnl_gbp: Decimal


class RolloverModel:
    """Configurable FX tom-next financing / rollover calculator.

    Applies annualized policy interest-rate differentials (`base_rate - quote_rate`)
    less broker financing markup (`broker_financing_markup_bps`) across each
    17:00 America/New_York rollover cutoff crossed, including Wednesday 3x
    weekend T+2 settlement rollover when configured.
    """

    def __init__(self, costs: CostAssumptions) -> None:
        self._costs = costs

    def estimate_rollover(
        self,
        pair: str,
        signed_units: Decimal,
        swap_days: int,
        quotes: Mapping[str, FXQuote],
    ) -> RolloverQuote:
        if not self._costs.enable_rollover or signed_units == Decimal("0") or swap_days <= 0:
            return RolloverQuote(
                annual_rate_diff=Decimal("0"),
                effective_annual_rate=Decimal("0"),
                swap_days=swap_days,
                rollover_pnl_gbp=Decimal("0.00"),
            )

        spec = get_pair_spec(pair)
        base_rate = self._costs.annual_policy_rates.get(spec.base, Decimal("0"))
        quote_rate = self._costs.annual_policy_rates.get(spec.quote, Decimal("0"))
        rate_diff = base_rate - quote_rate
        markup_dec = self._costs.broker_financing_markup_bps / Decimal("10000")

        # Long base earns (base - quote) - markup; short base earns (quote - base) - markup
        if signed_units > Decimal("0"):
            effective_rate = rate_diff - markup_dec
        else:
            effective_rate = -rate_diff - markup_dec

        notional_gbp = position_notional_gbp(pair, signed_units, quotes)
        day_fraction = Decimal(swap_days) / Decimal("365")
        pnl_gbp = quantize_money(notional_gbp * effective_rate * day_fraction)

        return RolloverQuote(
            annual_rate_diff=rate_diff,
            effective_annual_rate=effective_rate,
            swap_days=swap_days,
            rollover_pnl_gbp=pnl_gbp,
        )

    def accrue_between(
        self,
        pair: str,
        signed_units: Decimal,
        prev_utc: datetime,
        curr_utc: datetime,
        quotes: Mapping[str, FXQuote],
        correlation_id: str,
    ) -> Optional[RolloverEvent]:
        """Accrue rollover if one or more NY 17:00 cutoffs occurred in (prev_utc, curr_utc]."""
        if not self._costs.enable_rollover or signed_units == Decimal("0"):
            return None
        swap_days, events_crossed = count_rollover_days(
            prev_utc,
            curr_utc,
            wednesday_triple=self._costs.wednesday_triple_rollover,
        )
        if events_crossed == 0 or swap_days == 0:
            return None

        est = self.estimate_rollover(pair, signed_units, swap_days, quotes)
        return RolloverEvent(
            timestamp_utc=curr_utc,
            pair=pair,
            units=signed_units,
            multiplier=swap_days,
            annual_rate_diff=est.annual_rate_diff,
            broker_markup_bps=self._costs.broker_financing_markup_bps,
            rollover_pnl_gbp=est.rollover_pnl_gbp,
            correlation_id=correlation_id,
        )
