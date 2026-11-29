"""Pre-trade order validation, risk checks, stale-data guard, and Saxo OpenAPI payload mapping."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Dict, List, Optional

from saxo_engine.application.reference_data import ReferenceDataService
from saxo_engine.application.streaming import StreamingSubscriptionManager
from saxo_engine.audit import AuditRecorder, new_correlation_id
from saxo_engine.config import RiskControlsConfig
from saxo_engine.domain.exceptions import OrderValidationError, StaleMarketDataError
from saxo_engine.domain.models import (
    AssetType,
    InstrumentDetails,
    OrderIntent,
    OrderPrecheckResult,
    OrderSide,
    OrderType,
)
from saxo_engine.domain.money import (
    ZERO,
    Clock,
    is_multiple_of_increment,
    round_money,
    to_decimal,
    utc_now,
)
from saxo_engine.ports.broker import SaxoRestPort


class OrderValidator:
    """Validates multi-asset order intents and maps them to Saxo OpenAPI /trade/v2/orders payloads."""

    def __init__(
        self,
        *,
        reference_data: ReferenceDataService,
        streaming: StreamingSubscriptionManager,
        rest_port: SaxoRestPort,
        risk_controls: RiskControlsConfig,
        clock: Clock = utc_now,
        audit: Optional[AuditRecorder] = None,
    ) -> None:
        self._ref = reference_data
        self._streaming = streaming
        self._rest = rest_port
        self._risk = risk_controls
        self._clock = clock
        self._audit = audit

    def validate_and_precheck(
        self, intent: OrderIntent, *, correlation_id: Optional[str] = None
    ) -> OrderPrecheckResult:
        """Run all deterministic local pre-trade controls, map Saxo payload, and run broker precheck."""
        corr_id = correlation_id or intent.correlation_id or new_correlation_id("precheck")
        reasons: List[str] = []

        # 1. Account & client entitlement validation
        client = self._ref.get_client(correlation_id=corr_id)
        account = self._ref.get_account(intent.account_key, refresh=True, correlation_id=corr_id)
        if account is None:
            raise OrderValidationError(
                f"Account {intent.account_key!r} does not exist", correlation_id=corr_id
            )
        if not account.active:
            raise OrderValidationError(
                f"Account {intent.account_key} ({account.display_name}) is inactive",
                correlation_id=corr_id,
            )

        # 2. Instrument & SIM capability validation
        details = self._ref.resolve_instrument(
            intent.instrument_key.uic,
            intent.instrument_key.asset_type.value,
            correlation_id=corr_id,
        )
        asset_type = details.key.asset_type

        if not self._ref.is_asset_type_sim_enabled(asset_type):
            raise OrderValidationError(
                f"AssetType {asset_type.value} is not enabled in SIM capabilities configuration",
                correlation_id=corr_id,
            )
        if not details.tradable:
            raise OrderValidationError(
                f"Instrument {details.symbol} ({details.key.canonical_id}) is not tradable in SIM",
                correlation_id=corr_id,
            )
        if asset_type not in client.legal_asset_types:
            raise OrderValidationError(
                f"Client {client.client_key} is not legally entitled to trade {asset_type.value}",
                correlation_id=corr_id,
            )
        if asset_type not in account.allowed_asset_types:
            raise OrderValidationError(
                f"Account {account.account_key} ({account.account_type}) does not permit "
                f"{asset_type.value}; allowed: {[a.value for a in account.allowed_asset_types]}",
                correlation_id=corr_id,
            )

        # 3. Order type, duration, quantity, and price increment checks
        if intent.order_type not in details.supported_order_types:
            reasons.append(
                f"OrderType {intent.order_type.value} not supported for {details.symbol} "
                f"(supported: {[o.value for o in details.supported_order_types]})"
            )
        if intent.duration not in details.supported_durations:
            reasons.append(
                f"Duration {intent.duration.value} not supported for {details.symbol} "
                f"(supported: {[d.value for d in details.supported_durations]})"
            )
        if intent.quantity <= ZERO:
            reasons.append(f"Quantity must be positive, got {intent.quantity}")
        elif intent.quantity < details.min_trade_size:
            reasons.append(
                f"Quantity {intent.quantity} is below minimum trade size {details.min_trade_size} "
                f"for {details.symbol}"
            )
        elif not is_multiple_of_increment(intent.quantity, details.lot_size):
            reasons.append(
                f"Quantity {intent.quantity} is not a multiple of lot_size {details.lot_size} "
                f"for {details.symbol}"
            )

        self._validate_prices(intent, details, reasons)

        if reasons:
            self._record_rejection(corr_id, intent, reasons)
            raise OrderValidationError("; ".join(reasons), correlation_id=corr_id)

        # 4. Market data availability & staleness check
        book = self._streaming.get_book(details.key)
        if book is None or book.best_bid is None or book.best_ask is None:
            raise StaleMarketDataError(
                f"No active market quote in streaming manager for {details.symbol} ({details.key.canonical_id}); "
                "fetch snapshot or subscribe before submitting orders",
                correlation_id=corr_id,
            )

        now = self._clock()
        quote_age_seconds = (now - book.last_updated_utc).total_seconds()
        if quote_age_seconds > self._risk.max_quote_age_seconds:
            msg = (
                f"Market data for {details.symbol} ({details.key.canonical_id}) is stale: "
                f"age={quote_age_seconds:.1f}s > limit={self._risk.max_quote_age_seconds}s"
            )
            self._record_rejection(corr_id, intent, [msg])
            raise StaleMarketDataError(msg, correlation_id=corr_id)

        if book.is_synthetic and not intent.allow_synthetic_quote_execution:
            msg = (
                f"Execution against synthetic fixture quote ({book.fixture_label}) is disabled "
                f"for intent {intent.external_reference}"
            )
            self._record_rejection(corr_id, intent, [msg])
            raise OrderValidationError(msg, correlation_id=corr_id)

        # 5. Notional, exposure, and buying-power risk checks
        ref_price = self._reference_price(intent, book.best_bid, book.best_ask)
        fx_rates = self._rest.get_fx_rates_to_gbp(correlation_id=corr_id)
        fx_to_gbp = fx_rates.get(details.currency, Decimal("1"))
        notional_ccy = round_money(intent.quantity * ref_price)
        notional_gbp = round_money(notional_ccy * fx_to_gbp)

        if notional_gbp > self._risk.max_single_order_notional_gbp:
            msg = (
                f"Order notional £{notional_gbp} exceeds max_single_order_notional_gbp "
                f"£{self._risk.max_single_order_notional_gbp}"
            )
            self._record_rejection(corr_id, intent, [msg])
            raise OrderValidationError(msg, correlation_id=corr_id)

        existing_positions = self._rest.get_net_positions(account.account_key, correlation_id=corr_id)
        existing_qty = ZERO
        for pos in existing_positions:
            if pos.instrument_key == details.key:
                existing_qty = pos.net_quantity
                break
        signed_qty = intent.quantity if intent.side == OrderSide.BUY else -intent.quantity
        projected_notional_gbp = round_money(abs(existing_qty + signed_qty) * ref_price * fx_to_gbp)
        if projected_notional_gbp > self._risk.max_position_notional_gbp:
            msg = (
                f"Projected position notional £{projected_notional_gbp} exceeds "
                f"max_position_notional_gbp £{self._risk.max_position_notional_gbp}"
            )
            self._record_rejection(corr_id, intent, [msg])
            raise OrderValidationError(msg, correlation_id=corr_id)

        balances = self._rest.get_account_balances(account.account_key, correlation_id=corr_id)
        required_power_gbp = (
            round_money(notional_gbp * Decimal("0.05"))
            if asset_type == AssetType.FX_SPOT
            else notional_gbp
        )
        if intent.side == OrderSide.BUY and required_power_gbp > balances.margin_available_base_ccy:
            msg = (
                f"Insufficient buying power/margin on {account.account_key}: "
                f"required £{required_power_gbp}, available £{balances.margin_available_base_ccy}"
            )
            self._record_rejection(corr_id, intent, [msg])
            raise OrderValidationError(msg, correlation_id=corr_id)

        # 6. Map to Saxo OpenAPI /trade/v2/orders payload & run broker precheck
        payload = self.map_to_saxo_payload(intent, details)
        precheck_resp = self._rest.precheck_order(payload, correlation_id=corr_id)
        est_cost = to_decimal(str(precheck_resp.get("EstimatedCostGbp", "0.00")), field_name="EstimatedCostGbp")

        if self._audit:
            self._audit.record(
                correlation_id=corr_id,
                event_type="ORDER_PRECHECK",
                outcome="PASSED",
                payload={
                    "external_reference": intent.external_reference,
                    "account_key": intent.account_key,
                    "instrument": details.key.canonical_id,
                    "symbol": details.symbol,
                    "side": intent.side.value,
                    "quantity": str(intent.quantity),
                    "order_type": intent.order_type.value,
                    "quote_source": book.source,
                    "is_synthetic_quote": book.is_synthetic,
                    "estimated_notional_gbp": str(notional_gbp),
                    "estimated_cost_gbp": str(est_cost),
                },
            )

        return OrderPrecheckResult(
            passed=True,
            correlation_id=corr_id,
            estimated_notional_ccy=notional_ccy,
            estimated_notional_gbp=notional_gbp,
            estimated_cost_gbp=est_cost,
            currency=details.currency,
            reasons=(),
            mapped_payload=payload,
        )

    def map_to_saxo_payload(
        self, intent: OrderIntent, details: InstrumentDetails
    ) -> Dict[str, Any]:
        """Map domain OrderIntent to Saxo OpenAPI /trade/v2/orders JSON structure."""
        payload: Dict[str, Any] = {
            "AccountKey": intent.account_key,
            "Uic": details.key.uic,
            "AssetType": details.key.asset_type.value,
            "BuySell": intent.side.value,
            "Amount": str(intent.quantity),
            "OrderType": intent.order_type.value,
            "OrderDuration": {"DurationType": intent.duration.value},
            "ManualOrder": False,
            "ExternalReference": intent.external_reference,
        }
        if intent.limit_price is not None:
            payload["OrderPrice"] = str(intent.limit_price)
        if intent.stop_price is not None:
            payload["StopPrice"] = str(intent.stop_price)
        return payload

    @staticmethod
    def _validate_prices(
        intent: OrderIntent, details: InstrumentDetails, reasons: List[str]
    ) -> None:
        if intent.order_type == OrderType.MARKET:
            if intent.limit_price is not None or intent.stop_price is not None:
                reasons.append("Market orders must not specify limit_price or stop_price")
        elif intent.order_type == OrderType.LIMIT:
            if intent.limit_price is None or intent.limit_price <= ZERO:
                reasons.append("Limit orders require positive limit_price")
            elif not is_multiple_of_increment(intent.limit_price, details.tick_size):
                reasons.append(
                    f"limit_price {intent.limit_price} is not an exact multiple of tick_size "
                    f"{details.tick_size} for {details.symbol}"
                )
        elif intent.order_type == OrderType.STOP:
            if intent.stop_price is None or intent.stop_price <= ZERO:
                reasons.append("Stop orders require positive stop_price")
            elif not is_multiple_of_increment(intent.stop_price, details.tick_size):
                reasons.append(
                    f"stop_price {intent.stop_price} is not an exact multiple of tick_size "
                    f"{details.tick_size} for {details.symbol}"
                )
        elif intent.order_type == OrderType.STOP_LIMIT:
            if intent.limit_price is None or intent.stop_price is None:
                reasons.append("StopLimit orders require both limit_price and stop_price")
            else:
                if intent.limit_price <= ZERO or not is_multiple_of_increment(
                    intent.limit_price, details.tick_size
                ):
                    reasons.append(
                        f"limit_price {intent.limit_price} is invalid for tick_size {details.tick_size}"
                    )
                if intent.stop_price <= ZERO or not is_multiple_of_increment(
                    intent.stop_price, details.tick_size
                ):
                    reasons.append(
                        f"stop_price {intent.stop_price} is invalid for tick_size {details.tick_size}"
                    )

    @staticmethod
    def _reference_price(intent: OrderIntent, best_bid: Decimal, best_ask: Decimal) -> Decimal:
        if intent.limit_price is not None:
            return intent.limit_price
        if intent.stop_price is not None:
            return intent.stop_price
        return best_ask if intent.side == OrderSide.BUY else best_bid

    def _record_rejection(self, corr_id: str, intent: OrderIntent, reasons: List[str]) -> None:
        if self._audit:
            self._audit.record(
                correlation_id=corr_id,
                event_type="ORDER_VALIDATION",
                outcome="REJECTED",
                payload={
                    "external_reference": intent.external_reference,
                    "account_key": intent.account_key,
                    "instrument": intent.instrument_key.canonical_id,
                    "reasons": reasons,
                },
            )
