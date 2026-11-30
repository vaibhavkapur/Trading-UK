"""Contract tests for project 2 (trading-212-trading-engine) via Trading212BrokerAdapter."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from tests.helpers import CLOCK, make_instrument, make_order, make_quote
from uk_trading.domain.errors import (
    CapabilityUnsupported,
    IntegrationTimeout,
    PolicyDenied,
    StaleData,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash
from uk_trading.domain.models import AssetClass, IntegrationStatus, OrderType, Side
from uk_trading.integrations.brokers.trading212 import Trading212BrokerAdapter

pytestmark = pytest.mark.sibling

D = Decimal


def azn(**overrides):
    base = {
        "instrument_id": "EQ-AZN-XLON", "symbol": "AZN", "name": "AstraZeneca PLC (synthetic)",
        "venue_ids": {"XLON": "AZN.L", "trading212": "AZNl_EQ", "isin": "GB0009895292"}, "tick_size": D("2"),
    }
    base.update(overrides)
    return make_instrument(**base)


def vuag():
    return make_instrument(
        instrument_id="ETF-VUAG-XLON", symbol="VUAG", name="S&P 500 UCITS ETF (synthetic)",
        asset_class=AssetClass.ETF, venue_ids={"XLON": "VUAG.L", "trading212": "VUAGl_EQ", "isin": "IE00BFMXXD54"},
        quote_unit="GBP", tick_size=D("0.01"),
    )


def market(instrument, quantity, **kwargs):
    return make_order(instrument, broker_id="trading212", venue_id="XLON", quantity=quantity,
                      order_type=OrderType.MARKET, **kwargs)


@pytest.fixture()
def adapter(registry) -> Trading212BrokerAdapter:
    return registry.get(2)


def test_registry_resolves_adapter_and_capabilities(registry, adapter):
    assert registry.adapter_class(2) is Trading212BrokerAdapter
    caps = adapter.capabilities()
    assert caps.broker_id == "trading212"
    assert caps.asset_classes == [AssetClass.EQUITY, AssetClass.ETF]
    assert caps.supports_partial_fills is False and caps.supports_streaming is False
    assert "order_type:SHORT_SELL" in caps.unsupported
    assert any(item.startswith("STREAMING_QUOTES") for item in caps.unsupported)
    assert "stamp duty" in caps.constraints["equity"] and "no stamp duty" in caps.constraints["etf"]
    assert caps.constraints["rate_limit_portfolio"].startswith("1 request per 5s")


def test_share_order_polling_reconciliation_known_answer(adapter):
    instrument = azn()
    quote = make_quote(instrument, "10410", "10414")  # last = 10412 GBX
    order = market(instrument, "1500")
    result = adapter.polling_reconciliation(order, instrument, quote, clock=CLOCK)

    new, fill = result["reports"]
    assert (new.exec_type, fill.exec_type) == ("NEW", "FILL")
    assert fill.last_quantity == D("1500") and fill.last_price == D("10412") and fill.quote_unit == "GBX"
    gross = D("1500") * D("10412") / D("100")
    assert gross == D("156180")
    assert fill.fee_amount == gross * D("0.005") == D("780.90") and fill.fee_currency == "GBP"
    assert fill.leaves_quantity == 0 and fill.executed_at == CLOCK

    assert result["poll"]["polled_resources"] == ["cash", "portfolio", "orders"]
    assert result["poll"]["positions"] == [
        {"ticker": "AZNl_EQ", "quantity": D("1500"), "average_price": D("10412"), "current_price": D("10412")}
    ]
    assert result["poll"]["active_orders"] == []
    recon = result["reconciliation"]
    assert recon["is_reconciled"] is True and recon["discrepancies"] == []
    assert recon["reported_free"] == adapter.PAPER_CASH_GBP - gross - D("780.90") == D("9843039.10")
    assert recon["free_cash_diff"] == 0 and recon["invested_diff"] == 0 and recon["total_diff"] == 0
    assert recon["total_buy_costs"] == gross and recon["total_taxes_and_fees"] == D("780.90")
    assert result["rate_limit"]["waits"] == 0

    status = adapter.order_status(order, result["reports"])
    assert status["native_status"] == "FILLED" and status["cumulative_quantity"] == D("1500")
    assert adapter.order_status(order, result["reports"][:1])["native_status"] == "NEW"


def test_etf_order_pays_no_stamp_duty(adapter):
    instrument = vuag()
    quote = make_quote(instrument, "85.20", "85.30")  # last = 85.25 GBP
    result = adapter.polling_reconciliation(market(instrument, "40"), instrument, quote, clock=CLOCK)
    fill = result["reports"][-1]
    assert fill.last_price == D("85.25") and fill.quote_unit == "GBP" and fill.fee_amount == 0
    assert result["reconciliation"]["reported_free"] == adapter.PAPER_CASH_GBP - D("3410.00")
    assert result["reconciliation"]["is_reconciled"] is True


def test_rate_limited_polling_recovers_then_times_out(adapter):
    instrument = azn()
    quote = make_quote(instrument, "10410", "10414")
    order = market(instrument, "100")
    result = adapter.polling_reconciliation(order, instrument, quote, clock=CLOCK, rate_limited_polls=2)
    assert result["rate_limit"]["injected_429"] == 2 and result["rate_limit"]["waits"] == 2
    assert result["rate_limit"]["simulated_sleep_seconds"] == 2.0
    assert result["reconciliation"]["is_reconciled"] is True
    assert result["poll"]["captured_at"] == CLOCK + timedelta(seconds=2)

    with pytest.raises(IntegrationTimeout) as exhausted:
        adapter.polling_reconciliation(order, instrument, quote, clock=CLOCK, rate_limited_polls=5)
    assert exhausted.value.details["max_retries"] == 3 and "portfolio" in exhausted.value.details["errors"]
    with pytest.raises(ValidationFailure):
        adapter.polling_reconciliation(order, instrument, quote, clock=CLOCK, rate_limited_polls=-1)


def test_limit_order_rests_and_blocks_cash(adapter):
    instrument = azn()
    quote = make_quote(instrument, "10410", "10414")
    order = make_order(instrument, broker_id="trading212", venue_id="XLON", quantity="10", limit_price="10400")
    result = adapter.polling_reconciliation(order, instrument, quote, clock=CLOCK)
    assert [r.exec_type for r in result["reports"]] == ["NEW"]
    assert result["reports"][0].leaves_quantity == D("10")
    assert result["poll"]["active_orders"][0]["status"] == "NEW"
    assert result["reconciliation"]["blocked_cash"] == D("1040.00")  # 10 x 10400 GBX = GBP 1,040
    assert result["reconciliation"]["is_reconciled"] is True


def test_capability_constraints_are_explicit(adapter):
    instrument = azn()
    quote = make_quote(instrument, "10410", "10414")
    with pytest.raises(CapabilityUnsupported, match="partial fill"):
        adapter.execute_paper_order(market(instrument, "100"), instrument, quote, clock=CLOCK,
                                    fill_schedule=[D("40"), D("60")])
    sell = market(instrument, "10", side=Side.SELL)
    with pytest.raises(CapabilityUnsupported) as long_only:
        adapter.execute_paper_order(sell, instrument, quote, clock=CLOCK)
    assert long_only.value.details["reason_code"] == "LONG_ONLY"
    sold = adapter.execute_paper_order(sell, instrument, quote, clock=CLOCK, held_quantity=D("25"))
    assert [r.exec_type for r in sold] == ["NEW", "FILL"] and sold[-1].fee_amount == 0

    with pytest.raises(ValidationFailure, match="fractional"):
        adapter.execute_paper_order(market(instrument, "1.5"), instrument, quote, clock=CLOCK)
    fractional = azn(lot_size=D("0.001"))
    filled = adapter.execute_paper_order(market(fractional, "2.5"), fractional, quote, clock=CLOCK)
    assert filled[-1].last_quantity == D("2.5")

    fx = azn(instrument_id="FX-GBPUSD", asset_class=AssetClass.FX, quote_unit="USD", settlement_currency="USD")
    with pytest.raises(CapabilityUnsupported):
        adapter.execute_paper_order(market(fx, "10"), fx, make_quote(fx, "1.27", "1.28"), clock=CLOCK)
    with pytest.raises(CapabilityUnsupported, match="ticker"):
        adapter.execute_paper_order(market(instrument, "10"), azn(venue_ids={"XLON": "AZN.L"}), quote, clock=CLOCK)

    with pytest.raises(PolicyDenied) as denied:
        adapter.execute_paper_order(market(instrument, "100000"), instrument, quote, clock=CLOCK)
    assert denied.value.details["reason_code"] == "MAX_ORDER_NOTIONAL"
    stale = make_quote(instrument, "10410", "10414", as_of=CLOCK - timedelta(minutes=10))
    with pytest.raises(StaleData):
        adapter.execute_paper_order(market(instrument, "10"), instrument, stale, clock=CLOCK)


def test_determinism_and_self_check(adapter):
    instrument = azn()
    quote = make_quote(instrument, "10410", "10414")
    order = market(instrument, "1500")
    first = adapter.polling_reconciliation(order, instrument, quote, clock=CLOCK, rate_limited_polls=1)
    second = adapter.polling_reconciliation(order, instrument, quote, clock=CLOCK, rate_limited_polls=1)
    assert canonical_hash(first) == canonical_hash(second)
    assert canonical_hash(adapter.execute_paper_order(order, instrument, quote, clock=CLOCK)) == canonical_hash(
        first["reports"]
    )

    evidence = adapter.self_check()
    assert evidence.status == IntegrationStatus.FIXTURE_VERIFIED
    assert evidence.output_sha256 == adapter.self_check().output_sha256
    assert evidence.summary["share"]["fee_gbp"] == "57.75"  # 0.5% of 100 x 11550 GBX = GBP 11,550
    assert evidence.summary["etf"]["fee_gbp"] == "0"
    assert evidence.summary["share"]["is_reconciled"] and evidence.summary["etf"]["is_reconciled"]
