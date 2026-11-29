"""Pre-trade risk controls, stale-data guards, and ambiguous-retry reconciliation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Dict, List, Optional, Sequence, Tuple

from ftse_quant.config import RiskControlConfig
from ftse_quant.data.store import PointInTimeStore
from ftse_quant.data.validation import check_data_freshness
from ftse_quant.models import (
    ControlViolation,
    Fill,
    Order,
    OrderReason,
    OrderStatus,
    Side,
    quantize_money,
)


class RiskControlEngine:
    """Enforces stale-data checks and explicit position/order/turnover limits."""

    def __init__(self, config: RiskControlConfig) -> None:
        self._config = config

    @property
    def config(self) -> RiskControlConfig:
        return self._config

    def validate_freshness(
        self,
        store: PointInTimeStore,
        tickers: Sequence[str],
        evaluation_date: date,
    ) -> List[ControlViolation]:
        stale = check_data_freshness(
            store=store,
            tickers=tickers,
            evaluation_date=evaluation_date,
            max_stale_calendar_days=self._config.max_stale_calendar_days,
        )
        violations: List[ControlViolation] = []
        for ticker, age in sorted(stale.items()):
            violations.append(
                ControlViolation(
                    rule_name="STALE_DATA_GUARD",
                    ticker=ticker,
                    message=(
                        f"Market data for {ticker} is stale by {age} calendar days "
                        f"(limit: {self._config.max_stale_calendar_days})."
                    ),
                )
            )
        return violations

    def validate_orders(
        self,
        orders: Sequence[Order],
        current_positions: Dict[str, int],
        nav: Decimal,
    ) -> Tuple[List[Order], List[ControlViolation]]:
        """Validate proposed orders against explicit pre-trade controls.

        Returns ``(approved_orders, violations)``. Mandatory delisting
        liquidations bypass discretionary notional/turnover caps while still
        obeying long-only share availability.
        """
        approved: List[Order] = []
        violations: List[ControlViolation] = []
        cumulative_notional = Decimal("0")

        for order in orders:
            if order.quantity <= 0:
                violations.append(
                    ControlViolation(
                        rule_name="NON_POSITIVE_QUANTITY",
                        ticker=order.ticker,
                        message=f"Order {order.client_order_id} has quantity {order.quantity} <= 0.",
                    )
                )
                continue

            held_qty = current_positions.get(order.ticker, 0)
            if order.side == Side.SELL and not self._config.allow_shorting:
                if order.quantity > held_qty:
                    violations.append(
                        ControlViolation(
                            rule_name="NO_SHORTING_LIMIT",
                            ticker=order.ticker,
                            message=(
                                f"Sell quantity {order.quantity} exceeds held shares {held_qty} "
                                f"for {order.ticker}."
                            ),
                        )
                    )
                    continue

            is_mandatory_exit = order.reason in (
                OrderReason.DELISTING_LIQUIDATION,
                OrderReason.INDEX_REMOVAL,
            )

            if not is_mandatory_exit and order.estimated_notional > self._config.max_single_order_notional_gbp:
                violations.append(
                    ControlViolation(
                        rule_name="MAX_ORDER_NOTIONAL",
                        ticker=order.ticker,
                        message=(
                            f"Order {order.client_order_id} notional GBP {order.estimated_notional} "
                            f"exceeds limit GBP {self._config.max_single_order_notional_gbp}."
                        ),
                    )
                )
                continue

            if not is_mandatory_exit and nav > Decimal("0") and order.side == Side.BUY:
                projected_qty = held_qty + order.quantity
                projected_val = quantize_money(Decimal(projected_qty) * order.reference_price)
                projected_weight = projected_val / nav
                if projected_weight > self._config.max_single_position_weight:
                    violations.append(
                        ControlViolation(
                            rule_name="MAX_POSITION_WEIGHT",
                            ticker=order.ticker,
                            message=(
                                f"Projected weight {projected_weight:.4f} for {order.ticker} "
                                f"exceeds limit {self._config.max_single_position_weight}."
                            ),
                        )
                    )
                    continue

            if not is_mandatory_exit and nav > Decimal("0"):
                next_turnover = (cumulative_notional + order.estimated_notional) / nav
                if next_turnover > self._config.max_daily_turnover:
                    violations.append(
                        ControlViolation(
                            rule_name="MAX_DAILY_TURNOVER",
                            ticker=order.ticker,
                            message=(
                                f"Projected daily turnover {next_turnover:.4f} exceeds limit "
                                f"{self._config.max_daily_turnover}."
                            ),
                        )
                    )
                    continue

            cumulative_notional += order.estimated_notional
            approved.append(order)

        return approved, violations


@dataclass(frozen=True)
class ReconciliationResult:
    """Outcome of checking execution state prior to retrying an ambiguous order."""

    client_order_id: str
    correlation_id: str
    status: OrderStatus
    allow_retry: bool
    reconciled_fill: Optional[Fill]
    message: str


class ExecutionReconciler:
    """Tracks order submission idempotency and reconciles ambiguous retries.

    Prevents duplicate executions when an execution venue or transport times out
    after receiving an order: callers must invoke ``reconcile_before_retry``
    against the venue's fill ledger before any retry is permitted.
    """

    def __init__(self, require_reconciliation: bool = True) -> None:
        self._require_reconciliation = require_reconciliation
        self._order_states: Dict[str, OrderStatus] = {}
        self._fills_by_order_id: Dict[str, Fill] = {}

    def register_submission(self, order: Order) -> OrderStatus:
        existing = self._order_states.get(order.client_order_id)
        if existing in (OrderStatus.FILLED, OrderStatus.PENDING):
            return OrderStatus.DUPLICATE_SKIPPED
        if existing == OrderStatus.AMBIGUOUS_PENDING_RECON:
            if self._require_reconciliation:
                return OrderStatus.AMBIGUOUS_PENDING_RECON
        self._order_states[order.client_order_id] = OrderStatus.PENDING
        return OrderStatus.PENDING

    def mark_ambiguous(self, client_order_id: str) -> None:
        """Record an unacknowledged/timed-out submission requiring reconciliation."""
        self._order_states[client_order_id] = OrderStatus.AMBIGUOUS_PENDING_RECON

    def record_fill(self, fill: Fill) -> None:
        self._order_states[fill.client_order_id] = OrderStatus.FILLED
        self._fills_by_order_id[fill.client_order_id] = fill

    def record_rejection(self, client_order_id: str) -> None:
        self._order_states[client_order_id] = OrderStatus.REJECTED

    def get_status(self, client_order_id: str) -> Optional[OrderStatus]:
        return self._order_states.get(client_order_id)

    def reconcile_before_retry(
        self,
        order: Order,
        venue_fills: Sequence[Fill],
    ) -> ReconciliationResult:
        """Inspect venue fill ledger before permitting retry of an ambiguous order."""
        matching = [f for f in venue_fills if f.client_order_id == order.client_order_id]
        if matching:
            fill = matching[0]
            self.record_fill(fill)
            return ReconciliationResult(
                client_order_id=order.client_order_id,
                correlation_id=order.correlation_id,
                status=OrderStatus.DUPLICATE_SKIPPED,
                allow_retry=False,
                reconciled_fill=fill,
                message=(
                    f"Reconciliation found existing fill {fill.fill_id} for "
                    f"{order.client_order_id}; duplicate retry blocked."
                ),
            )

        # Confirmed absent at venue: safe to authorize retry
        self._order_states[order.client_order_id] = OrderStatus.PENDING
        return ReconciliationResult(
            client_order_id=order.client_order_id,
            correlation_id=order.correlation_id,
            status=OrderStatus.PENDING,
            allow_retry=True,
            reconciled_fill=None,
            message=(
                f"Reconciliation confirmed no fill at venue for {order.client_order_id}; "
                "safe retry authorized."
            ),
        )
