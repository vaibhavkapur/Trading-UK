"""Contract tests for project 22: European options pricing engine.

Required proof: model assumptions, implied vol and numerical reference checks.

Reference values are produced here by a textbook Black-Scholes-Merton /
Black-76 implementation written out below (``math.erfc`` only), by put-call
parity, and by the sibling's stored QuantLib-compatible benchmark fixture read
as plain JSON.

Tolerances: 1e-9 against the closed form, 1e-6 on prices and 1e-5 on Greeks
against the benchmark fixture (the sibling's own tolerances), 1e-8 on parity
and on the implied-vol round trip.
"""

from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from tests.helpers import make_instrument
from uk_trading.domain.errors import CapabilityUnsupported, ValidationFailure
from uk_trading.domain.hashing import canonical_hash
from uk_trading.domain.models import AssetClass, IntegrationStatus
from uk_trading.integrations.analytics.options import OptionsAnalyticsAdapter

pytestmark = pytest.mark.sibling

D = Decimal
UTC = timezone.utc  # noqa: UP017 - datetime.UTC does not exist on Python 3.9
PROJECT = "european-options-pricing-engine"
CLOCK = datetime(2026, 11, 27, 9, 30, tzinfo=UTC)  # fixed valuation time for known answers


def norm_cdf(x: float) -> float:
    return 0.5 * math.erfc(-x / math.sqrt(2.0))


def norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def bsm(option_type: str, s: float, k: float, t: float, r: float, q: float, vol: float) -> dict:
    """Textbook Black-Scholes-Merton with a continuous dividend yield."""
    d1 = (math.log(s / k) + (r - q + 0.5 * vol * vol) * t) / (vol * math.sqrt(t))
    d2 = d1 - vol * math.sqrt(t)
    if option_type == "CALL":
        price = s * math.exp(-q * t) * norm_cdf(d1) - k * math.exp(-r * t) * norm_cdf(d2)
        delta = math.exp(-q * t) * norm_cdf(d1)
    else:
        price = k * math.exp(-r * t) * norm_cdf(-d2) - s * math.exp(-q * t) * norm_cdf(-d1)
        delta = -math.exp(-q * t) * norm_cdf(-d1)
    return {
        "price": price,
        "delta": delta,
        "gamma": math.exp(-q * t) * norm_pdf(d1) / (s * vol * math.sqrt(t)),
        "vega": s * math.exp(-q * t) * norm_pdf(d1) * math.sqrt(t),
    }


def black76(option_type: str, f: float, k: float, t: float, r: float, vol: float) -> float:
    d1 = (math.log(f / k) + 0.5 * vol * vol * t) / (vol * math.sqrt(t))
    d2 = d1 - vol * math.sqrt(t)
    df = math.exp(-r * t)
    if option_type == "CALL":
        return df * (f * norm_cdf(d1) - k * norm_cdf(d2))
    return df * (k * norm_cdf(-d2) - f * norm_cdf(-d1))


HALF_YEAR = timedelta(days=182, hours=12)  # exactly 0.5 years under ACT/365F
UKX = dict(
    strike=D("8000"),
    expiry=CLOCK + HALF_YEAR,
    valuation_time=CLOCK,
    spot_or_forward=8200.0,
    risk_free_rate=0.045,
    dividend_yield=0.036,
)


@pytest.fixture(scope="module")
def adapter(settings) -> OptionsAnalyticsAdapter:
    return OptionsAnalyticsAdapter(settings)


@pytest.fixture(scope="module")
def benchmark_cases(settings) -> list:
    path = settings.sibling(PROJECT) / "fixtures" / "quantlib_reference_benchmarks.json"
    return json.loads(path.read_text(encoding="utf-8"))["cases"]


# --------------------------------------------------------------------------
# Price, Greeks, assumptions
# --------------------------------------------------------------------------


