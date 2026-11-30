"""Contract tests for project 26: institutional-transaction-cost-analysis-platform.

Required proof: arrival benchmark, explicit fees and signed cost attribution
(implementation shortfall).

Known answers are computed here by hand from the flagship inputs:
BUY 1,500 at arrival mid 10,400 GBX with fills 600 @ 10,410 and 900 @ 10,420
gives an average of 10,416 GBX, a shortfall of 16 GBX/share (240.00 GBP) and
16 / 10,400 = 15.3846 bps before fees.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import ROUND_HALF_EVEN, Decimal

import pytest

from tests.helpers import CLOCK, make_instrument, make_order, make_quote
from uk_trading.domain.errors import (
    CapabilityUnsupported,
    MissingFX,
    MissingMarketData,
    StaleData,
    ValidationFailure,
)
from uk_trading.domain.models import Fill, IntegrationStatus, Side, TCAReport
from uk_trading.integrations.execution.tca import TCAAdapter

pytestmark = pytest.mark.sibling

PROJECT_DIR = "institutional-transaction-cost-analysis-platform"
AZN = make_instrument(
    instrument_id="EQ-AZN-XLON",
    symbol="AZN",
    name="AstraZeneca PLC (synthetic)",
    venue_ids={"XLON": "AZN.L"},
    tick_size=Decimal(1),
)
ARRIVAL = make_quote(AZN, "10398", "10402")  # mid 10,400 GBX
BPS4 = Decimal("0.0001")
FEES = ("3.12", "4.69")  # GBP per fill, 7.81 GBP in total


def order_for(side=Side.BUY, instrument=AZN, quantity="1500", suffix="tca"):
    limit = "10450" if side == Side.BUY else "10350"
    return make_order(
        instrument,
        broker_id="SIM-BROKER",
        venue_id="XLON",
        quantity=quantity,
        side=side,
        limit_price=limit,
        suffix=suffix,
    )


def fills_for(order, spec, fees=FEES, instrument=AZN, order_ids=None):
    out = []
    for index, ((quantity, price), fee) in enumerate(zip(spec, fees), start=1):
        qty, px = Decimal(quantity), Decimal(price)
        out.append(
            Fill(
                fill_id=f"fill-{order.order_id}-{index}",
                exec_id=f"exec-{order.order_id}-{index}",
                order_id=order_ids[index - 1] if order_ids else order.order_id,
                instrument_id=instrument.instrument_id,
                side=order.side,
                quantity=qty,
                price=px,
                quote_unit=instrument.quote_unit,
                gross_amount=qty * px / Decimal(100),
                fee_amount=Decimal(fee),
                fee_currency=instrument.settlement_currency,
                settlement_currency=instrument.settlement_currency,
                executed_at=CLOCK + timedelta(seconds=10 * index),
                venue_id="XLON",
                broker_id="SIM-BROKER",
            )
        )
    return out


@pytest.fixture(scope="module")
def adapter(settings) -> TCAAdapter:
    return TCAAdapter(settings)


def bps(numerator, denominator):
    return (Decimal(numerator) / Decimal(denominator) * Decimal(10000)).quantize(
        BPS4, rounding=ROUND_HALF_EVEN
    )


# -- required proof -----------------------------------------------------------


def test_buy_known_answer(adapter):
    order = order_for(Side.BUY)
    fills = fills_for(order, [("600", "10410"), ("900", "10420")])
    report = adapter.analyse(order, AZN, fills, arrival_quote=ARRIVAL)
    assert isinstance(report, TCAReport)
    average = (600 * Decimal(10410) + 900 * Decimal(10420)) / 1500
    assert average == Decimal(10416)
    assert report.arrival_price == Decimal(10400)
    assert report.quote_unit == "GBX"
    assert report.average_fill_price == average
    assert report.filled_quantity == report.ordered_quantity == Decimal(1500)
    # 16 GBX per share on 10,400 GBX; 1,500 shares * 0.16 GBP = 240.00 GBP.
    assert report.implementation_shortfall_bps == bps(16, 10400) == Decimal("15.3846")
    assert report.shortfall_amount == Decimal(240)
    # Explicit fees are reported separately and added exactly once.
    assert report.fee_amount == Decimal("7.81")
    assert report.fee_currency == "GBP"
    assert report.total_cost_base == Decimal("247.81")
    assert report.fx_rate_to_base == Decimal(1)
    attribution = report.attribution
    assert attribution["explicit_fees_bps"] == bps("7.81", 156000) == Decimal("0.5006")
    assert attribution["total_is_bps"] == bps("247.81", 156000) == Decimal("15.8853")
    assert attribution["benchmark_notional_settlement"] == Decimal(156000)
    assert attribution["executed_notional_settlement"] == Decimal(156240)
    assert attribution["delay_cost_bps"] == Decimal(0)
    assert attribution["opportunity_cost_settlement"] == Decimal(0)
    assert attribution["units"]["price"] == "GBX"
    per_fill = [c["arrival_slippage_bps"] for c in attribution["child_fills"]]
    assert per_fill == [bps(10, 10400), bps(20, 10400)]
    assert "positive = cost" in report.sign_convention
    assert report.arrival_time == CLOCK


def test_sell_mirror_has_opposite_price_logic(adapter):
    order = order_for(Side.SELL)
    below = fills_for(order, [("600", "10390"), ("900", "10380")])
    cost = adapter.analyse(order, AZN, below, arrival_quote=ARRIVAL)
    assert cost.average_fill_price == Decimal(10384)
    # Selling 16 GBX below arrival is a cost.
    assert cost.implementation_shortfall_bps == Decimal("15.3846")
    assert cost.shortfall_amount == Decimal(240)
    assert cost.total_cost_base == Decimal("247.81")

    above = fills_for(order, [("600", "10410"), ("900", "10420")])
    improvement = adapter.analyse(order, AZN, above, arrival_quote=ARRIVAL)
    # Selling above arrival is price improvement: negative shortfall, fees still a cost.
    assert improvement.implementation_shortfall_bps == Decimal("-15.3846")
    assert improvement.shortfall_amount == Decimal(-240)
    assert improvement.fee_amount == Decimal("7.81")
    assert improvement.total_cost_base == Decimal("-232.19")


def test_buy_below_arrival_is_improvement(adapter):
    order = order_for(Side.BUY)
    fills = fills_for(order, [("600", "10390"), ("900", "10380")])
    report = adapter.analyse(order, AZN, fills, arrival_quote=ARRIVAL)
    assert report.implementation_shortfall_bps == Decimal("-15.3846")
    assert report.shortfall_amount == Decimal(-240)


def test_fees_are_not_double_counted(adapter):
    order = order_for(Side.BUY)
    spec = [("600", "10410"), ("900", "10420")]
    no_fees = adapter.analyse(
        order, AZN, fills_for(order, spec, fees=("0", "0")), arrival_quote=ARRIVAL
    )
    assert no_fees.fee_amount == Decimal(0)
    assert no_fees.shortfall_amount == Decimal(240)
    assert no_fees.total_cost_base == Decimal(240)
    with_ticket = adapter.analyse(
        order,
        AZN,
        fills_for(order, spec),
        arrival_quote=ARRIVAL,
        parent_fee_amount=Decimal("1.50"),
    )
    assert with_ticket.shortfall_amount == Decimal(240)  # price impact unchanged
    assert with_ticket.fee_amount == Decimal("9.31")
    assert with_ticket.total_cost_base == Decimal("249.31")
    breakdown = with_ticket.attribution["fees_breakdown_settlement"]
    assert breakdown["commission"] == Decimal("7.81")
    assert breakdown["other_fee"] == Decimal("1.50")
    # A fee expressed in pence is converted, not treated as pounds.
    pence = fills_for(order, spec)
    pence = [f.model_copy(update={"fee_currency": "GBX", "fee_amount": f.fee_amount * 100})
             for f in pence]
    assert adapter.analyse(order, AZN, pence, arrival_quote=ARRIVAL).fee_amount == Decimal(
        "7.81"
    )


def test_partial_fill_reports_opportunity_cost_separately(adapter):
    order = order_for(Side.BUY)
    fills = fills_for(order, [("600", "10410")], fees=("3.12",))
    partial = adapter.analyse(order, AZN, fills, arrival_quote=ARRIVAL)
    assert partial.filled_quantity == Decimal(600)
    assert partial.attribution["unfilled_quantity"] == Decimal(900)
    # 600 * 0.10 GBP on a 156,000 GBP paper notional.
    assert partial.shortfall_amount == Decimal(60)
    assert partial.implementation_shortfall_bps == bps(60, 156000)
    assert partial.attribution["arrival_slippage_bps_per_executed_share"] == bps(10, 10400)
    assert partial.total_cost_base is None  # no close price: not invented
    assert partial.attribution["opportunity_cost_settlement"] is None
    assert any("close price" in note for note in partial.limitations)

    closed = adapter.analyse(
        order, AZN, fills, arrival_quote=ARRIVAL, close_price=Decimal(10430)
    )
    assert closed.attribution["opportunity_cost_settlement"] == Decimal(270)  # 900 * 0.30
    assert closed.shortfall_amount == Decimal(60)
    assert closed.total_cost_base == Decimal("333.12")  # 60 + 270 + 3.12


def test_child_order_ids_and_no_fills(adapter):
    order = order_for(Side.BUY)
    fills = fills_for(
        order,
        [("600", "10410"), ("900", "10420")],
        order_ids=["ord-child-1", "ord-child-2"],
    )
    report = adapter.analyse(order, AZN, fills, arrival_quote=ARRIVAL)
    assert report.parent_order_id == order.order_id
    assert report.child_order_ids == ["ord-child-1", "ord-child-2"]
    empty = adapter.analyse(order, AZN, [], arrival_quote=ARRIVAL)
    assert empty.average_fill_price is None
    assert empty.filled_quantity == Decimal(0)
    assert empty.shortfall_amount == Decimal(0)
    # Nothing traded and no close was supplied: the opportunity cost is unknown, not zero.
    assert empty.total_cost_base is None
    assert empty.attribution["opportunity_cost_settlement"] is None


# -- FX -------------------------------------------------------------------------


def test_missing_fx_for_non_base_currency(adapter):
    usd = make_instrument(
        instrument_id="EQ-ACME-XNAS",
        symbol="ACME",
        venue_ids={"XNAS": "ACME"},
        quote_unit="USD",
        settlement_currency="USD",
        tick_size=Decimal("0.01"),
    )
    order = make_order(
        usd, broker_id="SIM-BROKER", venue_id="XNAS", quantity="100", limit_price="51"
    )
    quote = make_quote(usd, "49.99", "50.01")
    fills = fills_for(order, [("100", "50.20")], fees=("1.00",), instrument=usd)
    with pytest.raises(MissingFX) as raised:
        adapter.analyse(order, usd, fills, arrival_quote=quote)
    assert raised.value.code == "MISSING_FX"
    report = adapter.analyse(
        order, usd, fills, arrival_quote=quote, fx_rate_to_base=Decimal("0.80")
    )
    # 100 * 0.20 USD = 20 USD shortfall + 1 USD fee = 21 USD = 16.80 GBP.
    assert report.shortfall_amount == Decimal(20)
    assert report.fee_currency == "USD"
    assert report.implementation_shortfall_bps == bps(20, 5000)
    assert report.total_cost_base == Decimal("16.80")
    assert report.fx_rate_to_base == Decimal("0.80")
    with pytest.raises(ValidationFailure):
        adapter.analyse(
            order_for(),
            AZN,
            [],
            arrival_quote=ARRIVAL,
            fx_rate_to_base=Decimal("1.25"),
        )


# -- invalid and unsupported inputs ---------------------------------------------


def test_inconsistent_fills_are_rejected(adapter):
    order = order_for(Side.BUY)
    overfill = fills_for(order, [("600", "10410"), ("901", "10420")])
    with pytest.raises(ValidationFailure) as raised:
        adapter.analyse(order, AZN, overfill, arrival_quote=ARRIVAL)
    assert "OVERFILL_DETECTED" in raised.value.details["reason_codes"]
    wrong_side = [
        f.model_copy(update={"side": Side.SELL})
        for f in fills_for(order, [("600", "10410")], fees=("0",))
    ]
    with pytest.raises(ValidationFailure):
        adapter.analyse(order, AZN, wrong_side, arrival_quote=ARRIVAL)
    early = [
        f.model_copy(update={"executed_at": CLOCK - timedelta(seconds=5)})
        for f in fills_for(order, [("600", "10410")], fees=("0",))
    ]
    with pytest.raises(ValidationFailure):
        adapter.analyse(order, AZN, early, arrival_quote=ARRIVAL)


def test_benchmark_data_errors_are_explicit(adapter):
    order = order_for(Side.BUY)
    fills = fills_for(order, [("600", "10410")], fees=("0",))
    late = [
        f.model_copy(update={"executed_at": CLOCK + timedelta(seconds=90)}) for f in fills
    ]
    with pytest.raises(StaleData):
        # The sibling only accepts an arrival quote at most 60 s old.
        adapter.analyse(
            order,
            AZN,
            late,
            arrival_quote=ARRIVAL,
            arrival_time=CLOCK + timedelta(seconds=61),
        )
    fresh = adapter.analyse(
        order, AZN, late, arrival_quote=ARRIVAL, arrival_time=CLOCK + timedelta(seconds=60)
    )
    assert fresh.arrival_price == Decimal(10400)
    future = make_quote(AZN, "10398", "10402", as_of=CLOCK + timedelta(seconds=5))
    with pytest.raises(MissingMarketData):
        adapter.analyse(order, AZN, fills, arrival_quote=future, arrival_time=CLOCK)
    one_sided = ARRIVAL.model_copy(update={"bid": None})
    with pytest.raises(MissingMarketData):
        adapter.analyse(order, AZN, fills, arrival_quote=one_sided)
    with pytest.raises(ValidationFailure):
        adapter.analyse(
            order, AZN, fills, arrival_quote=ARRIVAL.model_copy(update={"quote_unit": "GBP"})
        )
    contract = make_instrument(
        instrument_id="EQ-AZN-XLON", venue_ids={"XLON": "AZN.L"}, multiplier=Decimal(100)
    )
    with pytest.raises(CapabilityUnsupported):
        adapter.analyse(order, contract, fills, arrival_quote=ARRIVAL)


# -- determinism, idempotency, registry -----------------------------------------


def test_analysis_is_deterministic_and_idempotent(adapter):
    order = order_for(Side.BUY)
    fills = fills_for(order, [("600", "10410"), ("900", "10420")])
    first = adapter.analyse(order, AZN, fills, arrival_quote=ARRIVAL)
    second = adapter.analyse(order, AZN, list(reversed(fills)), arrival_quote=ARRIVAL)
    assert first.canonical_hash() == second.canonical_hash()
    # The same fills delivered twice are de-duplicated by the sibling: same report id.
    replayed = adapter.analyse(order, AZN, fills + fills, arrival_quote=ARRIVAL)
    assert replayed.report_id == first.report_id
    assert replayed.filled_quantity == Decimal(1500)
    assert replayed.total_cost_base == first.total_cost_base
    codes = [i["code"] for i in replayed.attribution["reconciliation_issues"]]
    assert codes == ["DUPLICATE_FILL_DEDUPLICATED", "DUPLICATE_FILL_DEDUPLICATED"]


def test_registry_resolves_adapter_and_self_check(registry):
    assert registry.adapter_class(26) is TCAAdapter
    adapter = registry.get(26)
    assert adapter.project_dir == PROJECT_DIR
    evidence = adapter.self_check()
    assert evidence.status == IntegrationStatus.FIXTURE_VERIFIED
    assert evidence.summary["sibling_golden_cases"]["passed"] is True
    buy = evidence.summary["buy_1500_arrival_10400"]
    assert buy["implementation_shortfall_bps"] == "15.3846"
    assert buy["average_fill_price_gbx"] == "10416"
    assert evidence.output_sha256 == adapter.self_check().output_sha256
