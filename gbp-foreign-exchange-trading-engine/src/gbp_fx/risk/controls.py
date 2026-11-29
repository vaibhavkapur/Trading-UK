from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Dict, List, Mapping, Optional

from gbp_fx.calendar import classify_session, is_fx_weekend_closed, is_rollover_blackout
from gbp_fx.config import RiskLimits
from gbp_fx.models import (
    FXQuote,
    OrderIntent,
    OrderSide,
    Position,
    QuoteType,
    RiskDecision,
    SessionName,
    ensure_utc,
    get_pair_spec,
    quantize_units,
)
from gbp_fx.rates import compute_currency_exposures, position_notional_gbp, rate_to_gbp


class FXRiskControlEngine:
    """Pre-trade and portfolio risk gate enforcing FX domain controls.

    Controls enforced:
      1. Explicit rejection of QuoteType.REFERENCE (non-executable) quotes
      2. Missing-price and positive bid <= ask validation
      3. Stale-quote guard (seconds elapsed since quote timestamp)
      4. Weekend closure & NY 17:00 rollover blackout session guard (DST-aware)
      5. Drawdown circuit breaker (halts risk-increasing orders when DD >= limit)
      6. Single-pair GBP notional cap, gross GBP exposure cap, net currency exposure cap
      7. Minimum free margin & pair margin sufficiency check
    """

    def __init__(self, limits: RiskLimits) -> None:
        self._limits = limits
        self._peak_equity_gbp: Optional[Decimal] = None
        self._circuit_breaker_active: bool = False
        self._circuit_breaker_triggered_at: Optional[datetime] = None
        self._decisions: List[RiskDecision] = []

    @property
    def circuit_breaker_active(self) -> bool:
        return self._circuit_breaker_active

    @property
    def decisions(self) -> List[RiskDecision]:
        return list(self._decisions)

    def update_drawdown(self, equity_gbp: Decimal, now_utc: datetime) -> Decimal:
        """Update peak equity and trip the drawdown circuit breaker if breached."""
        if self._peak_equity_gbp is None or equity_gbp > self._peak_equity_gbp:
            self._peak_equity_gbp = equity_gbp
        if self._peak_equity_gbp <= Decimal("0"):
            return Decimal("0")
        drawdown = (self._peak_equity_gbp - equity_gbp) / self._peak_equity_gbp
        if drawdown >= self._limits.drawdown_circuit_breaker_pct and not self._circuit_breaker_active:
            self._circuit_breaker_active = True
            self._circuit_breaker_triggered_at = ensure_utc(now_utc)
            self._decisions.append(
                RiskDecision(
                    allowed=False,
                    code="DRAWDOWN_CIRCUIT_BREAKER_TRIPPED",
                    message=(
                        f"Peak-to-trough drawdown {drawdown:.2%} reached limit "
                        f"{self._limits.drawdown_circuit_breaker_pct:.2%}; "
                        f"new risk-increasing entries halted."
                    ),
                    correlation_id=f"cb-{int(ensure_utc(now_utc).timestamp())}",
                    timestamp_utc=ensure_utc(now_utc),
                )
            )
        return drawdown

    def reset_circuit_breaker(self, operator_note: str, now_utc: datetime, current_equity_gbp: Decimal) -> None:
        """Explicit operator reset of the drawdown circuit breaker with audit record."""
        self._circuit_breaker_active = False
        self._peak_equity_gbp = current_equity_gbp
        self._decisions.append(
            RiskDecision(
                allowed=True,
                code="DRAWDOWN_CIRCUIT_BREAKER_RESET",
                message=f"Circuit breaker manually reset: {operator_note}",
                correlation_id=f"cb-reset-{int(ensure_utc(now_utc).timestamp())}",
                timestamp_utc=ensure_utc(now_utc),
            )
        )

    def _record(self, decision: RiskDecision) -> RiskDecision:
        self._decisions.append(decision)
        return decision

    def evaluate_order(
        self,
        intent: OrderIntent,
        quote: Optional[FXQuote],
        all_quotes: Mapping[str, FXQuote],
        positions: Mapping[str, Position],
        equity_gbp: Decimal,
        used_margin_gbp: Decimal,
        now_utc: datetime,
    ) -> RiskDecision:
        """Run all pre-trade checks and return an auditable RiskDecision."""
        now = ensure_utc(now_utc)

        if intent.units <= Decimal("0"):
            return self._record(
                RiskDecision(
                    allowed=False,
                    code="INVALID_ORDER_UNITS",
                    message=f"Order units must be positive; got {intent.units}",
                    correlation_id=intent.correlation_id,
                    timestamp_utc=now,
                )
            )

        # 1. Missing quote check
        if quote is None:
            return self._record(
                RiskDecision(
                    allowed=False,
                    code="MISSING_QUOTE",
                    message=f"No executable quote available for {intent.pair}; fill prevented.",
                    correlation_id=intent.correlation_id,
                    timestamp_utc=now,
                )
            )

        # 2. Explicit reference-rate rejection
        if self._limits.reject_reference_rates and quote.quote_type != QuoteType.EXECUTABLE:
            return self._record(
                RiskDecision(
                    allowed=False,
                    code="REFERENCE_RATE_NON_EXECUTABLE",
                    message=(
                        f"Quote for {intent.pair} from {quote.source} is tagged {quote.quote_type.value}; "
                        f"fills against indicative/reference rates are forbidden."
                    ),
                    correlation_id=intent.correlation_id,
                    timestamp_utc=now,
                )
            )

        # 3. Price sanity
        if quote.bid <= Decimal("0") or quote.ask <= Decimal("0") or quote.bid > quote.ask:
            return self._record(
                RiskDecision(
                    allowed=False,
                    code="INVALID_QUOTE_PRICES",
                    message=f"Invalid bid/ask ({quote.bid}/{quote.ask}) for {intent.pair}",
                    correlation_id=intent.correlation_id,
                    timestamp_utc=now,
                )
            )

        # 4. Stale quote check
        age_seconds = (now - ensure_utc(quote.timestamp_utc)).total_seconds()
        if age_seconds > self._limits.max_quote_staleness_seconds:
            return self._record(
                RiskDecision(
                    allowed=False,
                    code="STALE_QUOTE_GUARD",
                    message=(
                        f"Quote for {intent.pair} is stale by {int(age_seconds)}s "
                        f"(limit: {self._limits.max_quote_staleness_seconds}s)."
                    ),
                    correlation_id=intent.correlation_id,
                    timestamp_utc=now,
                )
            )

        # 5. Session & DST boundary checks (weekend closure and NY 17:00 rollover blackout)
        if self._limits.block_weekend_and_rollover_fills:
            if is_fx_weekend_closed(now):
                return self._record(
                    RiskDecision(
                        allowed=False,
                        code="WEEKEND_MARKET_CLOSED",
                        message=f"FX market closed for weekend at {now.isoformat()} (America/New_York DST-aware).",
                        correlation_id=intent.correlation_id,
                        timestamp_utc=now,
                    )
                )
            if is_rollover_blackout(now):
                return self._record(
                    RiskDecision(
                        allowed=False,
                        code="ROLLOVER_BLACKOUT_WINDOW",
                        message=f"Execution blocked during NY 17:00 rollover window at {now.isoformat()}.",
                        correlation_id=intent.correlation_id,
                        timestamp_utc=now,
                    )
                )

        # Determine whether this order reduces existing exposure
        curr_units = positions[intent.pair].units if intent.pair in positions else Decimal("0")
        signed_delta = intent.units if intent.side == OrderSide.BUY else -intent.units
        new_units = curr_units + signed_delta
        is_risk_reducing = abs(new_units) < abs(curr_units) and (
            curr_units == Decimal("0") or (new_units * curr_units >= Decimal("0"))
        )

        # 6. Drawdown circuit breaker check (risk-reducing exits are still allowed!)
        if self._circuit_breaker_active and not is_risk_reducing and not intent.reduce_only:
            return self._record(
                RiskDecision(
                    allowed=False,
                    code="CIRCUIT_BREAKER_ACTIVE",
                    message=(
                        f"Drawdown circuit breaker active; risk-increasing order "
                        f"{intent.side.value} {intent.units} {intent.pair} rejected."
                    ),
                    correlation_id=intent.correlation_id,
                    timestamp_utc=now,
                )
            )

        if is_risk_reducing:
            return self._record(
                RiskDecision(
                    allowed=True,
                    code="APPROVED_RISK_REDUCING",
                    message=f"Risk-reducing order approved for {intent.pair}.",
                    correlation_id=intent.correlation_id,
                    timestamp_utc=now,
                    adjusted_units=intent.units,
                )
            )

        # 7. Exposure & Margin checks for risk-increasing orders
        spec = get_pair_spec(intent.pair)
        quotes_map = dict(all_quotes)
        quotes_map[intent.pair] = quote

        prospective_positions: Dict[str, Decimal] = {
            p: pos.units for p, pos in positions.items() if pos.units != Decimal("0")
        }
        prospective_positions[intent.pair] = new_units

        # Single-pair notional GBP limit
        pair_notional = position_notional_gbp(intent.pair, new_units, quotes_map)
        if pair_notional > self._limits.max_single_pair_notional_gbp:
            # Cap units down to single-pair limit if still leaving room above curr_units
            base_to_gbp = rate_to_gbp(spec.base, quotes_map, use_side="mid")
            max_abs_units = quantize_units(
                ((self._limits.max_single_pair_notional_gbp / base_to_gbp) // spec.min_order_units)
                * spec.min_order_units
            )
            capped_new = max_abs_units if new_units > Decimal("0") else -max_abs_units
            capped_delta = abs(capped_new - curr_units)
            if capped_delta < spec.min_order_units or abs(capped_new) <= abs(curr_units):
                return self._record(
                    RiskDecision(
                        allowed=False,
                        code="MAX_PAIR_NOTIONAL_EXCEEDED",
                        message=(
                            f"Prospective {intent.pair} notional £{pair_notional} exceeds "
                            f"limit £{self._limits.max_single_pair_notional_gbp}."
                        ),
                        correlation_id=intent.correlation_id,
                        timestamp_utc=now,
                    )
                )
            new_units = capped_new
            prospective_positions[intent.pair] = new_units
            adjusted_units = capped_delta
        else:
            adjusted_units = intent.units

        # Gross exposure GBP limit
        gross_gbp = Decimal("0.00")
        prospective_margin = Decimal("0.00")
        for p, u in prospective_positions.items():
            if u == Decimal("0"):
                continue
            notional = position_notional_gbp(p, u, quotes_map)
            gross_gbp += notional
            prospective_margin += notional * get_pair_spec(p).margin_rate

        if gross_gbp > self._limits.max_gross_exposure_gbp:
            return self._record(
                RiskDecision(
                    allowed=False,
                    code="MAX_GROSS_EXPOSURE_EXCEEDED",
                    message=(
                        f"Prospective gross FX exposure £{gross_gbp} exceeds "
                        f"limit £{self._limits.max_gross_exposure_gbp}."
                    ),
                    correlation_id=intent.correlation_id,
                    timestamp_utc=now,
                )
            )

        # Net currency exposure limit (including GBP!)
        ccy_exposures = compute_currency_exposures(prospective_positions, quotes_map)
        for ccy, (_, gbp_eq) in ccy_exposures.items():
            if abs(gbp_eq) > self._limits.max_net_currency_exposure_gbp:
                return self._record(
                    RiskDecision(
                        allowed=False,
                        code="MAX_CURRENCY_EXPOSURE_EXCEEDED",
                        message=(
                            f"Prospective net {ccy} exposure £{abs(gbp_eq)} exceeds "
                            f"limit £{self._limits.max_net_currency_exposure_gbp}."
                        ),
                        correlation_id=intent.correlation_id,
                        timestamp_utc=now,
                    )
                )

        # Margin buffer check
        prospective_free_margin = equity_gbp - prospective_margin
        if prospective_free_margin < self._limits.min_free_margin_gbp:
            return self._record(
                RiskDecision(
                    allowed=False,
                    code="INSUFFICIENT_FREE_MARGIN",
                    message=(
                        f"Prospective free margin £{prospective_free_margin:.2f} below "
                        f"buffer £{self._limits.min_free_margin_gbp:.2f}."
                    ),
                    correlation_id=intent.correlation_id,
                    timestamp_utc=now,
                )
            )

        return self._record(
            RiskDecision(
                allowed=True,
                code="APPROVED" if adjusted_units == intent.units else "APPROVED_CAPPED",
                message=(
                    f"Order approved ({adjusted_units} {intent.pair} @ {classify_session(now).value})."
                ),
                correlation_id=intent.correlation_id,
                timestamp_utc=now,
                adjusted_units=adjusted_units,
            )
        )