def test_price_and_greeks_match_the_closed_form(adapter):
    call = adapter.price_option(option_type="CALL", volatility=0.18, **UKX)
    put = adapter.price_option(option_type="PUT", volatility=0.18, **UKX)

    assert call["time_to_expiry_years"] == pytest.approx(0.5, abs=1e-12)
    for result, kind in ((call, "CALL"), (put, "PUT")):
        reference = bsm(kind, 8200.0, 8000.0, 0.5, 0.045, 0.036, 0.18)
        assert result["unit_price"] == pytest.approx(reference["price"], abs=1e-9)
        assert result["greeks"]["delta"] == pytest.approx(reference["delta"], abs=1e-9)
        assert result["greeks"]["gamma"] == pytest.approx(reference["gamma"], abs=1e-12)
        assert result["greeks"]["vega"] == pytest.approx(reference["vega"], abs=1e-7)
        assert result["greeks"]["vega_per_1pct"] == pytest.approx(reference["vega"] / 100, abs=1e-9)
    # literal known answers (FTSE 100 ITM 6M call / OTM put with dividend yield)
    assert call["unit_price"] == pytest.approx(529.1779590835, abs=1e-6)
    assert put["unit_price"] == pytest.approx(297.4673912921, abs=1e-6)
    assert call["greeks"]["theta"] < 0 and call["greeks"]["rho"] > 0 > put["greeks"]["rho"]

    # contract value = unit price x GBP 10 multiplier, rounded to pennies
    assert call["multiplier"] == "10" and call["currency"] == "GBP"
    assert D(call["contract_value"]) == D("5291.78")
    assert call["unit_price_rounded"] == "529.177959"


def test_result_states_model_assumptions_and_is_not_a_tradable_quote(adapter):
    result = adapter.price_option(option_type="CALL", volatility=0.18, **UKX)
    assert result["model"] == "BSM"
    assumptions = result["assumptions"]
    assert assumptions["model"] == "BSM"
    assert assumptions["exercise_style"] == "EUROPEAN"
    assert assumptions["day_count"] == "ACT/365F"
    assert assumptions["dividends"] == "continuous dividend yield"
    assert assumptions["risk_free_rate"] == 0.045 and assumptions["dividend_yield"] == 0.036
    assert "per 1.00" in assumptions["greek_units"]["vega"]
    assert result["inputs"] == {
        "spot_or_forward": 8200.0,
        "volatility": 0.18,
        "risk_free_rate": 0.045,
        "dividend_yield": 0.036,
    }
    assert result["tradable"] is False
    assert "not a tradable" in result["disclaimer"]

    implied = adapter.implied_vol(market_price=529.1779590835, option_type="CALL", **UKX)
    assert implied["tradable"] is False and "not a tradable" in implied["disclaimer"]


def test_futures_options_use_black76(adapter):
    terms = dict(UKX, spot_or_forward=8220.0, dividend_yield=0.0, underlying="Z_MAR27", underlying_type="FUTURES")
    call = adapter.price_option(option_type="CALL", volatility=0.169, **terms)
    put = adapter.price_option(option_type="PUT", volatility=0.169, **terms)
    assert call["model"] == "BLACK76"
    assert call["assumptions"]["underlying_input"] == "futures/forward price"
    assert call["unit_price"] == pytest.approx(black76("CALL", 8220.0, 8000.0, 0.5, 0.045, 0.169), abs=1e-9)
    assert put["unit_price"] == pytest.approx(black76("PUT", 8220.0, 8000.0, 0.5, 0.045, 0.169), abs=1e-9)
    # Black-76 parity: C - P = DF x (F - K)
    assert call["unit_price"] - put["unit_price"] == pytest.approx(math.exp(-0.045 * 0.5) * 220.0, abs=1e-8)


