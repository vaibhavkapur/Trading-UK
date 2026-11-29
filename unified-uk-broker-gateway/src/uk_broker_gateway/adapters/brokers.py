"""Five concrete UK broker fixture adapters preserving distinct broker-native semantics."""

from __future__ import annotations

from decimal import Decimal
from typing import Dict, Tuple

from ..clock import Clock
from ..domain.capabilities import CapabilityRegistry
from ..domain.models import AccountSnapshot, BrokerId, Instrument, OrderSide, ProductClass
from ..domain.money import CurrencyCode, FxRateTable, quantize_currency
from ..fixtures_loader import LoadedFixtures
from .fixture_base import BaseFixtureBrokerAdapter


class IBKRFixtureAdapter(BaseFixtureBrokerAdapter):
    """Interactive Brokers UK fixture adapter (LSE GBX->GBP cash equities + IDEALPRO FX)."""

    broker_id = BrokerId.IBKR
    order_id_prefix = "IBKR-PERM"
    exec_id_prefix = "IBKR-EX"

    def compute_fees(
        self,
        *,
        instrument: Instrument,
        side: OrderSide,
        gross_settlement: Decimal,
        guaranteed_stop: bool,
    ) -> Tuple[Decimal, Decimal, Decimal, Decimal]:
        settle = instrument.settlement_currency
        if instrument.product_class is ProductClass.CASH_EQUITY:
            # 0.05% tiered commission, minimum £3.00
            comm = max(Decimal("3.00"), quantize_currency(gross_settlement * Decimal("0.0005"), settle))
            sdrt = (
                quantize_currency(gross_settlement * Decimal("0.005"), settle)
                if (side is OrderSide.BUY and instrument.uk_stamp_duty_applicable)
                else Decimal("0.00")
            )
            return (comm, sdrt, Decimal("0.00"), Decimal("0.00"))
        # FX IDEALPRO commission (0.2 bps min £1.60)
        comm = max(Decimal("1.60"), quantize_currency(gross_settlement * Decimal("0.00002"), settle))
        return (comm, Decimal("0.00"), Decimal("0.00"), Decimal("0.00"))


class Trading212FixtureAdapter(BaseFixtureBrokerAdapter):
    """Trading 212 UK Invest/ISA fixture adapter (zero commission, fractional shares, no shorting/CFDs)."""

    broker_id = BrokerId.TRADING212
    order_id_prefix = "T212-ORD"
    exec_id_prefix = "T212-FILL"

    def compute_fees(
        self,
        *,
        instrument: Instrument,
        side: OrderSide,
        gross_settlement: Decimal,
        guaranteed_stop: bool,
    ) -> Tuple[Decimal, Decimal, Decimal, Decimal]:
        settle = instrument.settlement_currency
        sdrt = (
            quantize_currency(gross_settlement * Decimal("0.005"), settle)
            if (side is OrderSide.BUY and instrument.uk_stamp_duty_applicable)
            else Decimal("0.00")
        )
        fx_fee = (
            quantize_currency(gross_settlement * Decimal("0.0015"), settle)
            if settle != CurrencyCode.GBP
            else Decimal("0.00")
        )
        return (Decimal("0.00"), sdrt, fx_fee, Decimal("0.00"))


class IGFixtureAdapter(BaseFixtureBrokerAdapter):
    """IG Markets UK CFD fixture adapter (epic/dealId, leverage margin, guaranteed stops, no SDRT)."""

    broker_id = BrokerId.IG
    order_id_prefix = "IG-DEAL"
    exec_id_prefix = "IG-CONF"
    spread_bps_adjustment = Decimal("2")

    def compute_fees(
        self,
        *,
        instrument: Instrument,
        side: OrderSide,
        gross_settlement: Decimal,
        guaranteed_stop: bool,
    ) -> Tuple[Decimal, Decimal, Decimal, Decimal]:
        settle = instrument.settlement_currency
        # Share CFDs carry 0.10% min £10 commission; Index CFDs are spread-only
        comm = (
            max(Decimal("10.00"), quantize_currency(gross_settlement * Decimal("0.0010"), settle))
            if instrument.canonical_symbol.startswith("SHEL")
            else Decimal("0.00")
        )
        # Guaranteed stop premium modelled as 0.05% notional when requested
        financing_or_gstop = (
            quantize_currency(gross_settlement * Decimal("0.0005"), settle)
            if guaranteed_stop
            else Decimal("0.00")
        )
        return (comm, Decimal("0.00"), Decimal("0.00"), financing_or_gstop)


