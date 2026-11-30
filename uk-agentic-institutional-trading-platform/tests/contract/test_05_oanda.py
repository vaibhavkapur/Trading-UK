"""Contract tests for project 5 (oanda-forex-trading-engine) via OandaBrokerAdapter."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from decimal import Decimal

import pytest
from oanda_engine.transport import FixtureTransport

from tests.helpers import CLOCK, make_instrument, make_order, make_quote
from uk_trading.domain.errors import (
    CapabilityUnsupported,
    IntegrationFailure,
    IntegrationTimeout,
    PolicyDenied,
    StaleData,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash
from uk_trading.domain.models import AssetClass, IntegrationStatus, OrderType, Side
from uk_trading.integrations.brokers.oanda import OandaBrokerAdapter

pytestmark = pytest.mark.sibling

D = Decimal


def gbpusd(**overrides):
    base = {
        "instrument_id": "FX-GBPUSD", "symbol": "GBP/USD", "name": "GBP/USD spot (synthetic)", "asset_class": AssetClass.FX,
        "venue_ids": {"oanda": "GBP_USD"}, "quote_unit": "USD", "settlement_currency": "USD", "tick_size": D("0.00001"),
        "lot_size": D("1"),
    }
    base.update(overrides)
    return make_instrument(**base)


def eurgbp():
    return gbpusd(instrument_id="FX-EURGBP", symbol="EUR/GBP", name="EUR/GBP spot (synthetic)",
                  venue_ids={"oanda": "EUR_GBP"}, quote_unit="EUR/GBP", settlement_currency="GBP")


def market(instrument, quantity, **kwargs):
    kwargs.setdefault("order_type", OrderType.MARKET)
    return make_order(instrument, broker_id="oanda", venue_id="OANDA-OTC", quantity=quantity, **kwargs)


@pytest.fixture()
def adapter(registry) -> OandaBrokerAdapter:
    return registry.get(5)


def test_registry_resolves_adapter_and_capabilities(registry, adapter):
    assert registry.adapter_class(5) is OandaBrokerAdapter
    caps = adapter.capabilities()
    assert caps.asset_classes == [AssetClass.FX] and caps.order_types == [OrderType.MARKET]
    assert "GBP_USD" in caps.constraints["instruments"] and "EUR_GBP" in caps.constraints["instruments"]
    assert caps.constraints["home_currency"] == "GBP"
    assert any(item.startswith("order_type:LIMIT") for item in caps.unsupported)


def test_fx_fills_use_pair_direction_and_signed_units(adapter):
    pair = gbpusd()
    quote = make_quote(pair, "1.27450", "1.27470")
    sell = market(pair, "50000", side=Side.SELL)
    new, fill = adapter.execute_paper_order(sell, pair, quote, clock=CLOCK)
    assert (new.sequence, new.exec_type, fill.sequence, fill.exec_type) == (1, "NEW", 2, "FILL")
    assert fill.last_price == D("1.27450")  # selling GBP hits the bid, USD per GBP
    assert fill.last_quantity == D("50000") and fill.cumulative_quantity == D("50000") and fill.leaves_quantity == 0
    assert fill.fee_amount == 0 and fill.quote_unit == "USD" and fill.executed_at == CLOCK
    status = adapter.order_status(sell, [new, fill, fill])
    assert status["native_status"] == "FILLED" and status["signed_units"] == D("-50000")
    assert status["average_price"] == D("1.27450")
    assert adapter.order_status(sell, [new])["native_status"] == "PENDING"

    buy = market(pair, "50000", suffix="b")
    assert adapter.execute_paper_order(buy, pair, quote, clock=CLOCK)[-1].last_price == D("1.27470")
    assert adapter.order_status(buy, adapter.execute_paper_order(buy, pair, quote, clock=CLOCK))["signed_units"] == D("50000")

    cross = eurgbp()
    cross_fill = adapter.execute_paper_order(market(cross, "20000"), cross, make_quote(cross, "0.8485", "0.8487"),
                                             clock=CLOCK)[-1]
    assert cross_fill.last_price == D("0.8487") and cross_fill.settlement_currency == "GBP"


def test_transaction_stream_reconciliation_known_answer(adapter):
    pair = gbpusd()
    quote = make_quote(pair, "1.27450", "1.27470")
    order = market(pair, "50000", side=Side.SELL)
    result = adapter.reconcile_transactions(order, pair, quote, clock=CLOCK)

    assert result["instrument"] == "GBP_USD" and result["signed_units"] == D("-50000")
    assert result["outage_attempt"] == {"status": "REJECTED", "rejection_code": "STREAM_RECONCILIATION_REQUIRED"}
    recon = result["reconciliation"]
    # The fixture account starts at lastTransactionID 100; order + fill are transactions 101 and 102.
    assert (recon["previous_transaction_id"], recon["new_transaction_id"]) == ("100", "102")
    assert (recon["fetched_count"], recon["applied_count"], recon["duplicate_count"]) == (2, 2, 0)
    assert recon["in_sync"] is True and recon["balance_diff"] == 0 and recon["discrepancies"] == []
    assert recon["snapshot_balance"] == recon["ledger_balance"] == D("50000")
    assert result["stream_replay"] == {"applied": 0, "duplicates": 2}  # re-delivered fill never double counts
    assert result["retry"] == {"status": "ALREADY_FILLED", "reconciled_existing": True, "transaction_id": "102"}
    assert result["position_units"] == D("-50000")
    assert result["reports"] == adapter.execute_paper_order(order, pair, quote, clock=CLOCK)
    assert set(result["fixture_sha256"]) == {"instruments.json", "account_snapshot.json"}


def test_unsupported_and_invalid_inputs(adapter):
    pair = gbpusd()
    quote = make_quote(pair, "1.27450", "1.27470")
    with pytest.raises(CapabilityUnsupported, match="LIMIT"):
        adapter.execute_paper_order(market(pair, "1000", order_type=OrderType.LIMIT, limit_price="1.27"), pair, quote,
                                    clock=CLOCK)
    with pytest.raises(CapabilityUnsupported, match="partial"):
        adapter.execute_paper_order(market(pair, "1000"), pair, quote, clock=CLOCK, fill_schedule=[D("400")])
    equity = make_instrument(venue_ids={"oanda": "GBP_USD"})
    with pytest.raises(CapabilityUnsupported):
        adapter.execute_paper_order(market(equity, "10"), equity, make_quote(equity, "70", "71"), clock=CLOCK)
    inverted = gbpusd(symbol="USD/GBP", venue_ids={"oanda": "USD_GBP"}, quote_unit="GBP", settlement_currency="GBP")
    with pytest.raises(CapabilityUnsupported, match="catalogue"):
        adapter.execute_paper_order(market(inverted, "1000"), inverted, make_quote(inverted, "0.78", "0.79"),
                                    clock=CLOCK)
    mismatched = gbpusd(symbol="USD/GBP", quote_unit="GBP", settlement_currency="GBP")
    with pytest.raises(ValidationFailure, match="pair direction mismatch"):
        adapter.execute_paper_order(market(mismatched, "1000"), mismatched, make_quote(mismatched, "0.78", "0.79"),
                                    clock=CLOCK)
    with pytest.raises(CapabilityUnsupported, match="no product mapping"):
        adapter.execute_paper_order(market(pair, "1000"), gbpusd(venue_ids={}), quote, clock=CLOCK)

    with pytest.raises(ValidationFailure) as fractional:
        adapter.execute_paper_order(market(pair, "10.5"), pair, quote, clock=CLOCK)
    assert fractional.value.details["reason_code"] == "INVALID_UNITS"
    with pytest.raises(PolicyDenied) as exposure:  # GBP 150,000 > sibling GBP 100,000 instrument limit
        adapter.execute_paper_order(market(pair, "150000"), pair, quote, clock=CLOCK)
    assert exposure.value.details["reason_code"] == "INSTRUMENT_EXPOSURE_LIMIT"
    with pytest.raises(PolicyDenied) as units:
        adapter.execute_paper_order(market(pair, "250000"), pair, quote, clock=CLOCK)
    assert units.value.details["reason_code"] == "MAX_ORDER_UNITS_EXCEEDED"
    stale = make_quote(pair, "1.27450", "1.27470", as_of=CLOCK - timedelta(minutes=10))
    with pytest.raises(StaleData) as old:
        adapter.execute_paper_order(market(pair, "1000"), pair, stale, clock=CLOCK)
    assert old.value.details["reason_code"] == "STALE_QUOTE"


def test_timeout_and_sibling_failure_are_typed(adapter, monkeypatch):
    pair = gbpusd()
    quote = make_quote(pair, "1.27450", "1.27470")
    order = market(pair, "1000")

    async def hang(self, intent, *, now=None):
        await asyncio.sleep(5)

    monkeypatch.setattr(OandaBrokerAdapter, "CALL_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(FixtureTransport, "create_order", hang)
    with pytest.raises(IntegrationTimeout) as timeout:
        adapter.execute_paper_order(order, pair, quote, clock=CLOCK)
    assert timeout.value.code == "INTEGRATION_TIMEOUT"

    async def malformed(self, intent, *, now=None):
        return {"orderFillTransaction": {"id": "not-a-transaction"}}

    monkeypatch.setattr(OandaBrokerAdapter, "CALL_TIMEOUT_SECONDS", 20.0)
    monkeypatch.setattr(FixtureTransport, "create_order", malformed)
    with pytest.raises(IntegrationFailure):
        adapter.execute_paper_order(order, pair, quote, clock=CLOCK)


def test_determinism_and_self_check(adapter):
    pair = gbpusd()
    quote = make_quote(pair, "1.27450", "1.27470")
    order = market(pair, "50000", side=Side.SELL)
    assert canonical_hash(adapter.reconcile_transactions(order, pair, quote, clock=CLOCK)) == canonical_hash(
        adapter.reconcile_transactions(order, pair, quote, clock=CLOCK)
    )
    evidence = adapter.self_check()
    assert evidence.status == IntegrationStatus.FIXTURE_VERIFIED
    assert evidence.output_sha256 == adapter.self_check().output_sha256
    assert evidence.summary["fill_price"] == "1.27400" and evidence.summary["position_units"] == "-25000"
    assert evidence.summary["retry_status"] == "ALREADY_FILLED"