def test_prices_match_the_sibling_benchmark_fixture(adapter, benchmark_cases):
    assert len(benchmark_cases) == 11
    for case in benchmark_cases:
        futures = case["model"] == "BLACK76"
        result = adapter.price_option(
            option_type=case["option_type"],
            strike=D(str(case["strike"])),
            expiry=CLOCK + timedelta(days=case["time_to_expiry"] * 365.0),
            valuation_time=CLOCK,
            spot_or_forward=case["spot_or_forward"],
            volatility=case["volatility"],
            risk_free_rate=case["risk_free_rate"],
            dividend_yield=case["dividend_yield"],
            underlying="BENCH",
            underlying_type="FUTURES" if futures else "EQUITY_INDEX",
            multiplier=D(1),
        )
        expected = case["expected"]
        assert result["model"] == case["model"], case["case_id"]
        assert result["unit_price"] == pytest.approx(expected["price"], abs=1e-6), case["case_id"]
        for greek in ("delta", "gamma", "vega", "theta", "rho"):
            assert result["greeks"][greek] == pytest.approx(expected[greek], abs=1e-5), (case["case_id"], greek)


# --------------------------------------------------------------------------
# Parity and implied volatility
# --------------------------------------------------------------------------


def test_put_call_parity(adapter):
    call = adapter.price_option(option_type="CALL", volatility=0.2371, **UKX)
    put = adapter.price_option(option_type="PUT", volatility=0.2371, **UKX)
    # C - P = S e^{-qT} - K e^{-rT}
    forward_value = 8200.0 * math.exp(-0.036 * 0.5) - 8000.0 * math.exp(-0.045 * 0.5)
    assert call["unit_price"] - put["unit_price"] == pytest.approx(forward_value, abs=1e-8)

    check = adapter.parity_check(volatility=0.2371, **UKX)
    assert check["parity_holds"] is True and abs(check["parity_error"]) <= check["parity_tolerance"] == 1e-8
    assert check["call_minus_put"] == pytest.approx(forward_value, abs=1e-8)
    assert check["round_trip_holds"] is True and check["round_trip_error"] <= 1e-8
    assert check["implied_vol_call"] == pytest.approx(0.2371, abs=1e-8)
    assert check["implied_vol_put"] == pytest.approx(0.2371, abs=1e-8)
    assert check["tradable"] is False


def test_implied_vol_round_trip_and_solver_bounds(adapter):
    for kind, vol in (("CALL", 0.18), ("PUT", 0.18), ("CALL", 0.05), ("PUT", 0.95)):
        price = bsm(kind, 8200.0, 8000.0, 0.5, 0.045, 0.036, vol)["price"]  # independent price
        solved = adapter.implied_vol(market_price=price, option_type=kind, **UKX)
        assert solved["implied_volatility"] == pytest.approx(vol, abs=1e-8), (kind, vol)
        assert abs(solved["price_error"]) <= 1e-8
        assert solved["model"] == "BSM" and solved["iterations"] >= 1

    solved = adapter.implied_vol(market_price=529.1779590835, option_type="CALL", **UKX)
    assert solved["solver"]["min_vol"] == 1e-6 and solved["solver"]["max_vol"] == 5.0
    assert solved["solver"]["price_tolerance"] == 1e-10 and solved["solver"]["max_iterations"] == 100
    bounds = solved["no_arbitrage_bounds"]
    # European call bounds: max(S e^{-qT} - K e^{-rT}, 0) <= C <= S e^{-qT}
    assert bounds["lower"] == pytest.approx(8200 * math.exp(-0.018) - 8000 * math.exp(-0.0225), abs=1e-9)
    assert bounds["upper"] == pytest.approx(8200 * math.exp(-0.018), abs=1e-9)


def test_implied_vol_failure_is_a_validation_failure(adapter):
    with pytest.raises(ValidationFailure) as below:
        adapter.implied_vol(market_price=1.0, option_type="CALL", **UKX)  # under intrinsic
    assert below.value.code == "VALIDATION_ERROR"
    assert below.value.details["sibling_error"] == "NO_ARBITRAGE_VIOLATION"
    with pytest.raises(ValidationFailure) as above:
        adapter.implied_vol(market_price=9000.0, option_type="CALL", **UKX)  # above the spot bound
    assert above.value.details["sibling_error"] == "NO_ARBITRAGE_VIOLATION"
    with pytest.raises(ValidationFailure):
        adapter.implied_vol(market_price=-5.0, option_type="CALL", **UKX)
    with pytest.raises(ValidationFailure):
        adapter.implied_vol(market_price=float("nan"), option_type="CALL", **UKX)
    with pytest.raises(ValidationFailure):
        adapter.implied_vol(market_price=300.0, option_type="CALL", **dict(UKX, expiry=CLOCK))  # no time value left


