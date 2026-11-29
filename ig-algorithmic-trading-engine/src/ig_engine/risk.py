"""Pre-trade dealing rules validation and portfolio risk guard."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Iterable, List, Optional, Tuple

from .catalogue import InstrumentCatalogue
from .config import RiskConfig
from .errors import InstrumentNotFoundError
from .exposure import ExposureCalculator
from .streaming import MockLightstreamerClient
from .types import (
    AccountState,
    Direction,
    Instrument,
    OrderAction,
    OrderIntent,
    Position,
    PositionStatus,
    RiskDecision,
    quantize_money,
    quantize_price,
)


def _is_valid_increment(size: Decimal, min_size: Decimal, increment: Decimal) -> bool:
    if increment <= Decimal("0"):
        return True
    diff = size - min_size
    if diff < Decimal("0"):
        return False
    return (diff % increment) == Decimal("0")


class RiskGuard:
    """Enforces IG dealing rules, quote/stream health, stop/limit distances, and exposure caps."""

    def __init__(
        self,
        risk_config: RiskConfig,
        catalogue: InstrumentCatalogue,
        stream_client: MockLightstreamerClient,
        exposure_calc: ExposureCalculator,
    ) -> None:
        self.config = risk_config
        self.catalogue = catalogue
        self.stream_client = stream_client
        self.exposure_calc = exposure_calc

    def evaluate(
        self,
        intent: OrderIntent,
        account: AccountState,
        open_positions: Iterable[Position],
        now: datetime,
    ) -> RiskDecision:
        if intent.action is OrderAction.OPEN:
            return self._evaluate_open(intent, account, list(open_positions), now)
        return self._evaluate_close(intent, list(open_positions), now)

    def _resolve_attached_levels(
        self,
        intent: OrderIntent,
        entry_price: Decimal,
    ) -> Tuple[Optional[Decimal], Optional[Decimal], List[str]]:
        errors: List[str] = []
        stop_level = intent.stop_level
        limit_level = intent.limit_level

        if intent.stop_level is not None and intent.stop_distance is not None:
            errors.append("AMBIGUOUS_STOP_SPECIFICATION:provide_level_or_distance_not_both")
        elif intent.stop_distance is not None:
            if intent.stop_distance <= Decimal("0"):
                errors.append("NON_POSITIVE_STOP_DISTANCE")
            elif intent.direction is Direction.BUY:
                stop_level = quantize_price(entry_price - intent.stop_distance)
            else:
                stop_level = quantize_price(entry_price + intent.stop_distance)

        if intent.limit_level is not None and intent.limit_distance is not None:
            errors.append("AMBIGUOUS_LIMIT_SPECIFICATION:provide_level_or_distance_not_both")
        elif intent.limit_distance is not None:
            if intent.limit_distance <= Decimal("0"):
                errors.append("NON_POSITIVE_LIMIT_DISTANCE")
            elif intent.direction is Direction.BUY:
                limit_level = quantize_price(entry_price + intent.limit_distance)
            else:
                limit_level = quantize_price(entry_price - intent.limit_distance)

        return stop_level, limit_level, errors

    def _validate_size(self, instrument: Instrument, size: Decimal) -> List[str]:
        reasons: List[str] = []
        rules = instrument.dealing_rules
        if size <= Decimal("0"):
            reasons.append("SIZE_MUST_BE_POSITIVE")
            return reasons
        if size < rules.min_deal_size:
            reasons.append(f"SIZE_BELOW_MINIMUM:{size}<{rules.min_deal_size}")
        if size > rules.max_deal_size:
            reasons.append(f"SIZE_ABOVE_MAXIMUM:{size}>{rules.max_deal_size}")
        if size >= rules.min_deal_size and not _is_valid_increment(
            size, rules.min_deal_size, rules.size_increment
        ):
            reasons.append(
                f"INVALID_SIZE_INCREMENT:size={size},min={rules.min_deal_size},step={rules.size_increment}"
            )
        return reasons

    def _evaluate_open(
        self,
        intent: OrderIntent,
        account: AccountState,
        open_positions: List[Position],
        now: datetime,
    ) -> RiskDecision:
        reasons: List[str] = []
        try:
            instrument = self.catalogue.get(intent.epic)
        except InstrumentNotFoundError:
            return RiskDecision(approved=False, reasons=[f"UNKNOWN_EPIC:{intent.epic}"])

        # 1. Stream health, subscription, quote freshness, and market status
        reasons.extend(
            self.stream_client.check_market_health(
                epic=intent.epic,
                catalogue=self.catalogue,
                now=now,
                allow_edits_only=False,
            )
        )

        # 2. Quote sanity
        latest_tick = self.stream_client.latest_tick(intent.epic)
        quote = latest_tick.to_snapshot() if latest_tick is not None else instrument.snapshot
        if quote.bid <= Decimal("0") or quote.offer <= Decimal("0") or quote.offer < quote.bid:
            reasons.append(f"INVALID_QUOTE:bid={quote.bid},offer={quote.offer}")

        entry_price = instrument.entry_price(intent.direction, quote=quote)

        # 3. Size rules
        reasons.extend(self._validate_size(instrument, intent.size))

        # 4. Stop and limit validation
        stop_level, limit_level, spec_errors = self._resolve_attached_levels(intent, entry_price)
        reasons.extend(spec_errors)

        rules = instrument.dealing_rules
        min_stop_dist = rules.min_stop_distance_in_points(
            entry_price, guaranteed_stop=intent.guaranteed_stop
        )
        max_stop_dist = rules.max_stop_distance_in_points(entry_price)

        if stop_level is None:
            if self.config.require_stop_loss:
                reasons.append("STOP_LOSS_REQUIRED")
        else:
            if intent.direction is Direction.BUY and stop_level >= entry_price:
                reasons.append(f"INVALID_STOP_DIRECTION:buy_stop={stop_level}>=entry={entry_price}")
            elif intent.direction is Direction.SELL and stop_level <= entry_price:
                reasons.append(f"INVALID_STOP_DIRECTION:sell_stop={stop_level}<=entry={entry_price}")
            else:
                stop_dist = abs(entry_price - stop_level)
                if stop_dist < min_stop_dist:
                    reasons.append(
                        f"STOP_DISTANCE_BELOW_MINIMUM:{stop_dist}<{min_stop_dist}"
                    )
                if stop_dist > max_stop_dist:
                    reasons.append(
                        f"STOP_DISTANCE_ABOVE_MAXIMUM:{stop_dist}>{max_stop_dist}"
                    )

        if limit_level is not None:
            min_limit_dist = rules.min_stop_distance_in_points(entry_price, guaranteed_stop=False)
            if intent.direction is Direction.BUY and limit_level <= entry_price:
                reasons.append(
                    f"INVALID_LIMIT_DIRECTION:buy_limit={limit_level}<=entry={entry_price}"
                )
            elif intent.direction is Direction.SELL and limit_level >= entry_price:
                reasons.append(
                    f"INVALID_LIMIT_DIRECTION:sell_limit={limit_level}>=entry={entry_price}"
                )
            else:
                limit_dist = abs(limit_level - entry_price)
                if limit_dist < min_limit_dist:
                    reasons.append(
                        f"LIMIT_DISTANCE_BELOW_MINIMUM:{limit_dist}<{min_limit_dist}"
                    )
                if limit_dist > max_stop_dist:
                    reasons.append(
                        f"LIMIT_DISTANCE_ABOVE_MAXIMUM:{limit_dist}>{max_stop_dist}"
                    )

        # 5. Exposure, stop-risk, and margin checks (only when size > 0 and entry > 0)
        exposure = None
        if intent.size > Decimal("0") and entry_price > Decimal("0"):
            exposure = self.exposure_calc.calculate_exposure(
                instrument=instrument,
                direction=intent.direction,
                size=intent.size,
                reference_price=entry_price,
                stop_level=stop_level,
            )
            summary = self.exposure_calc.summarize_portfolio(open_positions)

            if summary.open_position_count >= self.config.max_open_positions:
                reasons.append(
                    f"MAX_OPEN_POSITIONS_EXCEEDED:{summary.open_position_count}>={self.config.max_open_positions}"
                )

            if exposure.notional_account_ccy > self.config.max_single_order_notional_gbp:
                reasons.append(
                    f"SINGLE_ORDER_NOTIONAL_EXCEEDED:{exposure.notional_account_ccy}>{self.config.max_single_order_notional_gbp}"
                )

            projected_epic_exposure = quantize_money(
                summary.by_epic_notional_gbp.get(intent.epic, Decimal("0.00"))
                + exposure.notional_account_ccy
            )
            if projected_epic_exposure > self.config.max_instrument_exposure_gbp:
                reasons.append(
                    f"INSTRUMENT_EXPOSURE_EXCEEDED:{projected_epic_exposure}>{self.config.max_instrument_exposure_gbp}"
                )

            projected_total = quantize_money(
                summary.total_gross_notional_gbp + exposure.notional_account_ccy
            )
            if projected_total > self.config.max_total_gross_exposure_gbp:
                reasons.append(
                    f"TOTAL_EXPOSURE_EXCEEDED:{projected_total}>{self.config.max_total_gross_exposure_gbp}"
                )

            if exposure.stop_risk_account_ccy is not None:
                if exposure.stop_risk_account_ccy > self.config.max_risk_per_trade_gbp:
                    reasons.append(
                        f"STOP_RISK_GBP_EXCEEDED:{exposure.stop_risk_account_ccy}>{self.config.max_risk_per_trade_gbp}"
                    )
                max_pct_risk = quantize_money(
                    account.equity * self.config.max_risk_per_trade_pct_equity / Decimal("100")
                )
                if exposure.stop_risk_account_ccy > max_pct_risk:
                    reasons.append(
                        f"STOP_RISK_PCT_EQUITY_EXCEEDED:{exposure.stop_risk_account_ccy}>{max_pct_risk}"
                    )

            projected_margin = quantize_money(
                summary.total_margin_gbp + exposure.required_margin_account_ccy
            )
            max_margin = quantize_money(
                account.equity * self.config.max_margin_utilization_pct / Decimal("100")
            )
            if projected_margin > max_margin:
                reasons.append(
                    f"MARGIN_UTILIZATION_EXCEEDED:{projected_margin}>{max_margin}"
                )

            if exposure.required_margin_account_ccy > account.available:
                reasons.append(
                    f"INSUFFICIENT_AVAILABLE_MARGIN:{exposure.required_margin_account_ccy}>{account.available}"
                )

        return RiskDecision(
            approved=len(reasons) == 0,
            reasons=reasons,
            exposure=exposure,
            resolved_stop_level=stop_level,
            resolved_limit_level=limit_level,
        )

    def _evaluate_close(
        self,
        intent: OrderIntent,
        open_positions: List[Position],
        now: datetime,
    ) -> RiskDecision:
        reasons: List[str] = []
        try:
            instrument = self.catalogue.get(intent.epic)
        except InstrumentNotFoundError:
            return RiskDecision(approved=False, reasons=[f"UNKNOWN_EPIC:{intent.epic}"])

        reasons.extend(
            self.stream_client.check_market_health(
                epic=intent.epic,
                catalogue=self.catalogue,
                now=now,
                allow_edits_only=self.config.allow_close_on_edits_only,
            )
        )

        target = next(
            (
                p
                for p in open_positions
                if p.status is PositionStatus.OPEN
                and (
                    (intent.target_deal_id and p.deal_id == intent.target_deal_id)
                    or (not intent.target_deal_id and p.epic == intent.epic)
                )
            ),
            None,
        )
        if target is None:
            reasons.append(f"OPEN_POSITION_NOT_FOUND:{intent.target_deal_id or intent.epic}")
            return RiskDecision(approved=False, reasons=reasons)

        if intent.direction is not target.direction.opposite():
            reasons.append(
                f"INVALID_CLOSE_DIRECTION:expected={target.direction.opposite().value},got={intent.direction.value}"
            )

        if intent.size <= Decimal("0"):
            reasons.append("SIZE_MUST_BE_POSITIVE")
        elif intent.size > target.size:
            reasons.append(f"CLOSE_SIZE_EXCEEDS_POSITION:{intent.size}>{target.size}")
        elif intent.size < target.size:
            # Partial close must satisfy minimum size and leave either 0 or >= min_deal_size
            remaining = target.size - intent.size
            if intent.size < instrument.dealing_rules.min_deal_size:
                reasons.append(
                    f"PARTIAL_CLOSE_BELOW_MIN_SIZE:{intent.size}<{instrument.dealing_rules.min_deal_size}"
                )
            if remaining < instrument.dealing_rules.min_deal_size:
                reasons.append(
                    f"REMAINING_SIZE_BELOW_MIN_SIZE:{remaining}<{instrument.dealing_rules.min_deal_size}"
                )

        return RiskDecision(approved=len(reasons) == 0, reasons=reasons)
