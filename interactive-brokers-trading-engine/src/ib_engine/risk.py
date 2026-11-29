"""Pre-trade risk controls, stale-quote gate, tick validation, and exposure limits."""

from __future__ import annotations

from decimal import Decimal
from typing import Dict, List, Optional

from ib_engine.config import FeeConfig, RiskConfig
from ib_engine.contracts import ContractPermissionError, ContractResolver, is_valid_tick
from ib_engine.market_data import MarketDataManager
from ib_engine.models import (
    ContractSpec,
    NormalizedQuote,
    OrderIntent,
    OrderSide,
    OrderType,
    RiskDecision,
    SessionState,
    quantize_money,
)


# Conservative FX conversion rates to base GBP for offline multi-currency risk checks
DEFAULT_FX_TO_GBP: Dict[str, Decimal] = {
    "GBP": Decimal("1"),
    "USD": Decimal("0.78"),
    "EUR": Decimal("0.85"),
}


class PreTradeRiskEngine:
    """Evaluates all safety, permission, quote-freshness, and exposure controls before submission."""

    def __init__(
        self,
        config: RiskConfig,
        fees: FeeConfig,
        resolver: ContractResolver,
        market_data: MarketDataManager,
        *,
        fx_to_gbp: Optional[Dict[str, Decimal]] = None,
    ) -> None:
        self._config = config
        self._fees = fees
        self._resolver = resolver
        self._market_data = market_data
        self._fx_to_gbp = dict(DEFAULT_FX_TO_GBP)
        if fx_to_gbp:
            self._fx_to_gbp.update({k.upper(): v for k, v in fx_to_gbp.items()})
        self._kill_switch = config.kill_switch_enabled

    @property
    def kill_switch_enabled(self) -> bool:
        return self._kill_switch

    def set_kill_switch(self, enabled: bool) -> None:
        self._kill_switch = enabled

    def evaluate(
        self,
        *,
        intent: OrderIntent,
        contract: ContractSpec,
        session_state: SessionState,
        open_order_count: int,
        current_position_qty: Decimal,
        available_cash_by_ccy: Dict[str, Decimal],
    ) -> RiskDecision:
        reasons: List[str] = []
        checks: Dict[str, str] = {}

        # 1. Kill switch
        if self._kill_switch:
            reasons.append("KILL_SWITCH_ACTIVE: Trading is halted by risk kill switch.")
            checks["kill_switch"] = "FAIL"
        else:
            checks["kill_switch"] = "PASS"

        # 2. Session readiness
        if session_state != SessionState.READY:
            reasons.append(f"SESSION_NOT_READY: Session state is {session_state.value}, must be READY.")
            checks["session_state"] = "FAIL"
        else:
            checks["session_state"] = "PASS"

        # 3. Contract status, trading permissions, market-data entitlement
        try:
            self._resolver.validate_trade_eligibility(contract, require_market_data=True)
            checks["contract_permissions"] = "PASS"
        except ContractPermissionError as exc:
            reasons.append(f"PERMISSION_BLOCKED: {exc}")
            checks["contract_permissions"] = "FAIL"

        # 4. Stale-quote gate
        quote_ok, quote, quote_reason = self._market_data.check_fresh_quote(contract)
        if not quote_ok or quote is None:
            reasons.append(f"MARKET_DATA_BLOCKED: {quote_reason}")
            checks["stale_quote_gate"] = "FAIL"
        else:
            checks["stale_quote_gate"] = "PASS"

        # 5. Open order count limit
        if open_order_count >= self._config.max_open_orders:
            reasons.append(
                f"MAX_OPEN_ORDERS: Open orders {open_order_count} >= limit {self._config.max_open_orders}."
            )
            checks["open_orders"] = "FAIL"
        else:
            checks["open_orders"] = "PASS"

        # 6. Quantity, min_size, lot_size, max_order_quantity
        if intent.quantity <= 0:
            reasons.append(f"INVALID_QUANTITY: Quantity must be positive, got {intent.quantity}.")
            checks["quantity"] = "FAIL"
        elif intent.quantity < contract.min_size:
            reasons.append(
                f"BELOW_MIN_SIZE: Quantity {intent.quantity} < min_size {contract.min_size} for {contract.symbol}."
            )
            checks["quantity"] = "FAIL"
        elif intent.quantity % contract.lot_size != Decimal("0"):
            reasons.append(
                f"INVALID_LOT_SIZE: Quantity {intent.quantity} is not a multiple of lot_size {contract.lot_size}."
            )
            checks["quantity"] = "FAIL"
        elif intent.quantity > self._config.max_order_quantity:
            reasons.append(
                f"MAX_ORDER_QTY: Quantity {intent.quantity} > limit {self._config.max_order_quantity}."
            )
            checks["quantity"] = "FAIL"
        else:
            checks["quantity"] = "PASS"

        # 7. Order type & limit price tick / collar validation
        ref_price_quote: Optional[Decimal] = None
        if intent.order_type == OrderType.LMT:
            if intent.limit_price is None or intent.limit_price <= 0:
                reasons.append("INVALID_LIMIT_PRICE: Limit order requires a positive limit_price.")
                checks["price_and_tick"] = "FAIL"
            elif not is_valid_tick(intent.limit_price, contract.min_tick):
                reasons.append(
                    f"INVALID_TICK: Limit price {intent.limit_price} does not conform to min_tick {contract.min_tick}."
                )
                checks["price_and_tick"] = "FAIL"
            else:
                ref_price_quote = intent.limit_price
                checks["price_and_tick"] = "PASS"
                if quote is not None:
                    deviation_bps = (
                        abs(intent.limit_price - quote.mid_quote) / quote.mid_quote
                    ) * Decimal("10000")
                    if deviation_bps > self._config.max_price_collar_bps:
                        reasons.append(
                            f"PRICE_COLLAR: Limit price {intent.limit_price} deviates {deviation_bps:.2f} bps "
                            f"from mid {quote.mid_quote} (max {self._config.max_price_collar_bps} bps)."
                        )
                        checks["price_collar"] = "FAIL"
                    else:
                        checks["price_collar"] = "PASS"
        elif intent.order_type == OrderType.MKT:
            if intent.limit_price is not None:
                reasons.append("INVALID_MARKET_ORDER: Market order must not specify limit_price.")
                checks["price_and_tick"] = "FAIL"
            else:
                checks["price_and_tick"] = "PASS"
                if quote is not None:
                    ref_price_quote = quote.ask_quote if intent.side == OrderSide.BUY else quote.bid_quote

        # 8. Notional, position limit, cash, and short-selling checks
        if ref_price_quote is not None and intent.quantity > 0:
            est_settlement_price = contract.quote_to_settlement_price(ref_price_quote)
            order_notional_settlement = quantize_money(intent.quantity * est_settlement_price)
            fx_rate = self._fx_to_gbp.get(contract.settlement_currency, Decimal("1"))
            order_notional_gbp = quantize_money(order_notional_settlement * fx_rate)

            if order_notional_gbp > self._config.max_order_notional_gbp:
                reasons.append(
                    f"MAX_ORDER_NOTIONAL: Estimated notional {order_notional_gbp} GBP "
                    f"> limit {self._config.max_order_notional_gbp} GBP."
                )
                checks["order_notional"] = "FAIL"
            else:
                checks["order_notional"] = "PASS"

            projected_qty = (
                current_position_qty + intent.quantity
                if intent.side == OrderSide.BUY
                else current_position_qty - intent.quantity
            )
            projected_notional_gbp = quantize_money(abs(projected_qty) * est_settlement_price * fx_rate)
            if projected_notional_gbp > self._config.max_position_notional_gbp:
                reasons.append(
                    f"MAX_POSITION_NOTIONAL: Projected position notional {projected_notional_gbp} GBP "
                    f"> limit {self._config.max_position_notional_gbp} GBP."
                )
                checks["position_notional"] = "FAIL"
            else:
                checks["position_notional"] = "PASS"

            if intent.side == OrderSide.BUY:
                est_comm = quantize_money(
                    max(
                        self._fees.min_commission_gbp,
                        order_notional_settlement * (self._fees.commission_rate_bps / Decimal("10000")),
                    )
                )
                est_tax = (
                    quantize_money(order_notional_settlement * self._fees.uk_stamp_duty_rate)
                    if contract.stamp_duty_applicable
                    else Decimal("0.00")
                )
                required_cash = quantize_money(order_notional_settlement + est_comm + est_tax)
                avail_cash = available_cash_by_ccy.get(contract.settlement_currency, Decimal("0.00"))
                if required_cash > avail_cash:
                    reasons.append(
                        f"INSUFFICIENT_CASH: Need {required_cash} {contract.settlement_currency}, "
                        f"available {avail_cash} {contract.settlement_currency}."
                    )
                    checks["cash_check"] = "FAIL"
                else:
                    checks["cash_check"] = "PASS"
            else:
                if not self._config.allow_short_selling and intent.quantity > current_position_qty:
                    reasons.append(
                        f"SHORT_SELLING_BLOCKED: Sell qty {intent.quantity} exceeds long position "
                        f"{current_position_qty} for {contract.symbol}."
                    )
                    checks["short_check"] = "FAIL"
                else:
                    checks["short_check"] = "PASS"

        return RiskDecision(
            approved=len(reasons) == 0,
            correlation_id=intent.correlation_id,
            intent_id=intent.intent_id,
            reasons=tuple(reasons),
            checks=checks,
        )