# --------------------------------------------------------------------------
# Domain validation / unsupported
# --------------------------------------------------------------------------


def test_domain_validation(adapter):
    cases = [
        dict(volatility=-0.10),
        dict(volatility=0.18, spot_or_forward=-8200.0),
        dict(volatility=0.18, spot_or_forward=0.0),
        dict(volatility=0.18, valuation_time=CLOCK + timedelta(days=400)),  # negative time to expiry
        dict(volatility=0.18, strike=D("-8000")),
        dict(volatility=0.18, strike=8000.5),  # float strike is not a Decimal
        dict(volatility=0.18, multiplier=D(0)),
        dict(volatility=float("inf")),
        dict(volatility="0.18"),
        dict(volatility=0.18, currency="JPY"),
        dict(volatility=0.18, underlying_type="SWAPTION"),
        dict(volatility=0.18, expiry=datetime(2027, 6, 1)),  # naive timestamp
    ]
    for overrides in cases:
        with pytest.raises(ValidationFailure):
            adapter.price_option(option_type="CALL", **dict(UKX, **overrides))
    with pytest.raises(ValidationFailure):
        adapter.price_option(option_type="STRADDLE", volatility=0.18, **UKX)


def test_non_european_and_non_option_are_unsupported(adapter):
    with pytest.raises(CapabilityUnsupported) as excinfo:
        adapter.price_option(option_type="CALL", volatility=0.18, exercise_style="AMERICAN", **UKX)
    assert excinfo.value.code == "CAPABILITY_UNSUPPORTED"
    with pytest.raises(CapabilityUnsupported):
        adapter.price_option(option_type="CALL", volatility=0.18, instrument=make_instrument(), **UKX)


def test_flagship_option_instrument_supplies_contract_terms(adapter):
    option = make_instrument(
        instrument_id="OPT.UKX-DEC26-P8000",
        symbol="UKX DEC26 8000 PUT",
        asset_class=AssetClass.OPTION,
        venue_ids={"options": "UKX", "risk_factor": "UKX_DEC26_P8000"},
        quote_unit="GBP",
        tick_size=D("0.5"),
        multiplier=D(10),
        expiry=date(2026, 12, 18),
    )
    result = adapter.price_option(
        option_type="PUT",
        strike=D("8000"),
        valuation_time=CLOCK,
        spot_or_forward=8200.0,
        volatility=0.18,
        risk_free_rate=0.045,
        dividend_yield=0.036,
        instrument=option,
    )
    expiry = datetime(2026, 12, 18, 10, 15, tzinfo=UTC)
    years = (expiry - CLOCK).total_seconds() / 86400 / 365
    assert result["contract_id"] == "OPT.UKX-DEC26-P8000"
    assert result["expiry"] == expiry.isoformat()
    assert result["time_to_expiry_years"] == pytest.approx(years, abs=1e-12)
    assert result["unit_price"] == pytest.approx(bsm("PUT", 8200.0, 8000.0, years, 0.045, 0.036, 0.18)["price"], abs=1e-9)
    assert result["multiplier"] == "10"
    assert D(result["contract_value"]) == (D(str(result["unit_price"])) * 10).quantize(D("0.01"))
    without_mapping = option.model_copy(update={"venue_ids": {}})
    with pytest.raises(ValidationFailure):
        adapter.price_option(
            option_type="PUT", strike=D("8000"), valuation_time=CLOCK, spot_or_forward=8200.0, volatility=0.18,
            risk_free_rate=0.045, instrument=without_mapping,
        )


# --------------------------------------------------------------------------
# Fixture reference data, determinism, registry
# --------------------------------------------------------------------------