class SaxoFixtureAdapter(BaseFixtureBrokerAdapter):
    """Saxo Markets UK multi-asset fixture adapter (Uic+AssetType, cash equities + CFDs + FX)."""

    broker_id = BrokerId.SAXO
    order_id_prefix = "SAXO-ORD"
    exec_id_prefix = "SAXO-ACT"

    def compute_fees(
        self,
        *,
        instrument: Instrument,
        side: OrderSide,
        gross_settlement: Decimal,
        guaranteed_stop: bool,
    ) -> Tuple[Decimal, Decimal, Decimal, Decimal]:
        settle = instrument.settlement_currency
        if instrument.product_class is ProductClass.CASH_EQUITY:
            comm = max(Decimal("3.00"), quantize_currency(gross_settlement * Decimal("0.0008"), settle))
            sdrt = (
                quantize_currency(gross_settlement * Decimal("0.005"), settle)
                if (side is OrderSide.BUY and instrument.uk_stamp_duty_applicable)
                else Decimal("0.00")
            )
            return (comm, sdrt, Decimal("0.00"), Decimal("0.00"))
        if instrument.product_class is ProductClass.CFD:
            comm = max(Decimal("5.00"), quantize_currency(gross_settlement * Decimal("0.0008"), settle))
            return (comm, Decimal("0.00"), Decimal("0.00"), Decimal("0.00"))
        # FX spot spread-based
        return (Decimal("0.00"), Decimal("0.00"), Decimal("0.00"), Decimal("0.00"))


class OandaFixtureAdapter(BaseFixtureBrokerAdapter):
    """OANDA v20 practice fixture adapter (margin FX spot only, spread-based, no equities/CFDs)."""

    broker_id = BrokerId.OANDA
    order_id_prefix = "OANDA-TX"
    exec_id_prefix = "OANDA-FILL"
    spread_bps_adjustment = Decimal("1")

    def compute_fees(
        self,
        *,
        instrument: Instrument,
        side: OrderSide,
        gross_settlement: Decimal,
        guaranteed_stop: bool,
    ) -> Tuple[Decimal, Decimal, Decimal, Decimal]:
        # Spread-only execution; no commission or SDRT
        return (Decimal("0.00"), Decimal("0.00"), Decimal("0.00"), Decimal("0.00"))


def build_default_fixture_adapters(
    *,
    fixtures: LoadedFixtures,
    capabilities: CapabilityRegistry,
    clock: Clock,
    credential_ttls: Dict[BrokerId, int] | None = None,
) -> Dict[BrokerId, BaseFixtureBrokerAdapter]:
    """Instantiate all five UK broker fixture adapters from loaded local fixtures."""
    ttls = credential_ttls or {}
    adapter_classes = {
        BrokerId.IBKR: IBKRFixtureAdapter,
        BrokerId.TRADING212: Trading212FixtureAdapter,
        BrokerId.IG: IGFixtureAdapter,
        BrokerId.SAXO: SaxoFixtureAdapter,
        BrokerId.OANDA: OandaFixtureAdapter,
    }
    adapters: Dict[BrokerId, BaseFixtureBrokerAdapter] = {}
    for broker_id, cls in adapter_classes.items():
        account: AccountSnapshot = fixtures.accounts[broker_id]
        adapters[broker_id] = cls(
            capability=capabilities.get(broker_id),
            account=account,
            instruments=fixtures.instruments,
            quote_templates=fixtures.quote_templates,
            fx_rates=fixtures.fx_rates,
            clock=clock,
            credential_ttl_seconds=ttls.get(broker_id, 3600),
        )
    return adapters
