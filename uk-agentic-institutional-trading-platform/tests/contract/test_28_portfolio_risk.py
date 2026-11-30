"""Contract tests for project 28: hedge fund portfolio risk management system.

Required proof: concentration, VaR and stress calculation; missing-FX rejection.

Expected numbers are recomputed here without the adapter or the sibling's
functions: concentration weights by hand from the snapshot, the historical VaR
straight from the sibling's return CSV (type-7 quantile written out below) and
the stress P&L from the fixture betas and shocks.
"""

from __future__ import annotations

import csv
import json
import math
from decimal import Decimal
from typing import Optional

import pytest

from tests.helpers import CLOCK, make_instrument, make_quote
from uk_trading.domain.errors import (
    MissingFX,
    MissingMarketData,
    ValidationFailure,
)
from uk_trading.domain.models import (
    AssetClass,
    CashBalance,
    FXRate,
    IntegrationStatus,
    PortfolioSnapshot,
    Position,
    RiskReport,
)
from uk_trading.integrations.portfolio.ledger import PortfolioLedgerAdapter
from uk_trading.integrations.risk_compliance.portfolio_risk import PortfolioRiskAdapter

pytestmark = pytest.mark.sibling

D = Decimal
PROJECT = "hedge-fund-portfolio-risk-management-system"


def equity(instrument_id: str, symbol: str, currency: str, factor: Optional[str]):
    return make_instrument(
        instrument_id=instrument_id,
        symbol=symbol,
        name=f"{symbol} (synthetic)",
        venue_ids={"risk_factor": factor} if factor else {},
        quote_unit="GBX" if currency == "GBP" else currency,
        settlement_currency=currency,
    )


AZN = equity("EQ.AZN.XLON", "AZN", "GBP", "AZN.L")
MSFT = equity("EQ.MSFT.XNAS", "MSFT", "USD", "MSFT.US")
ULVR = equity("EQ.ULVR.XLON", "ULVR", "GBP", None)
INSTRUMENTS = {i.instrument_id: i for i in (AZN, MSFT, ULVR)}


def position(instrument, quantity: str, native: Optional[str], base: Optional[str]) -> Position:
    return Position(
        instrument_id=instrument.instrument_id,
        asset_class=instrument.asset_class,
        quantity=D(quantity),
        average_cost=D(1),
        cost_basis=D(quantity),
        settlement_currency=instrument.settlement_currency,
        market_value_native=D(native) if native is not None else None,
        market_value_base=D(base) if base is not None else None,
    )


def make_snapshot(positions, cash, nav: Optional[str], *, fx_refs=(), missing=(), snapshot_id="SNAP-RISK") -> PortfolioSnapshot:
    return PortfolioSnapshot(
        snapshot_id=snapshot_id,
        portfolio_id="PF-TEST",
        account_id="ACC-TEST",
        as_of=CLOCK,
        base_currency="GBP",
        positions=positions,
        cash=cash,
        pending_exposure_base=D(0),
        nav_base=D(nav) if nav is not None else None,
        valuation_policy="test",
        market_snapshot_id="MS-TEST",
        fx_refs=list(fx_refs),
        complete=not missing and nav is not None,
        missing_inputs=list(missing),
    )


def gbp(amount: str) -> CashBalance:
    return CashBalance(currency="GBP", amount=D(amount), amount_base=D(amount))


def reference_book() -> PortfolioSnapshot:
    """GBP 10m: AZN 2.0m, MSFT USD 1.0m (GBP 0.8m at 0.80), USD cash 0.25m (GBP 0.2m), GBP cash 7.0m."""
    return make_snapshot(
        [position(AZN, "20000", "2000000.00", "2000000.00"), position(MSFT, "2500", "1000000.00", "800000.00")],
        [gbp("7000000.00"), CashBalance(currency="USD", amount=D("250000.00"), amount_base=D("200000.00"))],
        "10000000.00",
        fx_refs=["USD/GBP=0.8000000000 path=USD>GBP sources=test-fixture"],
    )


@pytest.fixture(scope="module")
def adapter(settings) -> PortfolioRiskAdapter:
    return PortfolioRiskAdapter(settings)


@pytest.fixture(scope="module")
def returns(settings) -> dict:
    """The sibling's return history read as plain CSV (no sibling code)."""
    path = settings.sibling(PROJECT) / "fixtures" / "historical_returns.csv"
    with path.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    series = {name: [float(row[name]) for row in rows] for name in rows[0] if name != "date"}
    series["date"] = [row["date"] for row in rows]
    return series


