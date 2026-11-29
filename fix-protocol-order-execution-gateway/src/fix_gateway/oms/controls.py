"""Pre-trade risk limits, stale-data guard, and reconciliation checks before FIX dispatch."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from fix_gateway.oms.models import (
    ControlConfig,
    MarketReferenceSnapshot,
    NewOrderRequest,
    quantize_notional,
)
from fix_gateway.protocol.constants import OrdType, Side
from fix_gateway.storage.base import OmsStore


@dataclass(frozen=True)
class ControlDecision:
    approved: bool
    code: str
    reason: str
    estimated_notional: Optional[Decimal] = None


class PreTradeControlGate:
    """Enforces explicit limits, stale market-data checks, and ClOrdID reconciliation."""

    def __init__(
        self,
        config: ControlConfig,
        market_ref: MarketReferenceSnapshot,
        oms_store: OmsStore,
    ) -> None:
        self._config = config
        self._market_ref = market_ref
        self._oms_store = oms_store

    def update_market_reference(self, market_ref: MarketReferenceSnapshot) -> None:
        self._market_ref = market_ref

    def evaluate_new_order(
        self,
        order: NewOrderRequest,
        now_utc: Optional[datetime] = None,
    ) -> ControlDecision:
        now = now_utc or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)

        # 1. Reconciliation guard: refuse ambiguous duplicate ClOrdID before sending
        if self._oms_store.get_order_by_any_cl_ord_id(order.cl_ord_id) is not None:
            return ControlDecision(
                approved=False,
                code="DUPLICATE_CL_ORD_ID",
                reason=f"Ambiguous retry blocked: ClOrdID {order.cl_ord_id!r} already exists in OMS store; reconcile first.",
            )

        # 2. Symbol and currency allow-lists
        if order.symbol not in self._config.allowed_symbols:
            return ControlDecision(
                approved=False,
                code="SYMBOL_NOT_ALLOWED",
                reason=f"Symbol {order.symbol!r} is not in configured allowed_symbols.",
            )
        if order.currency not in self._config.allowed_currencies:
            return ControlDecision(
                approved=False,
                code="CURRENCY_NOT_ALLOWED",
                reason=f"Currency {order.currency!r} is not in configured allowed_currencies.",
            )
        if order.side not in (Side.BUY, Side.SELL):
            return ControlDecision(
                approved=False,
                code="INVALID_SIDE",
                reason=f"Unsupported Side {order.side!r}.",
            )

        # 3. Quantity bounds
        if order.order_qty <= Decimal("0"):
            return ControlDecision(
                approved=False,
                code="NON_POSITIVE_QTY",
                reason="OrderQty must be strictly positive.",
            )
        if order.order_qty > self._config.max_order_qty:
            return ControlDecision(
                approved=False,
                code="MAX_QTY_EXCEEDED",
                reason=f"OrderQty {order.order_qty} exceeds limit {self._config.max_order_qty}.",
            )

        # 4. Stale market-data check
        if self._config.enforce_stale_data_check:
            age_sec = (now - self._market_ref.as_of_utc).total_seconds()
            if age_sec > self._config.max_market_data_age_sec:
                return ControlDecision(
                    approved=False,
                    code="STALE_MARKET_DATA",
                    reason=(
                        f"Reference market data is stale ({age_sec:.1f}s old > "
                        f"max {self._config.max_market_data_age_sec}s)."
                    ),
                )

        ref = self._market_ref.instruments.get(order.symbol)
        if ref is None:
            return ControlDecision(
                approved=False,
                code="MISSING_REFERENCE_PRICE",
                reason=f"No market reference price found for symbol {order.symbol!r}.",
            )
        if ref.currency != order.currency:
            return ControlDecision(
                approved=False,
                code="CURRENCY_MISMATCH",
                reason=f"Order currency {order.currency} does not match instrument currency {ref.currency}.",
            )

        # 5. Price collar and notional limit
        if order.ord_type == OrdType.LIMIT:
            if order.price is None or order.price <= Decimal("0"):
                return ControlDecision(
                    approved=False,
                    code="INVALID_LIMIT_PRICE",
                    reason="Limit order requires strictly positive Price.",
                )
            deviation_bps = (
                abs(order.price - ref.reference_price) / ref.reference_price
            ) * Decimal("10000")
            if deviation_bps > self._config.max_price_deviation_bps:
                return ControlDecision(
                    approved=False,
                    code="PRICE_COLLAR_BREACH",
                    reason=(
                        f"Limit price {order.price} deviates by {deviation_bps:.1f} bps from "
                        f"reference {ref.reference_price} (limit {self._config.max_price_deviation_bps} bps)."
                    ),
                )
            valuation_px = order.price
        elif order.ord_type == OrdType.MARKET:
            valuation_px = ref.reference_price
        else:
            return ControlDecision(
                approved=False,
                code="UNSUPPORTED_ORD_TYPE",
                reason=f"Unsupported OrdType {order.ord_type!r}.",
            )

        notional = quantize_notional(order.order_qty * valuation_px)
        if notional > self._config.max_order_notional:
            return ControlDecision(
                approved=False,
                code="MAX_NOTIONAL_EXCEEDED",
                reason=f"Order notional {notional} {order.currency} exceeds limit {self._config.max_order_notional}.",
                estimated_notional=notional,
            )

        return ControlDecision(
            approved=True,
            code="APPROVED",
            reason="Passed all pre-trade controls.",
            estimated_notional=notional,
        )