def test_fixture_chain_is_exposed_with_its_clock(adapter):
    chain = adapter.fixture_chain()
    assert chain["valuation_time"] == "2026-06-15T10:00:00Z"
    ids = [c["contract_id"] for c in chain["contracts"]]
    assert len(ids) == 12 and "UKX_20260918_P8000" in ids and "AZN_20260918_C125" in ids
    assert len(chain["sha256"]) == 64

    # the chain carries a synthetic market price that differs from the model price at the chain volatility
    item = next(c for c in chain["contracts"] if c["contract_id"] == "UKX_20260918_C8200")
    terms = dict(
        option_type=item["option_type"],
        strike=D(item["strike"]),
        expiry=datetime(2026, 9, 18, 10, 15, tzinfo=UTC),
        valuation_time=datetime(2026, 6, 15, 10, 0, tzinfo=UTC),
        spot_or_forward=item["market"]["spot_or_forward"],
        risk_free_rate=item["market"]["risk_free_rate"],
        dividend_yield=item["market"]["dividend_yield"],
    )
    years = (terms["expiry"] - terms["valuation_time"]).total_seconds() / 86400 / 365
    model = adapter.price_option(volatility=item["market"]["volatility"], **terms)
    assert model["unit_price"] == pytest.approx(bsm("CALL", 8200.0, 8200.0, years, 0.045, 0.036, 0.168)["price"], abs=1e-9)
    assert model["unit_price"] == pytest.approx(286.9791, abs=5e-5)  # the sibling demo's printed model price
    implied = adapter.implied_vol(market_price=item["market"]["market_price"], **terms)
    assert implied["implied_volatility"] == pytest.approx(0.1690, abs=5e-5)  # 16.90% in the sibling demo
    repriced = bsm("CALL", 8200.0, 8200.0, years, 0.045, 0.036, implied["implied_volatility"])["price"]
    assert repriced == pytest.approx(item["market"]["market_price"], abs=1e-8)


def test_outputs_are_deterministic(adapter):
    first = adapter.price_option(option_type="CALL", volatility=0.18, **UKX)
    second = adapter.price_option(option_type="CALL", volatility=0.18, **UKX)
    assert canonical_hash(first) == canonical_hash(second)
    iv_1 = adapter.implied_vol(market_price=529.1779590835, option_type="CALL", **UKX)
    iv_2 = adapter.implied_vol(market_price=529.1779590835, option_type="CALL", **UKX)
    assert canonical_hash(iv_1) == canonical_hash(iv_2)
    assert canonical_hash(adapter.parity_check(volatility=0.18, **UKX)) == canonical_hash(
        adapter.parity_check(volatility=0.18, **UKX)
    )
    json.dumps(first)  # JSON-safe


def test_registry_resolves_adapter_and_self_check_is_deterministic(registry):
    adapter = registry.get(22)
    assert isinstance(adapter, OptionsAnalyticsAdapter)
    assert registry.by_capability("OptionsAnalyticsAdapter") is adapter
    descriptor = adapter.describe()
    assert descriptor.status == IntegrationStatus.FIXTURE_VERIFIED
    assert {"price_option", "implied_vol", "parity_check"} <= set(descriptor.operations)
    assert any("not tradable quotes" in text for text in descriptor.limitations)

    evidence = adapter.self_check()
    assert evidence.project_number == 22
    assert evidence.proof == "model assumptions, implied vol and numerical reference checks"
    assert evidence.summary["hull_atm_call_price"] == pytest.approx(bsm("CALL", 100, 100, 1.0, 0.05, 0.0, 0.2)["price"], abs=1e-9)
    assert evidence.summary["parity_holds"] is True and evidence.summary["round_trip_holds"] is True
    assert evidence.summary["sibling_benchmark_cases"] == 11 and evidence.summary["sibling_benchmarks_passed"] is True
    assert evidence.summary["negative_volatility_rejection"] == "VALIDATION_ERROR"
    assert evidence.summary["tradable"] is False
    assert any("PricingService.price" in call for call in evidence.invoked)
    assert adapter.self_check().output_sha256 == evidence.output_sha256