@pytest.fixture(scope="module")
def fixture_json(settings):
    def load(name: str) -> dict:
        return json.loads((settings.sibling(PROJECT) / "fixtures" / name).read_text(encoding="utf-8"))

    return load


@pytest.fixture(scope="module")
def report(adapter) -> RiskReport:
    return adapter.risk_report(reference_book(), INSTRUMENTS, report_id="RISK-1", created_at=CLOCK)


def type7_quantile(values, level: float) -> float:
    ordered = sorted(values)
    index = level * (len(ordered) - 1)
    low = math.floor(index)
    high = math.ceil(index)
    return ordered[low] + (index - low) * (ordered[high] - ordered[low])


def historical_var(returns: dict, legs: dict, level: float) -> float:
    days = len(returns["date"])
    losses = [-sum(value * returns[name][t] for name, value in legs.items()) for t in range(days)]
    return type7_quantile(losses, level)


# --------------------------------------------------------------------------
# Concentration and exposure
# --------------------------------------------------------------------------


def test_concentration_and_exposure_weights(report):
    assert isinstance(report, RiskReport)
    assert report.portfolio_snapshot_id == "SNAP-RISK"
    assert report.complete is True and report.missing_inputs == []

    single = {row["instrument_id"]: row for row in report.concentration["single_name"]}
    assert single["EQ.AZN.XLON"]["market_value_base"] == "2000000.00"
    assert single["EQ.AZN.XLON"]["pct_nav"] == pytest.approx(2_000_000 / 10_000_000, abs=1e-12)
    assert single["EQ.MSFT.XNAS"]["pct_nav"] == pytest.approx(800_000 / 10_000_000, abs=1e-12)
    assert report.concentration["max_single_name_pct_nav"] == pytest.approx(0.20, abs=1e-12)
    assert report.concentration["max_single_name_equity_pct_nav"] == pytest.approx(0.20, abs=1e-12)
    # Herfindahl on gross weights: (2.0/2.8)^2 + (0.8/2.8)^2
    assert report.concentration["hhi_gross"] == pytest.approx((2.0 / 2.8) ** 2 + (0.8 / 2.8) ** 2, abs=1e-12)

    currency = {row["group"]: row for row in report.concentration["by_currency"]}
    assert currency["GBP"]["net_base"] == "9000000.00"  # 2.0m AZN + 7.0m cash
    assert currency["USD"]["net_base"] == "1000000.00"  # 0.8m MSFT + 0.2m cash
    assert currency["USD"]["net_pct_nav"] == pytest.approx(0.10, abs=1e-12)
    sector = {row["group"]: row["gross_base"] for row in report.concentration["by_sector"]}
    assert sector == {"Healthcare": "2000000.00", "Technology": "800000.00"}

    exposures = report.exposures
    assert exposures["nav_base"] == exposures["snapshot_nav_base"] == "10000000.00"
    assert exposures["nav_tie_out_difference"] == "0.00"
    assert exposures["gross_base"] == exposures["net_base"] == exposures["long_base"] == "2800000.00"
    assert exposures["short_base"] == "0.00"
    assert exposures["gross_leverage"] == pytest.approx(0.28, abs=1e-12)
    assert exposures["non_base_net_exposure_base"] == "1000000.00"
    assert exposures["factor_mapping"] == {"EQ.AZN.XLON": "AZN.L", "EQ.MSFT.XNAS": "MSFT.US"}
    assert exposures["coverage"] == {"covered_gross_pct": 1.0, "uncovered": []}


# --------------------------------------------------------------------------
# VaR
# --------------------------------------------------------------------------


def test_historical_var_matches_hand_computation_from_the_return_csv(report, returns):
    legs = {"AZN.L": 2_000_000.0, "MSFT.US": 800_000.0, "FX_USD_GBP": 200_000.0}
    expected = historical_var(returns, legs, 0.99)

    assert report.var_base is not None and report.var_base > 0
    assert float(report.var_base) == pytest.approx(expected, abs=0.005)  # rounded to pennies
    assert report.horizon_days == 1 and report.confidence == 0.99
    assert report.model == "hedge_fund_risk.historical_var"

    var = report.exposures["var"]
    assert var["method"] == "historical simulation" and var["weighting"] == "equal"
    assert var["window"] == [returns["date"][0], returns["date"][-1]] == ["2025-06-17", "2026-06-15"]
    assert var["observations"] == len(returns["date"]) == 260
    assert var["covered_subset_var_base"] == str(report.var_base)
    by_method = {(m["method"], m["confidence"]): m for m in var["metrics"]}
    assert float(by_method[("historical", 0.95)]["var_base"]) == pytest.approx(
        historical_var(returns, legs, 0.95), abs=0.005
    )
    assert float(by_method[("historical", 0.99)]["es_base"]) >= float(report.var_base)
    assert set(var["component_var_99_base"]) == {"EQ.AZN.XLON", "EQ.MSFT.XNAS", "CASH_USD"}
    assert any("historical simulation" in line and "2025-06-17..2026-06-15" in line for line in report.assumptions)


