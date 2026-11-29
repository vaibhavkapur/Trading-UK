"""Pre-trade risk, market-data freshness, credential validity, tick/lot, and routing controls."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Dict

from ..clock import Clock
from ..config import RiskLimitsConfig
from ..domain.capabilities import BrokerCapability, CapabilityRegistry
from ..domain.exceptions import (
    CredentialStaleError,
    ExplicitRoutingRequiredError,
    InstrumentNotFoundError,
    MarketDataStaleError,
    PreTradeRiskError,
)
from ..domain.models import (
    BrokerId,
    DataFreshness,
    Instrument,
    OrderIntent,
    OrderType,
    Quote,
)
from ..domain.money import FxRateTable, Price, Quantity
from ..ports.broker import BrokerAdapter


@dataclass(frozen=True)
class PreTradeEvaluation:
    broker: BrokerId
    capability: BrokerCapability
    instrument: Instrument
    quote: Quote
    reference_price: Decimal
    estimated_notional_gbp: Decimal


class PreTradeControlEngine:
    """Fail-closed pre-trade validation pipeline."""

    def __init__(
        self,
        *,
        capabilities: CapabilityRegistry,
        instruments: Dict[str, Instrument],
        fx_rates: FxRateTable,
        risk_limits: RiskLimitsConfig,
        clock: Clock,
    ) -> None:
        self._capabilities = capabilities
        self._instruments = instruments
        self._fx_rates = fx_rates
        self._limits = risk_limits
        self._clock = clock

    def evaluate(self, intent: OrderIntent, adapter: BrokerAdapter) -> PreTradeEvaluation:
        now = self._clock.now_utc()

        # 1. Explicit broker routing required (never guess or silently route)
        if intent.target_broker is None:
            raise ExplicitRoutingRequiredError(
                "target_broker must be explicitly provided on every OrderIntent; implicit routing is forbidden."
            )

        # 2. Resolve canonical instrument
        instrument = self._instruments.get(intent.canonical_symbol)
        if instrument is None:
            raise InstrumentNotFoundError(
                f"Unknown canonical instrument: {intent.canonical_symbol!r}",
                details={"canonical_symbol": intent.canonical_symbol},
            )

        # 3. Validate credentials BEFORE market data or execution
        cred = adapter.credential_status()
        if not cred.is_valid(now):
            raise CredentialStaleError(
                f"Broker {intent.target_broker.value} credentials are expired or unauthenticated; failing closed.",
                details=cred.to_dict(now),
            )

        # 4. Validate broker capabilities & product semantics
        capability = self._capabilities.validate_intent(intent, instrument)

        # 5. Fetch and validate quote freshness + entitlement
        quote = adapter.get_quote(instrument)
        if not quote.entitled or quote.freshness is DataFreshness.UNENTITLED:
            raise MarketDataStaleError(
                f"Missing market-data entitlement for {instrument.canonical_symbol} on {adapter.broker_id.value}.",
                details=quote.to_dict(),
            )
        if quote.freshness is DataFreshness.DELAYED_15M:
            raise MarketDataStaleError(
                f"Delayed market data ({quote.freshness.value}) blocked for execution of "
                f"{instrument.canonical_symbol} on {adapter.broker_id.value}.",
                details=quote.to_dict(),
            )
        age = quote.age_seconds(now)
        if age > Decimal(self._limits.max_quote_age_seconds) or age < Decimal("-5"):
            raise MarketDataStaleError(
                f"Stale quote for {instrument.canonical_symbol} on {adapter.broker_id.value}: "
                f"age={age}s exceeds max={self._limits.max_quote_age_seconds}s.",
                details={**quote.to_dict(), "age_seconds": format(age, "f")},
            )

        # 6. Quantity, lot-size, and tick-size checks
        if intent.quantity > self._limits.max_order_quantity:
            raise PreTradeRiskError(
                f"Order quantity {intent.quantity} exceeds max_order_quantity {self._limits.max_order_quantity}.",
                details={"quantity": format(intent.quantity, "f")},
            )

        qty_obj = Quantity(intent.quantity)
        if not capability.supports_fractional_quantity and not qty_obj.is_multiple_of(instrument.lot_size):
            raise PreTradeRiskError(
                f"Quantity {intent.quantity} is not a multiple of lot_size {instrument.lot_size} "
                f"for {instrument.canonical_symbol} on {adapter.broker_id.value}.",
                details={"quantity": format(intent.quantity, "f"), "lot_size": format(instrument.lot_size, "f")},
            )

        if intent.limit_price is not None:
            px = Price(value=intent.limit_price, currency=instrument.quote_currency)
            if not px.is_on_tick(instrument.tick_size):
                raise PreTradeRiskError(
                    f"limit_price {intent.limit_price} does not conform to tick_size {instrument.tick_size} "
                    f"for {instrument.canonical_symbol}.",
                    details={"limit_price": format(intent.limit_price, "f"), "tick_size": format(instrument.tick_size, "f")},
                )

        if intent.stop_price is not None:
            spx = Price(value=intent.stop_price, currency=instrument.quote_currency)
            if not spx.is_on_tick(instrument.tick_size):
                raise PreTradeRiskError(
                    f"stop_price {intent.stop_price} does not conform to tick_size {instrument.tick_size} "
                    f"for {instrument.canonical_symbol}.",
                    details={"stop_price": format(intent.stop_price, "f"), "tick_size": format(instrument.tick_size, "f")},
                )

        # 7. Price collar & notional limit in GBP
        ref_price = intent.limit_price or intent.stop_price or quote.mid
        if intent.order_type in (OrderType.LIMIT, OrderType.STOP, OrderType.STOP_LIMIT, OrderType.MARKET_IF_TOUCHED):
            check_px = intent.limit_price or intent.stop_price
            if check_px is not None and quote.mid > Decimal("0"):
                deviation_bps = abs(check_px - quote.mid) / quote.mid * Decimal("10000")
                if deviation_bps > Decimal(self._limits.price_collar_bps):
                    raise PreTradeRiskError(
                        f"Order price {check_px} deviates {deviation_bps.quantize(Decimal('0.01'))} bps from "
                        f"quote mid {quote.mid} (max collar {self._limits.price_collar_bps} bps).",
                        details={
                            "order_price": format(check_px, "f"),
                            "quote_mid": format(quote.mid, "f"),
                            "max_collar_bps": self._limits.price_collar_bps,
                        },
                    )

        notional_settle = instrument.notional_in_settlement(intent.quantity, ref_price)
        notional_gbp = self._fx_rates.convert_money_to_gbp(notional_settle).amount
        if notional_gbp > self._limits.max_order_notional_gbp:
            raise PreTradeRiskError(
                f"Estimated notional £{notional_gbp} exceeds max_order_notional_gbp £{self._limits.max_order_notional_gbp}.",
                details={
                    "estimated_notional_gbp": format(notional_gbp, "f"),
                    "max_order_notional_gbp": format(self._limits.max_order_notional_gbp, "f"),
                },
            )

        return PreTradeEvaluation(
            broker=adapter.broker_id,
            capability=capability,
            instrument=instrument,
            quote=quote,
            reference_price=ref_price,
            estimated_notional_gbp=notional_gbp,
        )
