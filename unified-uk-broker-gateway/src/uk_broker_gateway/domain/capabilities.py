"""Broker Capability Registry — makes product, account, order-type, and data differences explicit.

The gateway never hides execution or product differences across brokers:
- IBKR: Cash equities (LSE GBX->GBP, SDRT) & FX, cash/margin, whole shares, shorting on margin only.
- Trading 212: Cash equities/ETFs (ISA/Cash), fractional shares allowed, NO shorting, NO CFDs/FX.
- IG: Leveraged UK CFDs (shares/indices), shorting + guaranteed stops, NO cash equities or spot FX.
- Saxo: Multi-asset (cash equities + CFDs + FX), OAuth token TTL, TRAILING_STOP, margin & cash.
- OANDA: Spot FX margin only, fractional/unit sizing, MARKET_IF_TOUCHED, NO equities or CFDs.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, List, Optional

from .exceptions import CapabilityNotSupportedError
from .models import (
    AccountType,
    AssetClass,
    BrokerId,
    DataFreshness,
    Instrument,
    OrderIntent,
    OrderType,
    ProductClass,
    TimeInForce,
)
from .money import Quantity


@dataclass(frozen=True)
class BrokerCapability:
    broker: BrokerId
    display_name: str
    product_classes: FrozenSet[ProductClass]
    asset_classes: FrozenSet[AssetClass]
    account_types: FrozenSet[AccountType]
    default_account_type: AccountType
    order_types: FrozenSet[OrderType]
    time_in_force: FrozenSet[TimeInForce]
    supports_fractional_quantity: bool
    supports_short_selling: bool
    supports_guaranteed_stop: bool
    supports_hedging: bool
    default_data_freshness: DataFreshness
    fee_model_summary: str
    settlement_notes: str
    native_identifier_scheme: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "broker": self.broker.value,
            "display_name": self.display_name,
            "product_classes": sorted(p.value for p in self.product_classes),
            "asset_classes": sorted(a.value for a in self.asset_classes),
            "account_types": sorted(a.value for a in self.account_types),
            "default_account_type": self.default_account_type.value,
            "order_types": sorted(o.value for o in self.order_types),
            "time_in_force": sorted(t.value for t in self.time_in_force),
            "supports_fractional_quantity": self.supports_fractional_quantity,
            "supports_short_selling": self.supports_short_selling,
            "supports_guaranteed_stop": self.supports_guaranteed_stop,
            "supports_hedging": self.supports_hedging,
            "default_data_freshness": self.default_data_freshness.value,
            "fee_model_summary": self.fee_model_summary,
            "settlement_notes": self.settlement_notes,
            "native_identifier_scheme": self.native_identifier_scheme,
        }


DEFAULT_CAPABILITIES: Dict[BrokerId, BrokerCapability] = {
    BrokerId.IBKR: BrokerCapability(
        broker=BrokerId.IBKR,
        display_name="Interactive Brokers UK",
        product_classes=frozenset({ProductClass.CASH_EQUITY, ProductClass.FX}),
        asset_classes=frozenset({AssetClass.EQUITY, AssetClass.ETF, AssetClass.FX_SPOT}),
        account_types=frozenset({AccountType.CASH, AccountType.MARGIN}),
        default_account_type=AccountType.MARGIN,
        order_types=frozenset(
            {OrderType.MARKET, OrderType.LIMIT, OrderType.STOP, OrderType.STOP_LIMIT}
        ),
        time_in_force=frozenset({TimeInForce.DAY, TimeInForce.GTC, TimeInForce.IOC, TimeInForce.FOK}),
        supports_fractional_quantity=False,
        supports_short_selling=True,
        supports_guaranteed_stop=False,
        supports_hedging=False,
        default_data_freshness=DataFreshness.REALTIME,
        fee_model_summary="Tiered/fixed LSE commission (min £3.00) + 0.5% UK SDRT on UK cash equity buys.",
        settlement_notes="LSE equities quoted in GBX (pence), settled in GBP T+2.",
        native_identifier_scheme="conId + secType + exchange (e.g. conId=26559801, STK, LSE)",
    ),
    BrokerId.TRADING212: BrokerCapability(
        broker=BrokerId.TRADING212,
        display_name="Trading 212 UK (Invest / ISA)",
        product_classes=frozenset({ProductClass.CASH_EQUITY}),
        asset_classes=frozenset({AssetClass.EQUITY, AssetClass.ETF}),
        account_types=frozenset({AccountType.CASH, AccountType.ISA}),
        default_account_type=AccountType.ISA,
        order_types=frozenset(
            {OrderType.MARKET, OrderType.LIMIT, OrderType.STOP, OrderType.STOP_LIMIT}
        ),
        time_in_force=frozenset({TimeInForce.DAY, TimeInForce.GTC}),
        supports_fractional_quantity=True,
        supports_short_selling=False,
        supports_guaranteed_stop=False,
        supports_hedging=False,
        default_data_freshness=DataFreshness.REALTIME,
        fee_model_summary="0% commission + 0.5% UK SDRT on UK equity buys + 0.15% FX fee on non-GBP.",
        settlement_notes="Cash/ISA ownership only; no margin, no short selling, no CFDs/FX.",
        native_identifier_scheme="ticker (e.g. SHELl_EQ)",
    ),
    BrokerId.IG: BrokerCapability(
        broker=BrokerId.IG,
        display_name="IG Markets UK (CFD)",
        product_classes=frozenset({ProductClass.CFD}),
        asset_classes=frozenset({AssetClass.CFD_EQUITY, AssetClass.CFD_INDEX}),
        account_types=frozenset({AccountType.CFD}),
        default_account_type=AccountType.CFD,
        order_types=frozenset({OrderType.MARKET, OrderType.LIMIT, OrderType.STOP}),
        time_in_force=frozenset({TimeInForce.DAY, TimeInForce.GTC, TimeInForce.FOK}),
        supports_fractional_quantity=True,
        supports_short_selling=True,
        supports_guaranteed_stop=True,
        supports_hedging=True,
        default_data_freshness=DataFreshness.REALTIME,
        fee_model_summary="Spread/commission + overnight funding; no UK SDRT; optional guaranteed stop premium.",
        settlement_notes="Leveraged OTC CFD contracts settled in GBP; margin required; not cash share ownership.",
        native_identifier_scheme="epic + dealReference / dealId (e.g. KA.D.SHEL.DAILY.IP)",
    ),
    BrokerId.SAXO: BrokerCapability(
        broker=BrokerId.SAXO,
        display_name="Saxo Markets UK (Multi-Asset)",
        product_classes=frozenset({ProductClass.CASH_EQUITY, ProductClass.CFD, ProductClass.FX}),
        asset_classes=frozenset(
            {AssetClass.EQUITY, AssetClass.ETF, AssetClass.CFD_EQUITY, AssetClass.CFD_INDEX, AssetClass.FX_SPOT}
        ),
        account_types=frozenset({AccountType.CASH, AccountType.MARGIN}),
        default_account_type=AccountType.MARGIN,
        order_types=frozenset(
            {
                OrderType.MARKET,
                OrderType.LIMIT,
                OrderType.STOP,
                OrderType.STOP_LIMIT,
                OrderType.TRAILING_STOP,
            }
        ),
        time_in_force=frozenset({TimeInForce.DAY, TimeInForce.GTC, TimeInForce.IOC, TimeInForce.FOK}),
        supports_fractional_quantity=False,
        supports_short_selling=True,
        supports_guaranteed_stop=False,
        supports_hedging=False,
        default_data_freshness=DataFreshness.REALTIME,
        fee_model_summary="Asset-class dependent commission (0.08% UK shares min £3 + SDRT; spread/commission on CFDs & FX).",
        settlement_notes="Distinct AssetType per product (Stock vs CfdOnStock vs FxSpot); OAuth token TTL enforced.",
        native_identifier_scheme="Uic + AssetType (e.g. 21749:Stock, 31:FxSpot)",
    ),
    BrokerId.OANDA: BrokerCapability(
        broker=BrokerId.OANDA,
        display_name="OANDA Europe (v20 FX)",
        product_classes=frozenset({ProductClass.FX}),
        asset_classes=frozenset({AssetClass.FX_SPOT}),
        account_types=frozenset({AccountType.FX_MARGIN}),
        default_account_type=AccountType.FX_MARGIN,
        order_types=frozenset(
            {OrderType.MARKET, OrderType.LIMIT, OrderType.STOP, OrderType.MARKET_IF_TOUCHED}
        ),
        time_in_force=frozenset({TimeInForce.GTC, TimeInForce.IOC, TimeInForce.FOK}),
        supports_fractional_quantity=False,
        supports_short_selling=True,
        supports_guaranteed_stop=True,
        supports_hedging=False,
        default_data_freshness=DataFreshness.REALTIME,
        fee_model_summary="Spread-only pricing + daily financing rollover; no UK SDRT.",
        settlement_notes="Margin spot FX unit sizing (1 unit = 1 base currency unit); FCA retail leverage caps.",
        native_identifier_scheme="instrument + transactionId (e.g. GBP_USD)",
    ),
}


class CapabilityRegistry:
    """Registry holding explicit broker capabilities and fail-closed intent validation."""

    def __init__(self, capabilities: Optional[Dict[BrokerId, BrokerCapability]] = None) -> None:
        self._capabilities: Dict[BrokerId, BrokerCapability] = dict(
            capabilities if capabilities is not None else DEFAULT_CAPABILITIES
        )

    def get(self, broker: BrokerId) -> BrokerCapability:
        if broker not in self._capabilities:
            raise CapabilityNotSupportedError(
                f"Broker {broker.value!r} is not registered in the capability registry."
            )
        return self._capabilities[broker]

    def list_all(self) -> List[BrokerCapability]:
        return [self._capabilities[b] for b in sorted(self._capabilities, key=lambda x: x.value)]

    def validate_intent(self, intent: OrderIntent, instrument: Instrument) -> BrokerCapability:
        """Fail closed if the target broker cannot safely execute this intent and instrument."""
        if intent.target_broker is None:
            raise CapabilityNotSupportedError("target_broker is required for capability validation.")

        cap = self.get(intent.target_broker)
        violations: List[str] = []

        # 1. Explicit product class confirmation (never confuse Cash Equity vs CFD vs FX)
        if (
            intent.expected_product_class is not None
            and intent.expected_product_class != instrument.product_class
        ):
            violations.append(
                f"Product class mismatch: intent expected {intent.expected_product_class.value}, "
                f"but {instrument.canonical_symbol} is {instrument.product_class.value}"
            )

        if instrument.product_class not in cap.product_classes:
            violations.append(
                f"{cap.broker.value} does not support product class {instrument.product_class.value} "
                f"(supported: {sorted(p.value for p in cap.product_classes)})"
            )

        if instrument.asset_class not in cap.asset_classes:
            violations.append(
                f"{cap.broker.value} does not support asset class {instrument.asset_class.value}"
            )

        if instrument.ref_for(cap.broker) is None:
            violations.append(
                f"{cap.broker.value} has no broker-native identifier mapping for {instrument.canonical_symbol}"
            )

        # 2. Account type check
        effective_account_type = intent.account_type or cap.default_account_type
        if effective_account_type not in cap.account_types:
            violations.append(
                f"{cap.broker.value} does not support account_type {effective_account_type.value} "
                f"(supported: {sorted(a.value for a in cap.account_types)})"
            )

        # 3. Order type & required price fields
        if intent.order_type not in cap.order_types:
            violations.append(
                f"{cap.broker.value} does not support order_type {intent.order_type.value} "
                f"(supported: {sorted(o.value for o in cap.order_types)})"
            )

        if intent.order_type in (OrderType.LIMIT, OrderType.STOP_LIMIT) and intent.limit_price is None:
            violations.append(f"order_type {intent.order_type.value} requires limit_price")

        if (
            intent.order_type in (OrderType.STOP, OrderType.STOP_LIMIT, OrderType.MARKET_IF_TOUCHED)
            and intent.stop_price is None
        ):
            violations.append(f"order_type {intent.order_type.value} requires stop_price")

        # 4. Time-in-force
        if intent.time_in_force not in cap.time_in_force:
            violations.append(
                f"{cap.broker.value} does not support time_in_force {intent.time_in_force.value} "
                f"(supported: {sorted(t.value for t in cap.time_in_force)})"
            )

        # 5. Fractional quantity
        qty_obj = Quantity(intent.quantity)
        if qty_obj.is_fractional and not cap.supports_fractional_quantity:
            violations.append(
                f"{cap.broker.value} does not support fractional quantity ({intent.quantity})"
            )

        # 6. Short selling (and cash/ISA restriction)
        if intent.short_sale:
            if not cap.supports_short_selling:
                violations.append(f"{cap.broker.value} does not support short selling")
            elif effective_account_type in (AccountType.CASH, AccountType.ISA):
                violations.append(
                    f"Short selling is not permitted on {effective_account_type.value} account at {cap.broker.value}"
                )

        # 7. Guaranteed stops
        if intent.guaranteed_stop and not cap.supports_guaranteed_stop:
            violations.append(f"{cap.broker.value} does not support guaranteed stops")

        if violations:
            raise CapabilityNotSupportedError(
                "; ".join(violations),
                details={
                    "broker": cap.broker.value,
                    "canonical_symbol": instrument.canonical_symbol,
                    "product_class": instrument.product_class.value,
                    "violations": violations,
                },
            )
        return cap