def test_var_horizon_and_confidence_parameters(adapter, report, returns):
    legs = {"AZN.L": 2_000_000.0, "MSFT.US": 800_000.0, "FX_USD_GBP": 200_000.0}
    ten_day = adapter.risk_report(reference_book(), INSTRUMENTS, report_id="RISK-10D", created_at=CLOCK, horizon_days=10)
    assert float(ten_day.var_base) == pytest.approx(historical_var(returns, legs, 0.99) * math.sqrt(10), abs=0.005)
    assert ten_day.exposures["var"]["horizon_scaling"] == "sqrt-time"

    lower = adapter.risk_report(reference_book(), INSTRUMENTS, report_id="RISK-975", created_at=CLOCK, confidence=0.975)
    assert float(lower.var_base) == pytest.approx(historical_var(returns, legs, 0.975), abs=0.005)
    assert lower.var_base < report.var_base

    for bad in (dict(confidence=1.0), dict(confidence=0.4), dict(horizon_days=0), dict(horizon_days=1.5)):
        with pytest.raises(ValidationFailure):
            adapter.risk_report(reference_book(), INSTRUMENTS, report_id="RISK-BAD", created_at=CLOCK, **bad)


# --------------------------------------------------------------------------
# Stress
# --------------------------------------------------------------------------


def test_stress_scenario_matches_hand_computation(adapter, report, fixture_json):
    scenario = next(
        s for s in fixture_json("stress_scenarios.json")["scenarios"] if s["scenario_id"] == "STRESS_EQ_CRASH_15"
    )
    quotes = fixture_json("market_snapshot.json")["quotes"]

    def local_return(factor_id: str) -> float:
        betas = quotes[factor_id]["factor_betas"]
        return sum(beta * scenario["factor_shocks"].get(name, 0.0) for name, beta in betas.items())

    usd_shock = scenario["fx_shocks"]["USD"]
    azn = 2_000_000 * local_return("AZN.L")
    msft = 800_000 * ((1 + local_return("MSFT.US")) * (1 + usd_shock) - 1)
    cash = 200_000 * usd_shock
    # by hand: -335,000.00 - 309,120.00 + 8,000.00
    assert round(azn + msft + cash, 2) == -636120.00

    result = adapter.stress(reference_book(), "STRESS_EQ_CRASH_15", instruments=INSTRUMENTS)
    assert result["pnl_base"] == "-636120.00"
    assert result["pnl_pct_nav"] == pytest.approx(-0.063612, abs=1e-9)
    assert result["complete"] is True and result["uncovered"] == []
    assert result["top_losers"][0] == ["EQ.AZN.XLON", "-335000.00"]
    assert D(result["total_stressed_pnl_base"]) == D(result["pnl_base"]) - D(result["liquidity_cost_base"])

    in_report = {s["scenario_id"]: s for s in report.scenarios}
    assert len(in_report) == 6
    assert in_report["STRESS_EQ_CRASH_15"]["pnl_base"] == "-636120.00"
    # pure FX scenario leg: +10% USD on the 0.2m USD cash is +20,000.00
    assert ["CASH_USD", "20000.00"] in in_report["STRESS_GBP_DEPRECIATION_10"]["top_gainers"]

    with pytest.raises(ValidationFailure):
        adapter.stress(reference_book(), "NO_SUCH_SCENARIO", instruments=INSTRUMENTS)


