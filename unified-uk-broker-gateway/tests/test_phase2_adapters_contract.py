"""Phase 2 contract test suite verifying all five UK broker fixture adapters."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import unittest

from uk_broker_gateway.adapters import build_default_fixture_adapters
from uk_broker_gateway.clock import ManualClock
from uk_broker_gateway.domain import (
    AccountType,
    BrokerId,
    CanonicalOrder,
    CapabilityRegistry,
    CredentialStaleError,
    OrderSide,
    OrderState,
    OrderType,
    ProductClass,
    TimeInForce,
)
from uk_broker_gateway.fixtures_loader import load_fixtures
from uk_broker_gateway.ports import FaultType


class TestPhase2BrokerAdapterContracts(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = ManualClock(datetime(2026, 11, 28, 10, 0, 0, tzinfo=timezone.utc))
        self.fixtures_dir = Path(__file__).resolve().parents[1] / "fixtures"
        self.fixtures = load_fixtures(self.fixtures_dir, self.clock)
        self.caps = CapabilityRegistry()
        self.adapters = build_default_fixture_adapters(
            fixtures=self.fixtures,
            capabilities=self.caps,
            clock=self.clock,
        )

    def _sample_symbol_for(self, broker: BrokerId) -> str:
        return {
            BrokerId.IBKR: "SHEL.L",
            BrokerId.TRADING212: "SHEL.L",
            BrokerId.IG: "UK100.CFD",
            BrokerId.SAXO: "SHEL.L",
            BrokerId.OANDA: "GBP_USD",
        }[broker]

    def test_all_five_adapters_conform_to_contract(self) -> None:
        self.assertEqual(len(self.adapters), 5)
        for broker_id, adapter in self.adapters.items():
            with self.subTest(broker=broker_id.value):
                cap = adapter.capability()
                self.assertEqual(cap.broker, broker_id)
                cred = adapter.credential_status()
                self.assertTrue(cred.is_valid(self.clock.now_utc()))

                sym = self._sample_symbol_for(broker_id)
                inst = self.fixtures.instruments[sym]
                ref = inst.ref_for(broker_id)
                self.assertIsNotNone(ref)
                assert ref is not None

                quote = adapter.get_quote(inst)
                self.assertEqual(quote.broker, broker_id)
                self.assertTrue(quote.entitled)
                self.assertGreater(quote.ask, Decimal("0"))

                now = self.clock.now_utc()
                order = CanonicalOrder(
                    order_id=f"CONTRACT-{broker_id.value}-1",
                    client_id="contract-suite",
                    idempotency_key=f"k-{broker_id.value}-1",
                    correlation_id="CORR-CONTRACT",
                    config_version="1.0",
                    broker=broker_id,
                    account_id=cred.account_id,
                    account_type=cap.default_account_type,
                    canonical_symbol=inst.canonical_symbol,
                    broker_native_instrument_id=ref.native_id,
                    product_class=inst.product_class,
                    asset_class=inst.asset_class,
                    side=OrderSide.BUY,
                    quantity=Decimal("10") if inst.product_class != ProductClass.FX else Decimal("1000"),
                    order_type=OrderType.MARKET,
                    time_in_force=TimeInForce.FOK if broker_id is BrokerId.OANDA else TimeInForce.DAY,
                    quote_currency=inst.quote_currency,
                    settlement_currency=inst.settlement_currency,
                    state=OrderState.OUTBOX_PENDING,
                    created_at_utc=now,
                    updated_at_utc=now,
                )
                res = adapter.submit_order(order, inst, quote)
                self.assertEqual(res.broker, broker_id)
                self.assertEqual(res.state, OrderState.FILLED)
                self.assertEqual(len(res.fills), 1)
                self.assertTrue(res.broker_order_id)

                # Broker order lookup, fills, positions, and account snapshot all reflect the trade
                view = adapter.fetch_order_by_client_id(order.order_id)
                self.assertIsNotNone(view)
                assert view is not None
                self.assertEqual(view.broker_order_id, res.broker_order_id)
                self.assertEqual(len(adapter.fetch_fills(order.order_id)), 1)
                self.assertEqual(len(adapter.fetch_positions()), 1)
                acct = adapter.fetch_account_snapshot()
                self.assertEqual(acct.broker, broker_id)

    def test_distinct_uk_fee_and_margin_semantics(self) -> None:
        # IBKR UK Cash Equity: commission + 0.5% SDRT, zero margin_used
        ibkr = self.adapters[BrokerId.IBKR]
        shel = self.fixtures.instruments["SHEL.L"]
        q_ibkr = ibkr.get_quote(shel)
        now = self.clock.now_utc()
        o_ibkr = CanonicalOrder(
            order_id="FEE-IBKR-1",
            client_id="c",
            idempotency_key="k1",
            correlation_id="c1",
            config_version="1",
            broker=BrokerId.IBKR,
            account_id="DU-IBKR-001",
            account_type=AccountType.MARGIN,
            canonical_symbol="SHEL.L",
            broker_native_instrument_id="26559801",
            product_class=ProductClass.CASH_EQUITY,
            asset_class=shel.asset_class,
            side=OrderSide.BUY,
            quantity=Decimal("100"),
            order_type=OrderType.MARKET,
            time_in_force=TimeInForce.DAY,
            quote_currency=shel.quote_currency,
            settlement_currency=shel.settlement_currency,
            state=OrderState.OUTBOX_PENDING,
            created_at_utc=now,
            updated_at_utc=now,
        )
        r_ibkr = ibkr.submit_order(o_ibkr, shel, q_ibkr)
        self.assertEqual(r_ibkr.fills[0].commission, Decimal("3.00"))
        self.assertEqual(r_ibkr.fills[0].stamp_duty, Decimal("13.25"))  # 0.5% of £2650.00
        self.assertEqual(ibkr.fetch_account_snapshot().margin_used_gbp, Decimal("0.00"))

        # Trading 212 UK Cash Equity: 0% commission + 0.5% SDRT
        t212 = self.adapters[BrokerId.TRADING212]
        q_t212 = t212.get_quote(shel)
        o_t212 = CanonicalOrder(
            order_id="FEE-T212-1",
            client_id="c",
            idempotency_key="k2",
            correlation_id="c2",
            config_version="1",
            broker=BrokerId.TRADING212,
            account_id="T212-ISA-001",
            account_type=AccountType.ISA,
            canonical_symbol="SHEL.L",
            broker_native_instrument_id="SHELl_EQ",
            product_class=ProductClass.CASH_EQUITY,
            asset_class=shel.asset_class,
            side=OrderSide.BUY,
            quantity=Decimal("100"),
            order_type=OrderType.MARKET,
            time_in_force=TimeInForce.DAY,
            quote_currency=shel.quote_currency,
            settlement_currency=shel.settlement_currency,
            state=OrderState.OUTBOX_PENDING,
            created_at_utc=now,
            updated_at_utc=now,
        )
        r_t212 = t212.submit_order(o_t212, shel, q_t212)
        self.assertEqual(r_t212.fills[0].commission, Decimal("0.00"))
        self.assertEqual(r_t212.fills[0].stamp_duty, Decimal("13.25"))

        # IG Share CFD: NO UK SDRT, margin required (> 0), guaranteed stop fee when enabled
        ig = self.adapters[BrokerId.IG]
        shel_cfd = self.fixtures.instruments["SHEL.CFD"]
        q_ig = ig.get_quote(shel_cfd)
        o_ig = CanonicalOrder(
            order_id="FEE-IG-1",
            client_id="c",
            idempotency_key="k3",
            correlation_id="c3",
            config_version="1",
            broker=BrokerId.IG,
            account_id="IG-CFD-001",
            account_type=AccountType.CFD,
            canonical_symbol="SHEL.CFD",
            broker_native_instrument_id="KA.D.SHEL.DAILY.IP",
            product_class=ProductClass.CFD,
            asset_class=shel_cfd.asset_class,
            side=OrderSide.BUY,
            quantity=Decimal("100"),
            order_type=OrderType.MARKET,
            time_in_force=TimeInForce.DAY,
            quote_currency=shel_cfd.quote_currency,
            settlement_currency=shel_cfd.settlement_currency,
            guaranteed_stop=True,
            state=OrderState.OUTBOX_PENDING,
            created_at_utc=now,
            updated_at_utc=now,
        )
        r_ig = ig.submit_order(o_ig, shel_cfd, q_ig)
        self.assertEqual(r_ig.fills[0].stamp_duty, Decimal("0.00"))
        self.assertGreater(r_ig.fills[0].financing_fee, Decimal("0.00"))
        self.assertGreater(ig.fetch_account_snapshot().margin_used_gbp, Decimal("0.00"))

    def test_stale_credential_fault_blocks_adapter_calls(self) -> None:
        saxo = self.adapters[BrokerId.SAXO]
        saxo.inject_fault(FaultType.STALE_CREDENTIAL)
        with self.assertRaises(CredentialStaleError):
            saxo.get_quote(self.fixtures.instruments["SHEL.L"])
        saxo.clear_faults()
        self.assertTrue(saxo.credential_status().is_valid(self.clock.now_utc()))


if __name__ == "__main__":
    unittest.main()
