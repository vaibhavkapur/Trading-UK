"""Contract tests for project 29: multi-asset-smart-order-router (Rust).

Required proof: compare routes, reject unsupported venues, report chosen cost.

Every route is costed by the real release binary through ``run_bounded``.
Expected fees are recomputed here from the sibling's venue fee schedule
(hundredths of a basis point of gross notional, plus a fixed ticket fee):

    XLON 0.45 + 0.10 bps + 0.50 GBP    CHIX 0.30 + 0.08 bps + 0.25 GBP
    TRQX 0.25 + 0.08 bps + 0.20 GBP

Golden path: BUY 1,500 AZN at ask 10,402 GBX => gross 156,030.00 GBP per venue.
"""

from __future__ import annotations

import tempfile
from datetime import timedelta
from decimal import Decimal

import pytest

from tests.helpers import CLOCK, make_instrument, make_order, make_quote
from uk_trading.domain.errors import (
    ApprovalExpired,
    CapabilityUnsupported,
    IntegrationFailure,
    IntegrationTimeout,
    MissingMarketData,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash
from uk_trading.domain.models import (
    AssetClass,
    IntegrationStatus,
    OrderLeg,
    OrderType,
    RoutingEnvelope,
    Side,
)
from uk_trading.integrations.execution import router as router_module
from uk_trading.integrations.execution.router import SmartRouterAdapter

pytestmark = pytest.mark.sibling

PROJECT_DIR = "multi-asset-smart-order-router"
AZN = make_instrument(
    instrument_id="EQ-AZN-XLON",
    symbol="AZN",
    name="AstraZeneca PLC (synthetic)",
    venue_ids={"XLON": "AZN.L", "router": "AZN.L"},
    tick_size=Decimal(1),
)
HSBA = make_instrument(
    instrument_id="EQ-HSBA-XLON",
    symbol="HSBA",
    name="HSBC Holdings PLC (synthetic)",
    venue_ids={"XLON": "HSBA.L", "router": "HSBA.L"},
    tick_size=Decimal("0.1"),
)
QUOTE = make_quote(AZN, "10398", "10402")
GROSS = Decimal(1500) * Decimal("104.02")  # 156,030.00 GBP
FEE_BPS = {"XLON": Decimal("0.55"), "CHIX": Decimal("0.38"), "TRQX": Decimal("0.33")}
TICKET = {"XLON": Decimal("0.50"), "CHIX": Decimal("0.25"), "TRQX": Decimal("0.20")}
MICRO = Decimal("0.000001")


def expected_fee(venue, gross=GROSS):
    return gross * FEE_BPS[venue] / Decimal(10000) + TICKET[venue]


def leg(quantity="1500", limit_price="10450", side=Side.BUY, instrument=AZN, **kw):
    fields = {
        "leg_id": "leg-1",
        "instrument_id": instrument.instrument_id,
        "side": side,
        "quantity": Decimal(quantity),
        "order_type": OrderType.LIMIT,
        "limit_price": Decimal(limit_price) if limit_price is not None else None,
        "quote_unit": instrument.quote_unit,
        "settlement_currency": instrument.settlement_currency,
    }
    fields.update(kw)
    return OrderLeg(**fields)


def envelope(venues=("XLON", "CHIX", "TRQX"), **overrides):
    fields = {
        "eligible_venues": list(venues),
        "eligible_brokers": ["SIM-BROKER"],
        "max_quantity": Decimal(1500),
        "max_notional_base": Decimal(160000),
        "max_cost_base": Decimal(50),
        "limit_price_bound": Decimal(10450),
        "expires_at": CLOCK + timedelta(minutes=15),
    }
    fields.update(overrides)
    return RoutingEnvelope(**fields)


def candidate(plan, venue):
    return next(c for c in plan["candidates"] if c["venue_id"] == venue)


@pytest.fixture(scope="module")
def adapter(settings) -> SmartRouterAdapter:
    return SmartRouterAdapter(settings)


@pytest.fixture(scope="module")
def golden(adapter):
    return adapter.plan_route(leg(), AZN, QUOTE, envelope(), now=CLOCK)


# -- required proof -----------------------------------------------------------


def test_routes_are_compared_with_all_in_cost(golden):
    assert golden["eligible_venues"] == ["CHIX", "TRQX", "XLON"]
    assert golden["base_currency"] == "GBP" and golden["quote_unit"] == "GBX"
    assert golden["router_instrument_id"] == "AZN.L"
    net = {}
    for venue in ("XLON", "CHIX", "TRQX"):
        row = candidate(golden, venue)
        assert row["eligible"] is True and row["reason"] is None
        assert row["router_state"] == "FILLED"
        assert row["fill_quantity"] == Decimal(1500)
        assert row["gross_notional_base"] == GROSS == Decimal("156030.00")
        assert row["fees_base"] == expected_fee(venue)
        assert row["net_notional_base"] == GROSS + expected_fee(venue)
        per_share = (GROSS + expected_fee(venue)) / Decimal(1500)
        assert abs(row["avg_net_price_base"] - per_share) <= MICRO
        assert abs(row["avg_net_price_quote_unit"] - per_share * 100) <= MICRO * 100
        assert row["arrival_mid_base"] == Decimal(104)
        net[venue] = row["net_notional_base"]
    assert candidate(golden, "XLON")["fees_base"] == Decimal("9.08165")
    assert candidate(golden, "CHIX")["fees_base"] == Decimal("6.17914")
    assert candidate(golden, "TRQX")["fees_base"] == Decimal("5.34899")
    assert min(net, key=net.get) == "TRQX"


def test_chosen_venue_and_cost_are_reported(golden):
    assert golden["chosen_venue"] == "TRQX" == golden["best_single_venue"]
    assert golden["split_recommended"] is False
    chosen = golden["chosen"]
    assert chosen["fully_filled"] is True
    assert chosen["gross_notional_base"] == Decimal("156030.00")
    assert chosen["fees_base"] == Decimal("5.34899")
    assert chosen["net_notional_base"] == Decimal("156035.34899")
    # All-in price is worse than the ask by the fee per share (0.36 GBX).
    assert Decimal(10402) < chosen["avg_net_price_quote_unit"] < Decimal(10403)
    assert golden["allocations"] == [
        {
            "venue_id": "TRQX",
            "quantity": Decimal(1500),
            "child_orders": 1,
            "gross_notional_base": Decimal("156030.00"),
            "fees_base": Decimal("5.34899"),
        }
    ]
    assert chosen["fees_base"] <= golden["envelope"]["max_cost_base"]
    assert golden["router"]["bounded_runs"] == 4  # one per venue plus the smart run
    assert "not evidence of venue connectivity" in " ".join(golden["limitations"])


def test_baseline_comparison_router_versus_single_venue(golden):
    baseline = golden["baseline"]
    assert baseline["primary_venue"] == "XLON"
    strategies = baseline["strategies"]
    assert strategies["single_primary_venue"]["fees_base"] == expected_fee("XLON")
    assert strategies["smart_net_price"]["fees_base"] == expected_fee("TRQX")
    saving = expected_fee("XLON") - expected_fee("TRQX")
    assert baseline["smart_saving_vs_single_primary_base"] == saving == Decimal("3.73266")


def test_unsupported_and_out_of_envelope_venues_are_rejected(adapter):
    plan = adapter.plan_route(
        leg(), AZN, QUOTE, envelope(venues=("XLON", "XETR", "AQXE")), now=CLOCK
    )
    assert plan["eligible_venues"] == ["XLON"]
    assert plan["chosen_venue"] == "XLON"
    xetr = candidate(plan, "XETR")  # in the envelope, but an EU equity venue
    assert xetr["eligible"] is False
    assert xetr["reason"] == "ASSET_CLASS_UNSUPPORTED_BY_VENUE"
    assert xetr["router_state"] == "REJECTED"
    assert xetr["fill_quantity"] == Decimal(0)
    unknown = candidate(plan, "AQXE")
    assert unknown["known_to_router"] is False
    assert unknown["reason"] == "VENUE_UNKNOWN_TO_ROUTER"
    # Cheaper venues outside the approved envelope are listed but never costed or chosen.
    for venue in ("CHIX", "TRQX"):
        outside = candidate(plan, venue)
        assert outside["in_envelope"] is False and outside["eligible"] is False
        assert outside["reason"] == "OUTSIDE_APPROVED_ENVELOPE"
        assert "fees_base" not in outside
    assert plan["router"]["bounded_runs"] == 3


def test_no_eligible_venue_raises_capability_unsupported(adapter):
    with pytest.raises(CapabilityUnsupported) as raised:
        adapter.plan_route(leg(), AZN, QUOTE, envelope(venues=("XETR",)), now=CLOCK)
    assert raised.value.details["reasons"] == {"XETR": "ASSET_CLASS_UNSUPPORTED_BY_VENUE"}
    with pytest.raises(CapabilityUnsupported):
        adapter.plan_route(leg(), AZN, QUOTE, envelope(venues=("AQXE",)), now=CLOCK)
    # A limit below the offer leaves nothing executable on any venue.
    with pytest.raises(CapabilityUnsupported) as raised:
        adapter.plan_route(
            leg(limit_price="10400"), AZN, QUOTE, envelope(), now=CLOCK
        )
    assert set(raised.value.details["reasons"].values()) == {"ROUTER_PRODUCED_NO_FILL"}
    # Envelope cost cap below every venue's fee.
    with pytest.raises(CapabilityUnsupported) as raised:
        adapter.plan_route(
            leg(), AZN, QUOTE, envelope(max_cost_base=Decimal(5)), now=CLOCK
        )
    assert set(raised.value.details["reasons"].values()) == {"EXCEEDS_ENVELOPE_MAX_COST"}


def test_child_allocation_when_displayed_size_forces_a_split(adapter):
    sizes = {"XLON": Decimal(1000), "CHIX": Decimal(400), "TRQX": Decimal(600)}
    plan = adapter.plan_route(
        leg(), AZN, QUOTE, envelope(), now=CLOCK, displayed_quantity=sizes
    )
    assert plan["split_recommended"] is True
    allocations = {a["venue_id"]: a["quantity"] for a in plan["allocations"]}
    # Cheapest venues are filled first: TRQX 600, CHIX 400, remainder 500 on XLON.
    assert allocations == {"TRQX": Decimal(600), "CHIX": Decimal(400), "XLON": Decimal(500)}
    assert sum(allocations.values()) == Decimal(1500)
    assert plan["smart_route"]["fully_filled"] is True
    for row in plan["allocations"]:
        gross = row["quantity"] * Decimal("104.02")
        assert row["gross_notional_base"] == gross
        assert row["fees_base"] == expected_fee(row["venue_id"], gross)
    # No single venue can complete the order: the largest single fill is reported.
    assert plan["chosen_venue"] == "XLON"
    assert plan["chosen"]["fill_quantity"] == Decimal(1000)
    assert plan["chosen"]["fully_filled"] is False


def test_per_venue_quotes_change_the_ranking(adapter):
    better_xlon = {"XLON": make_quote(AZN, "10397", "10401")}
    plan = adapter.plan_route(
        leg(), AZN, QUOTE, envelope(), now=CLOCK, venue_quotes=better_xlon
    )
    assert plan["chosen_venue"] == "XLON"
    assert candidate(plan, "XLON")["gross_notional_base"] == Decimal("156015.00")
    assert plan["inputs"]["per_venue_quotes_supplied"] == ["XLON"]


def test_sell_side_prefers_highest_net_proceeds(adapter):
    sell = leg(side=Side.SELL, limit_price="10350")
    plan = adapter.plan_route(
        sell, AZN, QUOTE, envelope(limit_price_bound=Decimal(10350)), now=CLOCK
    )
    gross = Decimal(1500) * Decimal("103.98")
    row = candidate(plan, "TRQX")
    assert row["gross_notional_base"] == gross
    assert row["net_notional_base"] == gross - expected_fee("TRQX", gross)
    assert plan["chosen_venue"] == "TRQX"
    assert plan["chosen"]["avg_net_price_quote_unit"] < Decimal(10398)


def test_other_universe_instruments_route_from_flagship_inputs(adapter):
    quote = make_quote(HSBA, "699.9", "700.1")
    plan = adapter.plan_route(
        leg(quantity="2000", limit_price="705", instrument=HSBA),
        HSBA,
        quote,
        envelope(max_quantity=Decimal(2000), limit_price_bound=Decimal(705)),
        now=CLOCK,
    )
    assert plan["router_instrument_id"] == "HSBA.L"
    assert plan["inputs"]["instrument_template"] == "AZN.L"
    gross = Decimal(2000) * Decimal("7.001")
    assert candidate(plan, "XLON")["gross_notional_base"] == gross
    assert candidate(plan, "XLON")["fees_base"] == expected_fee("XLON", gross)


def test_order_object_and_market_order_use_the_envelope_bound(adapter, golden):
    order = make_order(
        AZN, broker_id="SIM-BROKER", venue_id="XLON", quantity="1500", limit_price="10450"
    )
    plan = adapter.plan_route(order, AZN, QUOTE, envelope(), now=CLOCK)
    assert plan["order_ref"] == "ord-test-1"
    assert plan["chosen_venue"] == golden["chosen_venue"]
    assert plan["chosen"] == golden["chosen"]
    market = leg(order_type=OrderType.MARKET, limit_price=None)
    bounded = adapter.plan_route(market, AZN, QUOTE, envelope(), now=CLOCK)
    assert bounded["limit_price_quote_unit"] == Decimal(10450)  # never beyond the bound
    assert bounded["chosen"]["net_notional_base"] == golden["chosen"]["net_notional_base"]


# -- invalid input is rejected before any process is spawned -------------------


def test_bad_parameters_are_rejected_before_spawning(adapter, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("the router must not be spawned for invalid input")

    monkeypatch.setattr(router_module, "run_bounded", forbidden)
    with pytest.raises(ValidationFailure):
        adapter.plan_route(leg(quantity="1500.5"), AZN, QUOTE, envelope(), now=CLOCK)
    with pytest.raises(ValidationFailure):
        adapter.plan_route(
            leg(), AZN, QUOTE, envelope(), now=CLOCK, time_in_force="GTC; rm -rf"
        )
    with pytest.raises(ValidationFailure):
        adapter.plan_route(leg(), AZN, QUOTE, envelope(), now=CLOCK, timeout_seconds=0)
    with pytest.raises(ValidationFailure):
        adapter.plan_route(
            leg(quantity="1501"), AZN, QUOTE, envelope(), now=CLOCK
        )
    with pytest.raises(ValidationFailure):  # limit above the approved bound
        adapter.plan_route(leg(limit_price="10460"), AZN, QUOTE, envelope(), now=CLOCK)
    with pytest.raises(ValidationFailure):
        adapter.plan_route(leg(), HSBA, QUOTE, envelope(), now=CLOCK)
    with pytest.raises(ValidationFailure):
        adapter.plan_route(
            leg(), AZN, QUOTE, envelope(), now=CLOCK,
            displayed_quantity={"BTEC": Decimal(100)},
        )
    with pytest.raises(ValidationFailure):
        adapter.plan_route(leg(), AZN, QUOTE, envelope(), now=CLOCK.replace(tzinfo=None))
    with pytest.raises(ApprovalExpired):
        adapter.plan_route(
            leg(), AZN, QUOTE, envelope(), now=CLOCK + timedelta(minutes=15)
        )
    with pytest.raises(MissingMarketData):
        adapter.plan_route(leg(), AZN, None, envelope(), now=CLOCK)
    option = make_instrument(
        instrument_id="OPT-AZN", asset_class=AssetClass.OPTION,
        venue_ids={"router": "AZN.L"},
    )
    with pytest.raises(CapabilityUnsupported):
        adapter.plan_route(
            leg(instrument=option), option, make_quote(option, "10398", "10402"),
            envelope(), now=CLOCK,
        )
    unmapped = make_instrument(instrument_id="EQ-AZN-XLON", venue_ids={"XLON": "AZN.L"})
    with pytest.raises(CapabilityUnsupported):
        adapter.plan_route(leg(), unmapped, QUOTE, envelope(), now=CLOCK)


def test_missing_binary_points_at_make_setup(adapter, monkeypatch):
    missing = adapter.project_path / "target" / "release" / "masor-cli-not-built"
    monkeypatch.setattr(SmartRouterAdapter, "_binary", lambda self: missing)
    with pytest.raises(IntegrationFailure) as raised:
        adapter.plan_route(leg(), AZN, QUOTE, envelope(), now=CLOCK)
    assert "make setup" in raised.value.message


def test_tiny_timeout_and_temp_directory_cleanup(adapter, tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    with pytest.raises(IntegrationTimeout):
        adapter.plan_route(
            leg(), AZN, QUOTE, envelope(), now=CLOCK, timeout_seconds=0.000001
        )
    assert list(tmp_path.iterdir()) == []
    adapter.plan_route(leg(), AZN, QUOTE, envelope(), now=CLOCK)
    assert list(tmp_path.iterdir()) == []


# -- determinism, fixture replay, registry ---------------------------------------


def test_plan_is_deterministic(adapter, golden):
    again = adapter.plan_route(leg(), AZN, QUOTE, envelope(), now=CLOCK)
    assert canonical_hash(again) == canonical_hash(golden)


def test_sibling_fixture_scenario_replay(adapter):
    replay = adapter.replay_fixture_scenario()
    assert replay["fixture"] == "fixtures/scenario_events.jsonl"
    assert replay["fixture_as_of"] == "2026-11-28T00:00:00Z"
    assert len(replay["fixture_sha256"]) == 64
    smart = replay["strategies"]["smart_net_price"]["parents"]["P-UK-001"]
    assert smart["instrument"] == "AZN.L"
    assert smart["venues"] == {
        "CHIX": Decimal(4500),
        "TRQX": Decimal(1500),
        "XLON": Decimal(4000),
    }
    single = replay["strategies"]["single_primary_venue"]["parents"]["P-UK-001"]
    assert smart["avg_net_price_base"] < single["avg_net_price_base"]
    reference = adapter.venue_reference()
    assert reference["venues"]["XLON"]["supported_assets"] == ["UK_EQUITY", "GOVT_BOND"]
    assert sorted(reference["fixture_instruments"]) == [
        "AZN.L",
        "EUR/GBP",
        "SAP.DE",
        "UKT-4.25-2034",
    ]


def test_registry_resolves_adapter_and_self_check(registry):
    assert registry.adapter_class(29) is SmartRouterAdapter
    adapter = registry.get(29)
    assert adapter.project_dir == PROJECT_DIR
    assert adapter.describe().transport == "subprocess-json"
    evidence = adapter.self_check()
    assert evidence.status == IntegrationStatus.FIXTURE_VERIFIED
    assert evidence.summary["azn_buy_10000"]["smart_venues"] == {
        "CHIX": "4500",
        "TRQX": "1500",
        "XLON": "4000",
    }
    assert evidence.output_sha256 == adapter.self_check().output_sha256