def test_reference_price_shock_is_exactly_the_shocked_market_value(adapter):
    book = reference_book()
    shocked = adapter.price_shock(book, {"EQ.AZN.XLON": D("-0.10")})
    assert shocked["market_value_base"] == {"EQ.AZN.XLON": "2000000.00"}
    assert D(shocked["pnl_base"]) == D("2000000.00") * D("-0.10") == D("-200000.00")
    assert shocked["liquidity_cost_base"] == "0.00"

    both = adapter.price_shock(book, {"EQ.AZN.XLON": D("-0.10"), "EQ.MSFT.XNAS": D("0.05")})
    assert D(both["pnl_base"]) == D("-200000.00") + D("800000.00") * D("0.05") == D("-160000.00")

    # works without any risk-factor mapping: only a complete valuation is needed
    unmapped = make_snapshot([position(ULVR, "1000", "40000.00", "40000.00")], [gbp("60000.00")], "100000.00")
    assert adapter.price_shock(unmapped, {"EQ.ULVR.XLON": D("-0.10")})["pnl_base"] == "-4000.00"
    with pytest.raises(ValidationFailure):
        adapter.price_shock(book, {"EQ.NOT.HELD": D("-0.10")})


# --------------------------------------------------------------------------
# Missing inputs and coverage
# --------------------------------------------------------------------------


def test_missing_fx_snapshot_is_rejected(adapter):
    no_fx = make_snapshot(
        [position(AZN, "20000", "2000000.00", "2000000.00"), position(MSFT, "2500", "1000000.00", None)],
        [gbp("7000000.00"), CashBalance(currency="USD", amount=D("250000.00"), amount_base=None)],
        None,
        missing=["fx:USD/GBP"],
    )
    with pytest.raises(MissingFX) as excinfo:
        adapter.risk_report(no_fx, INSTRUMENTS, report_id="RISK-NOFX", created_at=CLOCK)
    assert excinfo.value.code == "MISSING_FX"
    # the sibling's own data-quality gate reported the gap
    assert excinfo.value.details["sibling_missing_fx"] == ["USD"]
    assert {i["code"] for i in excinfo.value.details["sibling_issues"]} == {"MISSING_FX_RATE"}
    with pytest.raises(MissingFX):
        adapter.stress(no_fx, "STRESS_EQ_CRASH_15", instruments=INSTRUMENTS)
    with pytest.raises(MissingFX):
        adapter.price_shock(no_fx, {"EQ.AZN.XLON": D("-0.10")})


def test_missing_price_snapshot_is_rejected(adapter):
    no_price = make_snapshot(
        [position(AZN, "20000", None, None)],
        [gbp("7000000.00")],
        None,
        missing=["price:EQ.AZN.XLON"],
    )
    with pytest.raises(MissingMarketData) as excinfo:
        adapter.risk_report(no_price, INSTRUMENTS, report_id="RISK-NOPX", created_at=CLOCK)
    assert excinfo.value.code == "MISSING_MARKET_DATA"
    assert excinfo.value.details["sibling_missing_prices"] == ["EQ.AZN.XLON"]


def test_uncovered_position_is_reported_not_given_zero_risk(adapter, returns):
    book = make_snapshot(
        [position(AZN, "20000", "2000000.00", "2000000.00"), position(ULVR, "25000", "1000000.00", "1000000.00")],
        [gbp("7000000.00")],
        "10000000.00",
    )
    report = adapter.risk_report(book, INSTRUMENTS, report_id="RISK-PARTIAL", created_at=CLOCK)

    assert report.complete is False
    assert report.missing_inputs == ["risk_factor:EQ.ULVR.XLON"]
    assert report.var_base is None  # never a silently understated VaR
    covered_only = historical_var(returns, {"AZN.L": 2_000_000.0}, 0.99)
    assert float(report.exposures["var"]["covered_subset_var_base"]) == pytest.approx(covered_only, abs=0.005)
    assert report.exposures["coverage"]["covered_gross_pct"] == pytest.approx(2 / 3, abs=1e-12)
    assert [u["instrument_id"] for u in report.exposures["coverage"]["uncovered"]] == ["EQ.ULVR.XLON"]
    assert all(s["complete"] is False and s["uncovered"] == ["EQ.ULVR.XLON"] for s in report.scenarios)
    assert any(line.startswith("INCOMPLETE") for line in report.assumptions)
    # concentration and exposure still cover every position
    single = {row["instrument_id"]: row["pct_nav"] for row in report.concentration["single_name"]}
    assert single == {"EQ.AZN.XLON": pytest.approx(0.2), "EQ.ULVR.XLON": pytest.approx(0.1)}
    assert report.exposures["gross_base"] == "3000000.00"

    stressed = adapter.stress(book, "STRESS_EQ_CRASH_15", instruments=INSTRUMENTS)
    assert stressed["complete"] is False and stressed["missing_inputs"] == ["risk_factor:EQ.ULVR.XLON"]


