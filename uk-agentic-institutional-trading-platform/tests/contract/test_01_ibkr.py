"""Contract tests for project 1 (interactive-brokers-trading-engine) via IBKRBrokerAdapter."""

from __future__ import annotations

from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

import pytest
from ib_engine.simulator import LocalExchangeSimulator

from tests.helpers import CLOCK, make_instrument, make_order, make_quote
from uk_trading.domain.errors import (
    CapabilityUnsupported,
    IntegrationFailure,
    MissingMarketData,
    PolicyDenied,
    StaleData,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash
from uk_trading.domain.models import AssetClass, IntegrationStatus, OrderType, Side
from uk_trading.integrations.brokers.ibkr import IBKRBrokerAdapter

pytestmark = pytest.mark.sibling

D = Decimal
CENT = D("0.01")


def azn(**overrides):
    base = {
        "instrument_id": "EQ-AZN-XLON", "symbol": "AZN", "name": "AstraZeneca PLC (synthetic)",
        "venue_ids": {"XLON": "AZN.L", "ibkr": "26559802"}, "tick_size": D("2"),
    }
    base.update(overrides)
    return make_instrument(**base)


def expected_fees(quantity: str, price_gbx: str, *, stamp: bool = True):
    """Independent arithmetic: GBX -> GBP, 5 bps commission (min GBP 3), 0.5% SDRT on buys."""
    gross = (D(quantity) * D(price_gbx) / D("100")).quantize(CENT, rounding=ROUND_HALF_UP)
    commission = max(D("3.00"), (gross * D("0.0005")).quantize(CENT, rounding=ROUND_HALF_UP))
    duty = (gross * D("0.005")).quantize(CENT, rounding=ROUND_HALF_UP) if stamp else D("0.00")
    return gross, commission, duty


@pytest.fixture()
def adapter(registry) -> IBKRBrokerAdapter:
    return registry.get(1)


def test_registry_resolves_adapter(registry, adapter):
    assert registry.adapter_class(1) is IBKRBrokerAdapter
    assert isinstance(adapter, IBKRBrokerAdapter)
    assert adapter.describe().status == IntegrationStatus.FIXTURE_VERIFIED
    caps = adapter.capabilities()
    assert caps.broker_id == "ibkr" and caps.supports_partial_fills
    assert caps.asset_classes == [AssetClass.EQUITY, AssetClass.ETF]
    assert any(item.startswith("asset_class:FX") for item in caps.unsupported)


def test_gbx_quote_to_gbp_cash_fill_known_answer(adapter):
    instrument = azn()
    quote = make_quote(instrument, "10410", "10412")
    order = make_order(instrument, broker_id="ibkr", venue_id="XLON", quantity="1000", limit_price="10412")
    result = adapter.settle_paper_order(order, instrument, quote, clock=CLOCK)

    gross, commission, duty = expected_fees("1000", "10412")
    assert (gross, commission, duty) == (D("104120.00"), D("52.06"), D("520.60"))
    fill = result["fills"][0]
    assert fill["price_quote"] == D("10412") and fill["quote_unit"] == "GBX"
    assert fill["price_settlement"] == D("104.12")
    assert fill["gross_settlement"] == gross
    assert fill["commission"] == commission and fill["stamp_duty"] == duty
    assert fill["net_cash"] == -(gross + commission + duty) == D("-104692.66")
    assert result["cash"]["opening"] == adapter.PAPER_CASH_GBP
    assert result["cash"]["closing"] == adapter.PAPER_CASH_GBP - D("104692.66") == D("9895307.34")
    assert result["cash"]["broker_closing"] == result["cash"]["closing"]
    assert result["position"] == {"quantity": D("1000"), "average_cost_settlement": D("104.12")}
    assert result["reconciliation"]["matched"] is True and result["reconciliation"]["discrepancy_count"] == 0

    new, filled = result["reports"]
    assert (new.sequence, new.exec_type, new.leaves_quantity) == (1, "NEW", D("1000"))
    assert (filled.sequence, filled.exec_type) == (2, "FILL")
    assert filled.last_price == D("10412") and filled.quote_unit == "GBX"
    assert filled.fee_amount == commission + duty and filled.fee_currency == "GBP"
    assert filled.source.startswith("interactive-brokers-trading-engine:")


def test_golden_path_partial_then_complete(adapter):
    instrument = azn()
    quote = make_quote(instrument, "10410", "10412")
    order = make_order(instrument, broker_id="ibkr", venue_id="XLON", quantity="1500", limit_price="10412")
    reports = adapter.execute_paper_order(order, instrument, quote, clock=CLOCK, fill_schedule=[D("600"), D("900")])

    assert [r.exec_type for r in reports] == ["NEW", "PARTIAL_FILL", "FILL"]
    assert [r.sequence for r in reports] == [1, 2, 3]
    assert [r.cumulative_quantity for r in reports] == [D("0"), D("600"), D("1500")]
    assert [r.leaves_quantity for r in reports] == [D("1500"), D("900"), D("0")]
    assert [r.executed_at for r in reports] == [CLOCK, CLOCK + timedelta(seconds=1), CLOCK + timedelta(seconds=2)]
    for report, quantity in zip(reports[1:], ("600", "900")):
        _, commission, duty = expected_fees(quantity, "10412")
        assert report.fee_amount == commission + duty
    assert [r.fee_amount for r in reports[1:]] == [D("343.60"), D("515.39")]
    assert [r.exec_id for r in reports] == [adapter.exec_id(order, n) for n in (1, 2, 3)]
    assert len({r.exec_id for r in reports}) == 3

    status = adapter.order_status(order, reports)
    assert status["native_status"] == "FILLED"
    assert status["cumulative_quantity"] == D("1500") and status["average_price"] == D("10412")
    replayed = adapter.order_status(order, reports + [reports[1]])
    assert replayed["cumulative_quantity"] == D("1500") and replayed["duplicate_executions_suppressed"] == 1
    assert adapter.order_status(order, reports[:2])["native_status"] == "PARTIALLY_FILLED"
    assert adapter.order_status(order, [])["native_status"] == "PENDING_SUBMIT"


def test_short_schedule_leaves_order_partially_filled(adapter):
    instrument = azn()
    quote = make_quote(instrument, "10410", "10412")
    order = make_order(instrument, broker_id="ibkr", venue_id="XLON", quantity="1500", limit_price="10412")
    reports = adapter.execute_paper_order(order, instrument, quote, clock=CLOCK, fill_schedule=[D("500")])
    assert [r.exec_type for r in reports] == ["NEW", "PARTIAL_FILL"]
    assert reports[-1].leaves_quantity == D("1000")


def test_sell_fills_at_bid_and_etf_pays_no_stamp_duty(adapter):
    instrument = azn()
    quote = make_quote(instrument, "10410", "10412")
    sell = make_order(instrument, broker_id="ibkr", venue_id="XLON", quantity="10", side=Side.SELL,
                      order_type=OrderType.MARKET)
    fill = adapter.execute_paper_order(sell, instrument, quote, clock=CLOCK)[-1]
    assert fill.last_price == D("10410") and fill.fee_amount == D("3.00")  # minimum commission, no SDRT on sells

    etf = azn(instrument_id="ETF-ISF-XLON", symbol="ISF", asset_class=AssetClass.ETF,
              venue_ids={"XLON": "ISF.L", "ibkr": "99000001"}, tick_size=D("0.1"))
    etf_quote = make_quote(etf, "815.0", "815.2")
    buy = make_order(etf, broker_id="ibkr", venue_id="XLON", quantity="20000", order_type=OrderType.MARKET)
    etf_fill = adapter.execute_paper_order(buy, etf, etf_quote, clock=CLOCK)[-1]
    gross, commission, _ = expected_fees("20000", "815.2", stamp=False)
    assert gross == D("163040.00") and etf_fill.fee_amount == commission == D("81.52")


def test_non_marketable_limit_only_acknowledges(adapter):
    instrument = azn()
    quote = make_quote(instrument, "10410", "10412")
    order = make_order(instrument, broker_id="ibkr", venue_id="XLON", quantity="10", limit_price="10400")
    reports = adapter.execute_paper_order(order, instrument, quote, clock=CLOCK)
    assert [r.exec_type for r in reports] == ["NEW"] and reports[0].leaves_quantity == D("10")


def test_unsupported_and_invalid_inputs(adapter):
    instrument = azn()
    quote = make_quote(instrument, "10410", "10412")
    order = make_order(instrument, broker_id="ibkr", venue_id="XLON", quantity="10", limit_price="10412")

    fx = azn(instrument_id="FX-GBPUSD", asset_class=AssetClass.FX, quote_unit="USD", settlement_currency="USD")
    with pytest.raises(CapabilityUnsupported):
        adapter.execute_paper_order(make_order(fx, broker_id="ibkr", venue_id="XLON", quantity="10", limit_price="1"),
                                    fx, make_quote(fx, "1.27", "1.28"), clock=CLOCK)
    unmapped = azn(venue_ids={"XLON": "AZN.L"})
    with pytest.raises(CapabilityUnsupported, match="conId"):
        adapter.execute_paper_order(order, unmapped, quote, clock=CLOCK)
    with pytest.raises(ValidationFailure, match="conId"):
        adapter.execute_paper_order(order, azn(venue_ids={"ibkr": "AZN"}), quote, clock=CLOCK)

    off_tick = make_order(instrument, broker_id="ibkr", venue_id="XLON", quantity="10", limit_price="10411")
    with pytest.raises(ValidationFailure) as invalid:
        adapter.execute_paper_order(off_tick, instrument, quote, clock=CLOCK)
    assert "INVALID_TICK" in invalid.value.details["reason_codes"]
    with pytest.raises(ValidationFailure, match="exceeds order quantity"):
        adapter.execute_paper_order(order, instrument, quote, clock=CLOCK, fill_schedule=[D("6"), D("6")])

    stale = make_quote(instrument, "10410", "10412", as_of=CLOCK - timedelta(minutes=10))
    with pytest.raises(StaleData):
        adapter.execute_paper_order(order, instrument, stale, clock=CLOCK)
    with pytest.raises(MissingMarketData):
        adapter.execute_paper_order(order, instrument, quote.model_copy(update={"bid": None}), clock=CLOCK)

    too_big = make_order(instrument, broker_id="ibkr", venue_id="XLON", quantity="2000000",
                         order_type=OrderType.MARKET)
    with pytest.raises(PolicyDenied) as denied:
        adapter.execute_paper_order(too_big, instrument, quote, clock=CLOCK)
    assert "MAX_ORDER_QTY" in denied.value.details["reason_codes"]


def test_sibling_failure_is_wrapped(adapter, monkeypatch):
    def boom(self, *args, **kwargs):
        raise RuntimeError("simulated sibling fault")

    monkeypatch.setattr(LocalExchangeSimulator, "simulate_fill", boom)
    instrument = azn()
    order = make_order(instrument, broker_id="ibkr", venue_id="XLON", quantity="10", limit_price="10412")
    with pytest.raises(IntegrationFailure, match="simulated sibling fault"):
        adapter.execute_paper_order(order, instrument, make_quote(instrument, "10410", "10412"), clock=CLOCK)


def test_determinism_and_self_check(adapter):
    instrument = azn()
    quote = make_quote(instrument, "10410", "10412")
    order = make_order(instrument, broker_id="ibkr", venue_id="XLON", quantity="1500", limit_price="10412")
    schedule = [D("600"), D("900")]
    first = adapter.settle_paper_order(order, instrument, quote, clock=CLOCK, fill_schedule=schedule)
    second = adapter.settle_paper_order(order, instrument, quote, clock=CLOCK, fill_schedule=schedule)
    assert canonical_hash(first) == canonical_hash(second)

    evidence = adapter.self_check()
    assert evidence.status == IntegrationStatus.FIXTURE_VERIFIED
    assert evidence.output_sha256 == adapter.self_check().output_sha256
    assert evidence.summary["reconciliation_matched"] is True
    assert evidence.summary["exec_types"] == ["NEW", "PARTIAL_FILL", "FILL"]
    assert any("simulate_fill" in call for call in evidence.invoked)
