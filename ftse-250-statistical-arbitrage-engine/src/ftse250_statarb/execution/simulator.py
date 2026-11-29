"""Two-leg LSE fill simulator with partial fills, exact Decimal costs, and deterministic leg-risk recovery."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import List, Optional, Tuple

from ..audit import AuditLogger
from ..config import EngineConfig
from ..data.store import MarketDataStore
from ..models import (
    BPS_DIVISOR,
    LegFill,
    LegOrder,
    LocateStatus,
    PairDirection,
    Side,
    q_cash,
    q_price,
)


@dataclass(frozen=True)
class PairExecutionOutcome:
    """Reconciled outcome of executing a two-leg pair entry or exit."""

    correlation_id: str
    exec_date: date
    leg_a: str
    leg_b: str
    net_shares_a: int  # Signed position delta for Leg A
    net_shares_b: int  # Signed position delta for Leg B
    avg_price_a_gbp: Decimal
    avg_price_b_gbp: Decimal
    total_commission_gbp: Decimal
    total_stamp_duty_gbp: Decimal
    total_slippage_gbp: Decimal
    recovery_realized_pnl_gbp: Decimal
    fills: Tuple[LegFill, ...]
    leg_risk_alerted: bool
    leg_risk_recovered: bool
    recovery_action: str
    aborted: bool


class TwoLegFillSimulator:
    """Simulates realistic two-leg fills with partial-fill reconciliation and leg-risk recovery."""

    def __init__(
        self,
        store: MarketDataStore,
        config: EngineConfig,
        audit: AuditLogger,
    ) -> None:
        self._store = store
        self._config = config
        self._audit = audit
        self._order_seq = 0

    def _next_order_id(self, correlation_id: str, suffix: str) -> str:
        self._order_seq += 1
        return f"{correlation_id}-{suffix}-{self._order_seq:04d}"

    def simulate_single_leg(
        self,
        order: LegOrder,
        exec_date: date,
        capacity_scale: Decimal = Decimal("1.0"),
        enforce_participation: bool = True,
    ) -> LegFill:
        """Simulate execution of a single equity leg on `exec_date`."""
        ecfg = self._config.execution
        bcfg = self._config.borrow
        bar = self._store.get_bar(exec_date, order.symbol)
        inst = self._store.get_instrument(order.symbol)

        if bar is None or bar.is_stale or order.target_shares <= 0:
            return LegFill(
                order_id=order.order_id,
                correlation_id=order.correlation_id,
                symbol=order.symbol,
                side=order.side,
                exec_date=exec_date,
                requested_shares=order.target_shares,
                filled_shares=0,
                unfilled_shares=order.target_shares,
                fill_price_gbp=Decimal("0.0000"),
                gross_notional_gbp=Decimal("0.00"),
                commission_gbp=Decimal("0.00"),
                stamp_duty_gbp=Decimal("0.00"),
                slippage_cost_gbp=Decimal("0.00"),
                status="REJECTED",
                reason="missing_or_stale_exec_bar",
            )

        max_shares = order.target_shares
        reason_parts: List[str] = []

        if enforce_participation:
            cap_shares = int(
                Decimal(bar.volume_shares) * ecfg.max_adv_participation * capacity_scale
            )
            if cap_shares < max_shares:
                max_shares = max(0, cap_shares)
                reason_parts.append(f"adv_participation_cap({cap_shares})")

        if order.is_short_open and bcfg.require_locate:
            bq = self._store.get_borrow(exec_date, order.symbol)
            if bq is None or bq.locate_status == LocateStatus.UNAVAILABLE:
                max_shares = 0
                reason_parts.append("locate_unavailable_at_exec")
            elif bq.available_shares < max_shares:
                max_shares = max(0, bq.available_shares)
                reason_parts.append(f"locate_cap({bq.available_shares})")

        filled = min(order.target_shares, max_shares)
        unfilled = order.target_shares - filled

        if filled == 0:
            return LegFill(
                order_id=order.order_id,
                correlation_id=order.correlation_id,
                symbol=order.symbol,
                side=order.side,
                exec_date=exec_date,
                requested_shares=order.target_shares,
                filled_shares=0,
                unfilled_shares=unfilled,
                fill_price_gbp=Decimal("0.0000"),
                gross_notional_gbp=Decimal("0.00"),
                commission_gbp=Decimal("0.00"),
                stamp_duty_gbp=Decimal("0.00"),
                slippage_cost_gbp=Decimal("0.00"),
                status="REJECTED",
                reason=";".join(reason_parts) or "zero_fill",
            )

        ref_price = bar.raw_open_gbp
        half_spread_bps = bar.bid_ask_spread_bps / Decimal("2")
        participation_pct = (
            (Decimal(filled) / Decimal(max(1, bar.volume_shares))) * Decimal("100")
        )
        impact_bps = ecfg.impact_bps_per_pct_adv * participation_pct
        total_slip_bps = half_spread_bps + impact_bps

        if order.side == Side.BUY:
            fill_price = q_price(ref_price * (Decimal("1") + total_slip_bps / BPS_DIVISOR))
        else:
            fill_price = q_price(ref_price * (Decimal("1") - total_slip_bps / BPS_DIVISOR))

        gross_notional = q_cash(Decimal(filled) * fill_price)
        commission = q_cash(gross_notional * (ecfg.commission_bps / BPS_DIVISOR))

        # UK Stamp Duty Reserve Tax (0.50%) on equity purchases where applicable
        stamp_duty = Decimal("0.00")
        if (
            order.side == Side.BUY
            and ecfg.apply_stamp_duty_on_long_buys
            and not inst.stamp_duty_exempt
        ):
            stamp_duty = q_cash(gross_notional * (ecfg.stamp_duty_bps / BPS_DIVISOR))

        slippage_cost = q_cash(Decimal(filled) * abs(fill_price - ref_price))
        status = "FILLED" if unfilled == 0 else "PARTIAL"

        return LegFill(
            order_id=order.order_id,
            correlation_id=order.correlation_id,
            symbol=order.symbol,
            side=order.side,
            exec_date=exec_date,
            requested_shares=order.target_shares,
            filled_shares=filled,
            unfilled_shares=unfilled,
            fill_price_gbp=fill_price,
            gross_notional_gbp=gross_notional,
            commission_gbp=commission,
            stamp_duty_gbp=stamp_duty,
            slippage_cost_gbp=slippage_cost,
            status=status,
            reason=";".join(reason_parts),
        )

    def execute_pair_open(
        self,
        correlation_id: str,
        pair_id: str,
        leg_a: str,
        leg_b: str,
        direction: PairDirection,
        target_shares_a: int,
        target_shares_b: int,
        signal_date: date,
        exec_date: date,
        enforce_leg_risk_recovery: bool = True,
    ) -> PairExecutionOutcome:
        """Execute both opening legs, reconcile fills, and run deterministic leg-risk recovery."""
        bar_a = self._store.get_bar(exec_date, leg_a)
        bar_b = self._store.get_bar(exec_date, leg_b)
        ref_a = bar_a.raw_open_gbp if bar_a else Decimal("0.0000")
        ref_b = bar_b.raw_open_gbp if bar_b else Decimal("0.0000")

        side_a = Side.BUY if direction == PairDirection.LONG_SPREAD else Side.SELL
        side_b = Side.SELL if direction == PairDirection.LONG_SPREAD else Side.BUY

        ord_a = LegOrder(
            order_id=self._next_order_id(correlation_id, "A"),
            correlation_id=correlation_id,
            pair_id=pair_id,
            symbol=leg_a,
            side=side_a,
            target_shares=target_shares_a,
            reference_price_gbp=ref_a,
            signal_date=signal_date,
            scheduled_exec_date=exec_date,
            is_short_open=(side_a == Side.SELL),
        )
        ord_b = LegOrder(
            order_id=self._next_order_id(correlation_id, "B"),
            correlation_id=correlation_id,
            pair_id=pair_id,
            symbol=leg_b,
            side=side_b,
            target_shares=target_shares_b,
            reference_price_gbp=ref_b,
            signal_date=signal_date,
            scheduled_exec_date=exec_date,
            is_short_open=(side_b == Side.SELL),
        )

        fill_a = self.simulate_single_leg(ord_a, exec_date)
        fill_b = self.simulate_single_leg(ord_b, exec_date)
        fills: List[LegFill] = [fill_a, fill_b]

        # Explicit fill reconciliation before any retry or unwind
        ratio_a = (
            Decimal(fill_a.filled_shares) / Decimal(target_shares_a)
            if target_shares_a > 0
            else Decimal("0")
        )
        ratio_b = (
            Decimal(fill_b.filled_shares) / Decimal(target_shares_b)
            if target_shares_b > 0
            else Decimal("0")
        )
        imbalance = abs(ratio_a - ratio_b)

        filled_a = fill_a.filled_shares
        filled_b = fill_b.filled_shares
        leg_risk_alerted = False
        leg_risk_recovered = False
        recovery_action = "none"
        recovery_realized_pnl = Decimal("0.00")

        # Both rejected -> clean abort, no leg risk
        if filled_a == 0 and filled_b == 0:
            self._audit.record(
                trade_date=exec_date,
                correlation_id=correlation_id,
                event_type="PAIR_OPEN_ABORTED",
                severity="WARN",
                pair_id=pair_id,
                message="Both legs received zero fill; open aborted cleanly.",
                details={"reason_a": fill_a.reason, "reason_b": fill_b.reason},
            )
            return PairExecutionOutcome(
                correlation_id=correlation_id,
                exec_date=exec_date,
                leg_a=leg_a,
                leg_b=leg_b,
                net_shares_a=0,
                net_shares_b=0,
                avg_price_a_gbp=Decimal("0.0000"),
                avg_price_b_gbp=Decimal("0.0000"),
                total_commission_gbp=Decimal("0.00"),
                total_stamp_duty_gbp=Decimal("0.00"),
                total_slippage_gbp=Decimal("0.00"),
                recovery_realized_pnl_gbp=Decimal("0.00"),
                fills=tuple(fills),
                leg_risk_alerted=False,
                leg_risk_recovered=False,
                recovery_action="both_legs_zero_fill_abort",
                aborted=True,
            )

        max_imbal = self._config.execution.max_leg_imbalance_ratio
        if imbalance > max_imbal:
            leg_risk_alerted = True
            self._audit.record(
                trade_date=exec_date,
                correlation_id=correlation_id,
                event_type="LEG_RISK_ALERT",
                severity="ALERT",
                pair_id=pair_id,
                message=(
                    f"Partial-fill leg imbalance {imbalance:.2%} exceeds limit {max_imbal:.2%}: "
                    f"{leg_a} filled {filled_a}/{target_shares_a}, "
                    f"{leg_b} filled {filled_b}/{target_shares_b}"
                ),
                details={
                    "leg_a": leg_a,
                    "leg_b": leg_b,
                    "filled_a": filled_a,
                    "target_a": target_shares_a,
                    "filled_b": filled_b,
                    "target_b": target_shares_b,
                    "ratio_a": f"{ratio_a:.4f}",
                    "ratio_b": f"{ratio_b:.4f}",
                    "policy": self._config.execution.leg_risk_recovery_policy,
                },
            )

            if enforce_leg_risk_recovery:
                policy = self._config.execution.leg_risk_recovery_policy
                # Optional bounded retry ONLY after explicit reconciliation
                if policy == "retry_then_unwind" and self._config.execution.max_recovery_retries > 0:
                    if ratio_a < ratio_b and fill_a.unfilled_shares > 0:
                        retry_ord = LegOrder(
                            order_id=self._next_order_id(correlation_id, "A-RETRY"),
                            correlation_id=correlation_id,
                            pair_id=pair_id,
                            symbol=leg_a,
                            side=side_a,
                            target_shares=fill_a.unfilled_shares,
                            reference_price_gbp=ref_a,
                            signal_date=signal_date,
                            scheduled_exec_date=exec_date,
                            is_short_open=(side_a == Side.SELL),
                        )
                        retry_fill = self.simulate_single_leg(
                            retry_ord, exec_date, capacity_scale=Decimal("0.25")
                        )
                        fills.append(retry_fill)
                        filled_a += retry_fill.filled_shares
                    elif ratio_b < ratio_a and fill_b.unfilled_shares > 0:
                        retry_ord = LegOrder(
                            order_id=self._next_order_id(correlation_id, "B-RETRY"),
                            correlation_id=correlation_id,
                            pair_id=pair_id,
                            symbol=leg_b,
                            side=side_b,
                            target_shares=fill_b.unfilled_shares,
                            reference_price_gbp=ref_b,
                            signal_date=signal_date,
                            scheduled_exec_date=exec_date,
                            is_short_open=(side_b == Side.SELL),
                        )
                        retry_fill = self.simulate_single_leg(
                            retry_ord, exec_date, capacity_scale=Decimal("0.25")
                        )
                        fills.append(retry_fill)
                        filled_b += retry_fill.filled_shares

                    ratio_a = Decimal(filled_a) / Decimal(target_shares_a)
                    ratio_b = Decimal(filled_b) / Decimal(target_shares_b)
                    imbalance = abs(ratio_a - ratio_b)

                # Deterministic excess unwind so remaining position is strictly hedged
                if imbalance > max_imbal:
                    matched_ratio = min(ratio_a, ratio_b)
                    matched_a = int(Decimal(target_shares_a) * matched_ratio)
                    matched_b = int(Decimal(target_shares_b) * matched_ratio)
                    excess_a = filled_a - matched_a
                    excess_b = filled_b - matched_b

                    if excess_a > 0:
                        unwind_side = Side.SELL if side_a == Side.BUY else Side.BUY
                        unwind_ord = LegOrder(
                            order_id=self._next_order_id(correlation_id, "A-UNWIND"),
                            correlation_id=correlation_id,
                            pair_id=pair_id,
                            symbol=leg_a,
                            side=unwind_side,
                            target_shares=excess_a,
                            reference_price_gbp=ref_a,
                            signal_date=exec_date,
                            scheduled_exec_date=exec_date,
                            is_short_open=False,
                        )
                        unwind_fill = self.simulate_single_leg(
                            unwind_ord, exec_date, enforce_participation=False
                        )
                        fills.append(unwind_fill)
                        filled_a -= unwind_fill.filled_shares
                        if side_a == Side.BUY:
                            recovery_realized_pnl += q_cash(
                                Decimal(unwind_fill.filled_shares)
                                * (unwind_fill.fill_price_gbp - fill_a.fill_price_gbp)
                            )
                        else:
                            recovery_realized_pnl += q_cash(
                                Decimal(unwind_fill.filled_shares)
                                * (fill_a.fill_price_gbp - unwind_fill.fill_price_gbp)
                            )

                    if excess_b > 0:
                        unwind_side = Side.SELL if side_b == Side.BUY else Side.BUY
                        unwind_ord = LegOrder(
                            order_id=self._next_order_id(correlation_id, "B-UNWIND"),
                            correlation_id=correlation_id,
                            pair_id=pair_id,
                            symbol=leg_b,
                            side=unwind_side,
                            target_shares=excess_b,
                            reference_price_gbp=ref_b,
                            signal_date=exec_date,
                            scheduled_exec_date=exec_date,
                            is_short_open=False,
                        )
                        unwind_fill = self.simulate_single_leg(
                            unwind_ord, exec_date, enforce_participation=False
                        )
                        fills.append(unwind_fill)
                        filled_b -= unwind_fill.filled_shares
                        if side_b == Side.BUY:
                            recovery_realized_pnl += q_cash(
                                Decimal(unwind_fill.filled_shares)
                                * (unwind_fill.fill_price_gbp - fill_b.fill_price_gbp)
                            )
                        else:
                            recovery_realized_pnl += q_cash(
                                Decimal(unwind_fill.filled_shares)
                                * (fill_b.fill_price_gbp - unwind_fill.fill_price_gbp)
                            )

                    recovery_action = (
                        "flattened_unhedged_leg"
                        if (filled_a == 0 or filled_b == 0)
                        else f"unwound_excess_to_matched_ratio({matched_ratio:.2%})"
                    )
                else:
                    recovery_action = "retry_filled_lagging_leg"

                leg_risk_recovered = True
                self._audit.record(
                    trade_date=exec_date,
                    correlation_id=correlation_id,
                    event_type="LEG_RISK_RECOVERED",
                    severity="INFO",
                    pair_id=pair_id,
                    message=f"Deterministic recovery completed: {recovery_action}",
                    details={
                        "final_shares_a": filled_a,
                        "final_shares_b": filled_b,
                        "recovery_realized_pnl_gbp": str(recovery_realized_pnl),
                    },
                )

        signed_a = filled_a if side_a == Side.BUY else -filled_a
        signed_b = filled_b if side_b == Side.BUY else -filled_b

        total_comm = sum((f.commission_gbp for f in fills), Decimal("0.00"))
        total_sdrt = sum((f.stamp_duty_gbp for f in fills), Decimal("0.00"))
        total_slip = sum((f.slippage_cost_gbp for f in fills), Decimal("0.00"))

        aborted = (signed_a == 0 and signed_b == 0)
        return PairExecutionOutcome(
            correlation_id=correlation_id,
            exec_date=exec_date,
            leg_a=leg_a,
            leg_b=leg_b,
            net_shares_a=signed_a,
            net_shares_b=signed_b,
            avg_price_a_gbp=fill_a.fill_price_gbp,
            avg_price_b_gbp=fill_b.fill_price_gbp,
            total_commission_gbp=q_cash(total_comm),
            total_stamp_duty_gbp=q_cash(total_sdrt),
            total_slippage_gbp=q_cash(total_slip),
            recovery_realized_pnl_gbp=q_cash(recovery_realized_pnl),
            fills=tuple(fills),
            leg_risk_alerted=leg_risk_alerted,
            leg_risk_recovered=leg_risk_recovered,
            recovery_action=recovery_action,
            aborted=aborted,
        )

    def execute_pair_close(
        self,
        correlation_id: str,
        pair_id: str,
        leg_a: str,
        leg_b: str,
        current_shares_a: int,
        current_shares_b: int,
        signal_date: date,
        exec_date: date,
    ) -> PairExecutionOutcome:
        """Close an existing pair position cleanly across both legs."""
        bar_a = self._store.get_bar(exec_date, leg_a)
        bar_b = self._store.get_bar(exec_date, leg_b)
        ref_a = bar_a.raw_open_gbp if bar_a else Decimal("0.0000")
        ref_b = bar_b.raw_open_gbp if bar_b else Decimal("0.0000")

        fills: List[LegFill] = []
        close_px_a = ref_a
        close_px_b = ref_b

        if current_shares_a != 0:
            side_a = Side.SELL if current_shares_a > 0 else Side.BUY
            ord_a = LegOrder(
                order_id=self._next_order_id(correlation_id, "A-CLOSE"),
                correlation_id=correlation_id,
                pair_id=pair_id,
                symbol=leg_a,
                side=side_a,
                target_shares=abs(current_shares_a),
                reference_price_gbp=ref_a,
                signal_date=signal_date,
                scheduled_exec_date=exec_date,
                is_short_open=False,
            )
            fill_a = self.simulate_single_leg(ord_a, exec_date, enforce_participation=False)
            fills.append(fill_a)
            close_px_a = fill_a.fill_price_gbp

        if current_shares_b != 0:
            side_b = Side.SELL if current_shares_b > 0 else Side.BUY
            ord_b = LegOrder(
                order_id=self._next_order_id(correlation_id, "B-CLOSE"),
                correlation_id=correlation_id,
                pair_id=pair_id,
                symbol=leg_b,
                side=side_b,
                target_shares=abs(current_shares_b),
                reference_price_gbp=ref_b,
                signal_date=signal_date,
                scheduled_exec_date=exec_date,
                is_short_open=False,
            )
            fill_b = self.simulate_single_leg(ord_b, exec_date, enforce_participation=False)
            fills.append(fill_b)
            close_px_b = fill_b.fill_price_gbp

        total_comm = sum((f.commission_gbp for f in fills), Decimal("0.00"))
        total_sdrt = sum((f.stamp_duty_gbp for f in fills), Decimal("0.00"))
        total_slip = sum((f.slippage_cost_gbp for f in fills), Decimal("0.00"))

        return PairExecutionOutcome(
            correlation_id=correlation_id,
            exec_date=exec_date,
            leg_a=leg_a,
            leg_b=leg_b,
            net_shares_a=-current_shares_a,
            net_shares_b=-current_shares_b,
            avg_price_a_gbp=close_px_a,
            avg_price_b_gbp=close_px_b,
            total_commission_gbp=q_cash(total_comm),
            total_stamp_duty_gbp=q_cash(total_sdrt),
            total_slippage_gbp=q_cash(total_slip),
            recovery_realized_pnl_gbp=Decimal("0.00"),
            fills=tuple(fills),
            leg_risk_alerted=False,
            leg_risk_recovered=False,
            recovery_action="none",
            aborted=False,
        )