def test_wrong_or_unknown_factor_mappings_are_not_accepted(adapter):
    wrong_currency = equity("EQ.ULVR.XLON", "ULVR", "GBP", "MSFT.US")  # GBP position on a USD factor
    unknown = equity("EQ.AZN.XLON", "AZN", "GBP", "NOT_A_FACTOR")
    book = make_snapshot(
        [position(unknown, "20000", "2000000.00", "2000000.00"), position(wrong_currency, "25000", "1000000.00", "1000000.00")],
        [gbp("7000000.00"), CashBalance(currency="JPY", amount=D("1000000"), amount_base=D("5000.00"))],
        "10005000.00",
    )
    report = adapter.risk_report(
        book, {"EQ.AZN.XLON": unknown, "EQ.ULVR.XLON": wrong_currency}, report_id="RISK-MAP", created_at=CLOCK
    )
    assert report.complete is False and report.var_base is None
    assert report.missing_inputs == [
        "return_series:CASH_JPY:FX_JPY_GBP",
        "risk_factor:EQ.AZN.XLON:NOT_A_FACTOR",
        "risk_factor_mismatch:EQ.ULVR.XLON:MSFT.US",
    ]


def test_option_position_uses_delta_gamma_stress_and_discloses_greek_source(adapter):
    option = make_instrument(
        instrument_id="OPT.UKX-DEC26-P8000",
        symbol="UKX DEC26 8000 PUT",
        asset_class=AssetClass.OPTION,
        venue_ids={"options": "UKX", "risk_factor": "UKX_DEC26_P8000"},
        quote_unit="GBP",
        tick_size=D("0.5"),
        multiplier=D(10),
    )
    held = Position(
        instrument_id=option.instrument_id,
        asset_class=AssetClass.OPTION,
        quantity=D(20),
        average_cost=D(600),
        cost_basis=D(12000),
        settlement_currency="GBP",
        market_value_native=D("12400.00"),
        market_value_base=D("12400.00"),
    )
    book = make_snapshot([held], [gbp("987600.00")], "1000000.00")
    instruments = {option.instrument_id: option}

    # sibling fixture Greeks: delta -0.28, gamma 0.00035, underlying 8200; -15% index shock
    move = 8200.0 * -0.15
    unit = -0.28 * move + 0.5 * 0.00035 * move * move
    assert round(20 * 10 * unit, 2) == 121831.50
    result = adapter.stress(book, "STRESS_EQ_CRASH_15", instruments=instruments)
    assert result["by_asset_class_pnl_base"] == {"equity_option": "121831.50"}

    report = adapter.risk_report(book, instruments, report_id="RISK-OPT", created_at=CLOCK)
    assert report.complete is True
    assert report.exposures["var"]["nonlinear_instruments"] == ["OPT.UKX-DEC26-P8000"]
    assert any("sibling fixture values" in line and "OPT.UKX-DEC26-P8000" in line for line in report.assumptions)
    assert any("is nonlinear" in line for line in report.assumptions)

    # caller-supplied Greeks (e.g. from the options adapter) replace the fixture values
    supplied = {option.instrument_id: {"delta": -0.25, "gamma": 0.0004, "underlying_price": "8000"}}
    move = 8000.0 * -0.15
    expected = round(20 * 10 * (-0.25 * move + 0.5 * 0.0004 * move * move), 2)
    overridden = adapter.stress(book, "STRESS_EQ_CRASH_15", instruments=instruments, sensitivities=supplied)
    assert overridden["by_asset_class_pnl_base"] == {"equity_option": f"{expected:.2f}"}
    with pytest.raises(ValidationFailure):
        adapter.stress(book, "STRESS_EQ_CRASH_15", instruments=instruments, sensitivities={option.instrument_id: {"delta": -0.25}})


def test_snapshot_that_does_not_tie_to_its_nav_is_rejected(adapter):
    inconsistent = make_snapshot(
        [position(AZN, "20000", "2000000.00", "2000000.00")], [gbp("7000000.00")], "9500000.00"
    )
    with pytest.raises(ValidationFailure):
        adapter.risk_report(inconsistent, INSTRUMENTS, report_id="RISK-NAV", created_at=CLOCK)


# --------------------------------------------------------------------------
# End to end with the ledger adapter, determinism, registry
# --------------------------------------------------------------------------


