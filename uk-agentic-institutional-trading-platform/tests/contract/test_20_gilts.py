"""Contract tests for project 20: UK government bond analytics engine.

Required proof: clean/dirty price, accrued interest and DV01 reconciliation.

Accrued interest is recomputed by hand (Act/Act ICMA: coupon/2 x days accrued /
days in the coupon period), prices and durations are compared with the
sibling's stored QuantLib-aligned reference fixture (read as plain JSON), and
position DV01s are re-derived from DV01 per 100 nominal.

Tolerances: 1e-5 on prices per 100 and 1e-6 on durations against the reference
fixture (the sibling's own ``quantlib_price_tol``), exact equality on money.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

import pytest

from tests.helpers import make_instrument
from uk_trading.domain.errors import CapabilityUnsupported, ValidationFailure
from uk_trading.domain.hashing import canonical_hash
from uk_trading.domain.models import AssetClass, IntegrationStatus
from uk_trading.integrations.analytics.gilts import GiltAnalyticsAdapter

pytestmark = pytest.mark.sibling

D = Decimal
PROJECT = "uk-government-bond-analytics-engine"
TEN_YEAR = "GB00SYN00104"  # UKT 4.500% 07/09/2036, coupons 7 March / 7 September
FIVE_YEAR = "GB00SYN00054"  # UKT 4.250% 07/06/2031, coupons 7 June / 7 December
LINKER = "GB00SYNIL019"
FIXTURE_TRADE_DATE = date(2026, 5, 15)  # Friday; T+1 settlement is Monday 18 May
PRICE_TOL = 1e-5
DURATION_TOL = 1e-6


def six_dp(value: Decimal) -> Decimal:
    return value.quantize(D("0.000001"), rounding=ROUND_HALF_UP)


def pennies(value: Decimal) -> Decimal:
    return value.quantize(D("0.01"), rounding=ROUND_HALF_UP)


@pytest.fixture(scope="module")
def adapter(settings) -> GiltAnalyticsAdapter:
    return GiltAnalyticsAdapter(settings)


@pytest.fixture(scope="module")
def reference_cases(settings) -> list:
    path = settings.sibling(PROJECT) / "fixtures" / "quantlib_reference_benchmarks.json"
    return json.loads(path.read_text(encoding="utf-8"))["cases"]


# --------------------------------------------------------------------------
# Clean / dirty / accrued
# --------------------------------------------------------------------------


def test_accrued_interest_matches_hand_calculation(adapter):
    result = adapter.price_gilt(TEN_YEAR)  # fixture market clean price 99.21, trade date 2026-05-15

    assert result["settlement_date"] == "2026-05-18"
    days_accrued = (date(2026, 5, 18) - date(2026, 3, 7)).days
    days_in_period = (date(2026, 9, 7) - date(2026, 3, 7)).days
    assert (days_accrued, days_in_period) == (72, 184)
    accrued = six_dp(D("4.5") / 2 * D(days_accrued) / D(days_in_period))
    assert accrued == D("0.880435")

    assert D(result["accrued_interest"]) == accrued
    assert D(result["clean_price"]) == D("99.210000")
    assert D(result["dirty_price"]) == D("99.210000") + accrued == D("100.090435")
    assert result["is_ex_dividend"] is False
    assert result["next_coupon_date"] == "2026-09-07"
    assert result["price_source"] == "fixture market_clean_price"
    assert result["conventions"]["day_count"] == "ACT/ACT_ICMA"
    assert result["conventions"]["settlement_lag_business_days"] == 1
    assert result["fixture"]["clock"] == "2026-05-15T16:30:00Z"


def test_ex_dividend_window_gives_negative_accrued(adapter):
    # Friday 29 May 2026 trade -> Monday 1 June settlement, six days before the 7 June coupon
    result = adapter.price_gilt(FIVE_YEAR, trade_date=date(2026, 5, 29), ytm=0.044)

    assert result["settlement_date"] == "2026-06-01"
    assert result["is_ex_dividend"] is True
    days_to_coupon = (date(2026, 6, 7) - date(2026, 6, 1)).days
    days_in_period = (date(2026, 6, 7) - date(2025, 12, 7)).days
    assert (days_to_coupon, days_in_period) == (6, 182)
    accrued = six_dp(-D("4.25") / 2 * D(days_to_coupon) / D(days_in_period))
    assert accrued == D("-0.070055")
    assert D(result["accrued_interest"]) == accrued
    assert D(result["dirty_price"]) == D(result["clean_price"]) + accrued


def test_prices_match_the_quantlib_reference_fixture(adapter, reference_cases):
    assert len(reference_cases) == 5
    for case in reference_cases:
        expected = case["expected"]
        result = adapter.price_gilt(
            case["gilt"]["isin"],
            trade_date=date.fromisoformat(case["trade_date"]),
            settlement_date=date.fromisoformat(case["settlement_date"]),
            ytm=case["input_ytm"],
        )
        assert result["settlement_date"] == case["settlement_date"], case["case_id"]
        if case["case_id"] != "PAR_ON_COUPON_DATE_10Y":  # that case settles on a Saturday by construction
            derived = adapter.price_gilt(
                case["gilt"]["isin"], trade_date=date.fromisoformat(case["trade_date"]), ytm=case["input_ytm"]
            )
            assert derived["settlement_date"] == case["settlement_date"]  # T+1 London reproduces it
            assert derived["dirty_price"] == result["dirty_price"]
        assert float(result["clean_price"]) == pytest.approx(expected["clean_price"], abs=PRICE_TOL)
        assert float(result["accrued_interest"]) == pytest.approx(expected["accrued_interest"], abs=PRICE_TOL)
        assert float(result["dirty_price"]) == pytest.approx(expected["dirty_price"], abs=PRICE_TOL)
        assert result["macaulay_duration"] == pytest.approx(expected["macaulay_duration"], abs=DURATION_TOL)
        assert result["modified_duration"] == pytest.approx(expected["modified_duration"], abs=DURATION_TOL)
        assert result["convexity"] == pytest.approx(expected["convexity"], abs=1e-5)
        assert result["is_ex_dividend"] is expected["is_ex_dividend"]
        assert result["price_source"] == "input ytm"


def test_par_on_coupon_date_and_yield_round_trip(adapter):
    # explicit settlement on the 7 March coupon date (a Saturday; T+1 from Friday would be Monday 9 March)
    par = adapter.price_gilt(TEN_YEAR, trade_date=date(2026, 3, 6), settlement_date=date(2026, 3, 7), ytm=0.045)
    assert par["settlement_date"] == "2026-03-07"
    assert adapter.price_gilt(TEN_YEAR, trade_date=date(2026, 3, 6), ytm=0.045)["settlement_date"] == "2026-03-09"
    assert D(par["accrued_interest"]) == 0
    assert float(par["clean_price"]) == pytest.approx(100.0, abs=PRICE_TOL)

    from_yield = adapter.price_gilt(TEN_YEAR, ytm=0.046)
    from_price = adapter.price_gilt(TEN_YEAR, clean_price=D(from_yield["clean_price"]))
    assert from_price["yield_to_maturity"] == pytest.approx(0.046, abs=1e-7)
    assert from_price["price_source"] == "input clean_price"


def test_flagship_clock_trade_date_with_supplied_clean_price(adapter):
    # Friday 27 November 2026 -> Monday 30 November; last coupon 7 September, next 7 March 2027
    result = adapter.price_gilt(TEN_YEAR, trade_date=date(2026, 11, 27), clean_price=D("99.21"))
    assert result["settlement_date"] == "2026-11-30"
    accrued = six_dp(D("4.5") / 2 * D((date(2026, 11, 30) - date(2026, 9, 7)).days) / D((date(2027, 3, 7) - date(2026, 9, 7)).days))
    assert accrued == D("1.044199")
    assert D(result["accrued_interest"]) == accrued
    assert D(result["dirty_price"]) == D("99.21") + accrued


# --------------------------------------------------------------------------
# DV01
# --------------------------------------------------------------------------


def test_dv01_is_duration_times_dirty_price(adapter):
    result = adapter.price_gilt(TEN_YEAR)
    by_duration = result["modified_duration"] * float(result["dirty_price"]) * 1e-4
    assert float(result["dv01_per_100"]) == pytest.approx(by_duration, abs=1e-6)
    assert float(result["fd_dv01_per_100"]) == pytest.approx(float(result["dv01_per_100"]), rel=5e-4)
    assert result["dv01_fd_rel_error"] < 5e-4
    assert 8.0 < result["modified_duration"] < 8.2


def test_portfolio_dv01_reconciles_to_position_dv01s(adapter):
    portfolio = adapter.portfolio_analytics()  # sibling fixture ladder: 3m / 4m / 2m nominal

    assert portfolio["portfolio_id"] == "UK_GILT_LADDER_DEMO"
    assert portfolio["total_nominal"] == "9000000.00"
    assert [p["isin"] for p in portfolio["positions"]] == ["GB00SYN00021", TEN_YEAR, "GB00SYN00302"]

    dv01_total = D(0)
    dirty_total = D(0)
    for row in portfolio["positions"]:
        scale = D(row["nominal"]) / 100
        assert D(row["dv01"]) == pennies(D(row["dv01_per_100"]) * scale)
        assert D(row["dirty_value"]) == pennies(D(row["dirty_price"]) * scale)
        assert D(row["clean_value"]) + D(row["accrued_value"]) == pytest.approx(D(row["dirty_value"]), abs=D("0.01"))
        dv01_total += D(row["dv01"])
        dirty_total += D(row["dirty_value"])

    assert D(portfolio["total_dv01"]) == dv01_total == D(portfolio["sum_position_dv01"])
    assert portfolio["dv01_reconciliation_difference"] == "0.00"
    assert D(portfolio["total_dirty_value"]) == dirty_total
    # the sibling's documented demo figures
    assert portfolio["total_dv01"] == "6892.17"
    assert portfolio["total_dirty_value"] == "8971970.73"
    ten_year = portfolio["positions"][1]
    assert D(ten_year["dirty_value"]) == pennies(D("100.090435") * 40000) == D("4003617.40")


def test_custom_positions_with_supplied_clean_prices(adapter):
    gilt = make_instrument(
        instrument_id="GILT.UKT-4.5-2036",
        symbol="UKT 4.500% 07/09/2036",
        asset_class=AssetClass.GILT,
        venue_ids={"gilts": "UKT_4.5_2036"},
        quote_unit="GBP",
        multiplier=D("0.01"),
    )
    portfolio = adapter.portfolio_analytics(
        [
            {"position_id": "LADDER-10Y", "instrument": gilt, "nominal": "300000", "clean_price": "100.00"},
            {"position_id": "LADDER-2Y", "isin": "UKT_4.125_2028", "nominal": D("300000")},
        ]
    )
    rows = {row["position_id"]: row for row in portfolio["positions"]}
    assert rows["LADDER-10Y"]["isin"] == TEN_YEAR and rows["LADDER-2Y"]["isin"] == "GB00SYN00021"
    assert rows["LADDER-10Y"]["clean_price"] == "100.000000"
    assert D(rows["LADDER-10Y"]["clean_value"]) == D("300000.00")
    assert D(rows["LADDER-10Y"]["accrued_value"]) == pennies(D("0.880435") * 3000) == D("2641.31")
    assert D(portfolio["total_dv01"]) == D(rows["LADDER-10Y"]["dv01"]) + D(rows["LADDER-2Y"]["dv01"])
    assert adapter.price_gilt(instrument=gilt)["isin"] == TEN_YEAR


# --------------------------------------------------------------------------
# Curve shock
# --------------------------------------------------------------------------


def test_parallel_curve_shock(adapter):
    up = adapter.curve_shock(25.0)
    down = adapter.curve_shock(-25.0)
    assert up["scenario"] == "PARALLEL_+25BP" and up["shift_bp"] == 25.0
    assert up["pnl"] == "-168141.79" and down["pnl"] == "174528.77"  # sibling documented demo output
    assert D(up["stressed_dirty_value"]) - D(up["base_dirty_value"]) == D(up["pnl"])
    assert sum(D(v) for v in up["position_pnls"].values()) == D(up["pnl"])
    assert abs(D(down["pnl"])) > abs(D(up["pnl"]))  # positive convexity

    one_bp = adapter.curve_shock(1)
    # full curve revaluation vs yield DV01: same order, within the documented curve/yield basis
    assert -float(one_bp["pnl"]) == pytest.approx(float(one_bp["total_dv01"]), rel=0.015)
    assert D(adapter.curve_shock(0)["pnl"]) == 0

    small = adapter.curve_shock(25, [{"position_id": "ONE", "isin": TEN_YEAR, "nominal": "4000000"}])
    assert small["pnl"] == up["position_pnls"]["POS-BELLY-10Y"]

    for bad in ("25", float("nan"), None, True):
        with pytest.raises(ValidationFailure):
            adapter.curve_shock(bad)


# --------------------------------------------------------------------------
# Unsupported / invalid, determinism, registry
# --------------------------------------------------------------------------


def test_index_linked_and_non_gilts_are_unsupported(adapter):
    with pytest.raises(CapabilityUnsupported) as excinfo:
        adapter.price_gilt(LINKER)
    assert excinfo.value.code == "CAPABILITY_UNSUPPORTED"
    assert "INDEX_LINKED" in excinfo.value.message
    with pytest.raises(CapabilityUnsupported):
        adapter.price_gilt("UKTI_0.75_2033")  # the same linker by ladder alias
    with pytest.raises(CapabilityUnsupported):
        adapter.portfolio_analytics([{"isin": LINKER, "nominal": "1000000"}])
    with pytest.raises(CapabilityUnsupported):
        adapter.price_gilt(instrument=make_instrument())  # an equity is not a gilt

    ladder = adapter.gilt_ladder()
    assert ladder["venue_ids_key"] == "gilts"
    supported = {g["isin"]: g["supported"] for g in ladder["gilts"]}
    assert supported[LINKER] is False and supported[TEN_YEAR] is True
    assert {g["alias"] for g in ladder["gilts"]} >= {"UKT_4.125_2028", "UKT_4.5_2036", "UKT_4.75_2056"}


def test_invalid_inputs_are_rejected(adapter):
    with pytest.raises(ValidationFailure):
        adapter.price_gilt("GB00UNKNOWN0")
    with pytest.raises(ValidationFailure):
        adapter.price_gilt(TEN_YEAR, clean_price=99.21)  # float prices are not accepted
    with pytest.raises(ValidationFailure):
        adapter.price_gilt(TEN_YEAR, clean_price=D("99.21"), ytm=0.045)
    with pytest.raises(ValidationFailure):
        adapter.price_gilt(TEN_YEAR, clean_price=D("-1"))
    with pytest.raises(ValidationFailure):
        adapter.price_gilt(TEN_YEAR, trade_date=date(2040, 1, 2))  # after maturity
    with pytest.raises(ValidationFailure):
        adapter.price_gilt(TEN_YEAR, trade_date=date(2026, 5, 15), settlement_date=date(2026, 5, 14))
    with pytest.raises(ValidationFailure):
        adapter.price_gilt()
    with pytest.raises(ValidationFailure):
        adapter.portfolio_analytics([])
    with pytest.raises(ValidationFailure):
        adapter.portfolio_analytics([{"isin": TEN_YEAR}])  # no nominal


def test_outputs_are_deterministic(adapter):
    assert canonical_hash(adapter.price_gilt(TEN_YEAR)) == canonical_hash(adapter.price_gilt(TEN_YEAR))
    assert canonical_hash(adapter.portfolio_analytics()) == canonical_hash(adapter.portfolio_analytics())
    assert canonical_hash(adapter.curve_shock(25.0)) == canonical_hash(adapter.curve_shock(25.0))
    json.dumps(adapter.portfolio_analytics())  # JSON-safe


def test_registry_resolves_adapter_and_self_check_is_deterministic(registry):
    adapter = registry.get(20)
    assert isinstance(adapter, GiltAnalyticsAdapter)
    assert registry.by_capability("GiltAnalyticsAdapter") is adapter
    descriptor = adapter.describe()
    assert descriptor.status == IntegrationStatus.FIXTURE_VERIFIED
    assert {"price_gilt", "portfolio_analytics", "curve_shock"} <= set(descriptor.operations)

    evidence = adapter.self_check()
    assert evidence.project_number == 20
    assert evidence.proof == "clean/dirty price, accrued interest and DV01 reconciliation"
    assert evidence.summary["accrued_interest"] == "0.880435"
    assert evidence.summary["clean_plus_accrued_minus_dirty"] == "0.000000"
    assert evidence.summary["portfolio_dv01"] == evidence.summary["sum_position_dv01"] == "6892.17"
    assert evidence.summary["index_linked_rejection"] == "CAPABILITY_UNSUPPORTED"
    assert any("GiltAnalyticsService.price_gilt" in call for call in evidence.invoked)
    assert adapter.self_check().output_sha256 == evidence.output_sha256