def test_ledger_snapshot_flows_into_the_risk_engine(adapter, settings, returns):
    ledger = PortfolioLedgerAdapter(settings)
    seed = {
        "cash": [{"currency": "GBP", "amount": "7000000.00"}, {"currency": "USD", "amount": "250000.00"}],
        "positions": [
            {"instrument_id": "EQ.AZN.XLON", "quantity": "20000", "cost_basis": "1900000.00", "settlement_currency": "GBP"},
            {"instrument_id": "EQ.MSFT.XNAS", "quantity": "2500", "cost_basis": "950000.00", "settlement_currency": "USD"},
        ],
    }
    entries = ledger.opening_entries(seed, effective_time=CLOCK, instruments=INSTRUMENTS)
    quotes = {"EQ.AZN.XLON": make_quote(AZN, "9990", "10010"), "EQ.MSFT.XNAS": make_quote(MSFT, "399.90", "400.10")}
    kwargs = dict(portfolio_id="PF-TEST", account_id="ACC-TEST", as_of=CLOCK, market_snapshot_id="MS-TEST")
    rate = FXRate(base="GBP", quote="USD", mid=D("1.2500"), timestamp=CLOCK, source_id="test-fixture")

    snap = ledger.build_snapshot(entries, INSTRUMENTS, quotes, [rate], snapshot_id="SNAP-LEDGER", **kwargs)
    assert snap.nav_base == D("10000000.00")  # 7.0m + 0.2m + 2.0m + 0.8m
    report = adapter.risk_report(snap, INSTRUMENTS, report_id="RISK-LEDGER", created_at=CLOCK)
    assert report.complete and report.exposures["nav_tie_out_difference"] == "0.00"
    legs = {"AZN.L": 2_000_000.0, "MSFT.US": 800_000.0, "FX_USD_GBP": 200_000.0}
    assert float(report.var_base) == pytest.approx(historical_var(returns, legs, 0.99), abs=0.005)

    blocked = ledger.build_snapshot(entries, INSTRUMENTS, quotes, [], snapshot_id="SNAP-LEDGER-NOFX", **kwargs)
    assert blocked.missing_inputs == ["fx:USD/GBP"]
    with pytest.raises(MissingFX):
        adapter.risk_report(blocked, INSTRUMENTS, report_id="RISK-LEDGER-NOFX", created_at=CLOCK)


def test_report_is_deterministic(adapter, report):
    again = adapter.risk_report(reference_book(), INSTRUMENTS, report_id="RISK-1", created_at=CLOCK)
    assert again.canonical_hash() == report.canonical_hash()
    json.dumps(report.model_dump(mode="json"))  # JSON-safe: money is rendered as strings


def test_risk_factor_catalogue_lists_sibling_coverage(adapter):
    catalogue = adapter.risk_factors()
    assert catalogue["venue_ids_key"] == "risk_factor"
    ids = [f["risk_factor"] for f in catalogue["factors"]]
    assert {"AZN.L", "HSBA.L", "SHEL.L", "VOD.L", "BARC.L", "UKT_425_2034", "UKX_DEC26_P8000"} <= set(ids)
    assert "ULVR.L" not in ids and "AAPL" not in ids and "SAP.DE" not in ids
    assert catalogue["fx_return_series"] == ["FX_EUR_GBP", "FX_USD_GBP"]
    assert len(catalogue["scenarios"]) == 6
    assert catalogue["fixtures"]["return_window"] == ["2025-06-17", "2026-06-15"]


def test_registry_resolves_adapter_and_self_check_is_deterministic(registry):
    adapter = registry.get(28)
    assert isinstance(adapter, PortfolioRiskAdapter)
    assert registry.by_capability("PortfolioRiskAdapter") is adapter
    descriptor = adapter.describe()
    assert descriptor.status == IntegrationStatus.FIXTURE_VERIFIED
    assert {"risk_report", "stress", "price_shock"} <= set(descriptor.operations)

    evidence = adapter.self_check()
    assert evidence.project_number == 28
    assert evidence.proof == "concentration, VaR and stress calculation; missing-FX rejection"
    assert evidence.summary["reference_shock_minus_10pct_azn_pnl_base"] == "-200000.00"
    assert evidence.summary["stress_eq_crash_15_pnl_base"] == "-636120.00"
    assert evidence.summary["missing_fx_rejection"] == "MISSING_FX"
    assert any("RiskEngine.run_from_payloads" in call for call in evidence.invoked)
    assert adapter.self_check().output_sha256 == evidence.output_sha256
