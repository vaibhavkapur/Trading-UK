"""Contract tests for project 13: ai-portfolio-management-agent (PortfolioProposalService).

Required proof: constrained allocation (rebalance proposal) with provenance.
NAV, weights, turnover, constraint compliance and cost figures are recomputed
here with plain ``Decimal`` arithmetic from the inputs (sibling fixture JSON or
the flagship-style holdings below), independently of the sibling code.
"""

from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal

import pytest

from tests.helpers import CLOCK
from uk_trading.domain.errors import (
    CapabilityUnsupported,
    MissingFX,
    MissingMarketData,
    StaleData,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash, file_sha256
from uk_trading.domain.models import FXRate, IntegrationStatus
from uk_trading.integrations.portfolio.proposal import CASH_ID, PortfolioProposalService

pytestmark = pytest.mark.sibling

CENT = Decimal("0.01")
BP = Decimal("0.0001")
PRICE_TIME = CLOCK - timedelta(minutes=1)


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_EVEN)


def holding(instrument_id: str, asset_class: str, quantity: str, price: str, unit: str, **extra) -> dict:
    base = {
        "instrument_id": instrument_id,
        "asset_class": asset_class,
        "quantity": Decimal(quantity),
        "price": Decimal(price),
        "quote_unit": unit,
        "price_time": PRICE_TIME,
    }
    base.update(extra)
    return base


# Fictional GBP ~10m book: six LSE equities (GBX), one gilt (per GBP 100 nominal), USD and EUR cash.
HOLDINGS = [
    holding("EQ-AZN-XLON", "EQUITY", "30000", "11050", "GBX", sector="healthcare", uk_stamp_duty=True, spread_bps="4"),
    holding("EQ-HSBA-XLON", "EQUITY", "150000", "712", "GBX", sector="financials", uk_stamp_duty=True),
    holding("EQ-SHEL-XLON", "EQUITY", "40000", "2640", "GBX", sector="energy", uk_stamp_duty=True),
    holding("EQ-VOD-XLON", "EQUITY", "900000", "72", "GBX", sector="telecoms", uk_stamp_duty=True),
    holding("EQ-ULVR-XLON", "EQUITY", "20000", "4430", "GBX", sector="staples", uk_stamp_duty=True),
    holding("EQ-BARC-XLON", "EQUITY", "300000", "245", "GBX", sector="financials", uk_stamp_duty=True),
    holding("GILT-UKT-4.25-2034", "GILT", "1500000", "98.50", "GBP", multiplier=Decimal("0.01"), sector="uk_gilts"),
    holding("CASH-USD", "CASH", "500000", "1", "USD"),
    holding("CASH-EUR", "CASH", "300000", "1", "EUR"),
]
CASH_GBP = Decimal(170400)
FX = [
    FXRate(base="GBP", quote="USD", mid=Decimal("1.25"), timestamp=CLOCK, source_id="test-fixture"),
    FXRate(base="EUR", quote="GBP", mid=Decimal("0.842"), timestamp=CLOCK, source_id="test-fixture"),
]
FX_TO_GBP = {"GBP": Decimal(1), "USD": Decimal("0.8"), "EUR": Decimal("0.842")}
VOLS = {
    "EQ-AZN-XLON": 0.22, "EQ-HSBA-XLON": 0.24, "EQ-SHEL-XLON": 0.26, "EQ-VOD-XLON": 0.28, "EQ-ULVR-XLON": 0.18,
    "EQ-BARC-XLON": 0.32, "GILT-UKT-4.25-2034": 0.08, "CASH-USD": 0.08, "CASH-EUR": 0.07, CASH_ID: 0.0,
}
RISK_MODEL = {
    "model_id": "contract-test-synthetic-v1",
    "volatilities": VOLS,
    "expected_returns": {key: 0.05 for key in VOLS},
    "correlations": {"EQ-HSBA-XLON": {"EQ-BARC-XLON": 0.7}, "EQ-AZN-XLON": {"EQ-ULVR-XLON": 0.3}},
}
CONSTRAINTS = {
    "max_single_name_weight": "0.20",
    "max_turnover": "0.15",
    "min_cash_weight": "0.02",
    "max_cash_weight": "0.20",
}


def expected_values() -> dict:
    """Independent GBP valuation of HOLDINGS + cash (GBX/100, gilt per 100 nominal, FX to GBP)."""
    values = {}
    for h in HOLDINGS:
        price = h["price"] / Decimal(100) if h["quote_unit"] == "GBX" else h["price"]
        currency = "GBP" if h["quote_unit"] == "GBX" else h["quote_unit"]
        values[h["instrument_id"]] = money(h["quantity"] * price * h.get("multiplier", Decimal(1)) * FX_TO_GBP[currency])
    values[CASH_ID] = money(CASH_GBP)
    return values


@pytest.fixture(scope="module")
def service(settings) -> PortfolioProposalService:
    return PortfolioProposalService(settings)


@pytest.fixture(scope="module")
def fixture_result(service) -> dict:
    return service.propose_from_sibling_fixture("base", "base")


@pytest.fixture(scope="module")
def flagship_result(service) -> dict:
    return service.propose_rebalance(HOLDINGS, CASH_GBP, CONSTRAINTS, CLOCK, risk_model=RISK_MODEL, fx_rates=FX)


def test_registry_resolves_adapter(registry):
    adapter = registry.get(13)
    assert isinstance(adapter, PortfolioProposalService)
    assert registry.by_capability("PortfolioProposalService") is adapter
    assert adapter.describe().status == IntegrationStatus.FIXTURE_VERIFIED
    assert adapter.describe().operations == ["propose_rebalance", "propose_from_sibling_fixture"]


# -- sibling fixture: known answers recomputed from the fixture JSON -------------------------


def test_fixture_nav_and_weights_match_independent_valuation(service, fixture_result):
    portfolio = json.loads(service.fixture_path("fixtures", "portfolio_base.json").read_text(encoding="utf-8"))
    market = json.loads(service.fixture_path("fixtures", "market_data_base.json").read_text(encoding="utf-8"))
    values = {}
    for position in portfolio["positions"]:
        price = market["prices"][position["ticker"]]
        fx = Decimal(market["fx_rates_to_gbp"][price["currency"]]["rate"])
        values[position["ticker"]] = money(Decimal(position["quantity"]) * Decimal(price["price"]) * fx)
    nav = sum(values.values(), Decimal(0))
    assert nav == Decimal("248987.92")
    assert Decimal(fixture_result["nav_gbp"]) == nav
    baseline = {row["instrument_id"]: row for row in fixture_result["baseline_allocation"]}
    assert set(baseline) == set(values)
    for ticker, value in values.items():
        assert Decimal(baseline[ticker]["value_gbp"]) == value
        assert abs(Decimal(baseline[ticker]["weight"]) - value / nav) <= BP
    assert sum(Decimal(row["weight"]) for row in baseline.values()) == Decimal(1)
    assert fixture_result["as_of"] == market["as_of_utc"] == "2026-11-28T16:30:00Z"


def test_fixture_proposal_repairs_every_constraint(service, fixture_result):
    policy = json.loads(service.fixture_path("configs", "default_policy.json").read_text(encoding="utf-8"))
    limits = policy["constraints"]
    assert fixture_result["status"] == "PROPOSED"
    assert fixture_result["reason_codes"] == ["CONSTRAINT_REMEDIATION", "TRACKING_ERROR_REDUCTION"]
    before, after = fixture_result["constraint_checks"]["before"], fixture_result["constraint_checks"]["after"]
    assert before["all_passed"] is False
    assert before["violations"] == [
        "max_weight:SPX_ETF", "min_weight:GBP_CASH", "min_total_cash",
        "asset_class_cap:equity", "sector_cap:healthcare", "sector_cap:us_equity",
    ]
    assert after["all_passed"] is True and after["violations"] == []

    proposed = {row["instrument_id"]: Decimal(row["weight"]) for row in fixture_result["proposed_allocation"]}
    baseline = {row["instrument_id"]: row for row in fixture_result["baseline_allocation"]}
    assert sum(proposed.values()) == Decimal(1)
    non_cash = {k: w for k, w in proposed.items() if baseline[k]["asset_class"] != "cash"}
    assert max(non_cash.values()) <= Decimal(limits["max_single_asset_weight"])
    assert Decimal(limits["min_cash_weight"]) <= proposed["GBP_CASH"] <= Decimal(limits["max_cash_weight"])
    non_gbp = sum(w for k, w in proposed.items() if baseline[k]["currency"] != "GBP")
    assert non_gbp <= Decimal(limits["max_non_gbp_exposure"])
    equity = sum(w for k, w in proposed.items() if baseline[k]["asset_class"] == "equity")
    assert equity <= Decimal(limits["asset_class_caps"]["equity"])
    assert proposed["AZN_SYN"] <= Decimal(limits["sector_caps"]["healthcare"])
    assert proposed["SPX_ETF"] <= Decimal(limits["sector_caps"]["us_equity"])

    turnover = sum(abs(proposed[k] - Decimal(baseline[k]["weight"])) for k in proposed) / 2
    assert Decimal(fixture_result["estimated_costs"]["one_way_turnover"]) == turnover.quantize(BP) == Decimal("0.2199")
    assert turnover <= Decimal(limits["max_one_way_turnover"])


def test_fixture_trades_and_costs_match_independent_arithmetic(service, fixture_result):
    market = json.loads(service.fixture_path("fixtures", "market_data_base.json").read_text(encoding="utf-8"))
    nav = Decimal(fixture_result["nav_gbp"])
    baseline = {row["instrument_id"]: row for row in fixture_result["baseline_allocation"]}
    trades = fixture_result["proposed_trades"]
    assert [(t["instrument_id"], t["side"], t["quantity"], t["notional_gbp"]) for t in trades] == [
        ("AZN_SYN", "SELL", "307.8929", "35715.58"),
        ("SPX_ETF", "SELL", "43.466", "16548.6"),
        ("EZU_ETF", "SELL", "56.6148", "2497.89"),
        ("IGLT_ETF", "BUY", "1985.8093", "21446.74"),
    ]
    assert fixture_result["cash_movements"] == [
        {
            "cash_id": "GBP_CASH", "currency": "GBP", "direction": "INCREASE", "amount_gbp": "33299.4",
            "current_weight": "0.015", "target_weight": "0.1488",
        }
    ]
    total_cost = Decimal(0)
    for trade in trades:
        ticker = trade["instrument_id"]
        notional = abs(money(nav * Decimal(trade["target_weight"])) - Decimal(baseline[ticker]["value_gbp"]))
        assert Decimal(trade["notional_gbp"]) == notional
        unit_gbp = Decimal(market["prices"][ticker]["price"]) * Decimal(trade["fx_rate_to_gbp"])
        assert abs(Decimal(trade["quantity"]) - notional / unit_gbp) <= BP
        commission = money(notional * Decimal("0.0005"))
        spread = money(notional * Decimal(str(market["prices"][ticker]["bid_ask_spread_bps"])) / 2 / Decimal(10000))
        assert Decimal(trade["commission_gbp"]) == commission
        assert Decimal(trade["spread_cost_gbp"]) == spread
        assert Decimal(trade["stamp_duty_gbp"]) == 0  # the only SDRT-liable line (AZN_SYN) is sold, not bought
        assert Decimal(trade["estimated_cost_gbp"]) == commission + spread
        total_cost += commission + spread
    assert Decimal(fixture_result["estimated_costs"]["total_gbp"]) == total_cost == Decimal("62.76")
    sells = sum(Decimal(t["notional_gbp"]) for t in trades if t["side"] == "SELL")
    buys = sum(Decimal(t["notional_gbp"]) for t in trades if t["side"] == "BUY")
    # Targets are 4 dp weights, so untraded lines leave a residual of at most half a weight unit of NAV each.
    residual = abs((sells - buys) - Decimal(fixture_result["cash_movements"][0]["amount_gbp"]))
    assert residual == Decimal("15.93")
    assert residual <= len(baseline) * nav * Decimal("0.00005")


def test_fixture_result_carries_provenance_and_scenarios(service, fixture_result):
    provenance = fixture_result["provenance"]
    assert provenance["input_source"] == "sibling-fixture"
    assert provenance["sibling_version"] == "0.1.0"
    assert provenance["policy_name"] == "uk-balanced-gbp-demo-policy" and provenance["policy_config_version"] == "1.0.0"
    assert provenance["fixture_sha256"]["fixtures/market_data_base.json"] == file_sha256(
        service.fixture_path("fixtures", "market_data_base.json")
    )
    assert provenance["default_policy_sha256"] == file_sha256(service.fixture_path("configs", "default_policy.json"))
    assert len(provenance["sibling_input_digest_sha256"]) == 64
    assert provenance["sibling_proposal_id"] == "prop-" + provenance["sibling_input_digest_sha256"][:12]
    assert fixture_result["approval_status"] == "HUMAN_REVIEW_REQUIRED"
    assert fixture_result["advisory_only"] is True and fixture_result["execution"] == "NONE"
    strategies = {b["strategy"]: b for b in fixture_result["baselines"]}
    assert strategies["Constrained Rebalance"]["constraints_passed"] is True
    assert strategies["Buy-and-Hold (Current)"]["violation_count"] == 6
    drawdown = {
        r["strategy"]: Decimal(r["pnl_gbp"])
        for r in fixture_result["scenario_results"]
        if r["scenario_id"] == "global_equity_drawdown"
    }
    assert drawdown["Constrained Rebalance"] == Decimal("-18358.61")
    assert drawdown["Buy-and-Hold (Current)"] == Decimal("-28794.07")
    assert fixture_result["risk"]["after"]["volatility"] < fixture_result["risk"]["before"]["volatility"]
    assert fixture_result["notes"]["narrative_validated"] is True


def test_fixture_missing_fx_and_stale_price_are_explicit_errors(service):
    with pytest.raises(MissingFX) as fx_error:
        service.propose_from_sibling_fixture("missing_fx")
    assert fx_error.value.code == "MISSING_FX"
    assert fx_error.value.details["codes"] == ["MISSING_FX_RATE"]
    assert {i["subject"] for i in fx_error.value.details["issues"]} == {"USD"}
    with pytest.raises(StaleData) as stale_error:
        service.propose_from_sibling_fixture("stale_price")
    assert stale_error.value.code == "STALE_DATA"
    assert stale_error.value.details["issues"][0]["subject"] == "SPX_ETF"
    assert "72.5h old" in stale_error.value.message
    no_trade = service.propose_from_sibling_fixture("base", "no_trade")
    assert no_trade["status"] == "NO_TRADE" and no_trade["proposed_trades"] == []
    assert no_trade["reason_codes"] == ["WITHIN_DRIFT_BAND", "ALL_CONSTRAINTS_SATISFIED"]


# -- flagship universe ---------------------------------------------------------------------------


def test_flagship_valuation_units_gbx_gilt_and_fx(flagship_result):
    values = expected_values()
    nav = sum(values.values(), Decimal(0))
    assert nav == Decimal("10008500.00")
    assert values["EQ-AZN-XLON"] == Decimal("3315000.00")  # 30,000 x 11050 GBX / 100
    assert values["GILT-UKT-4.25-2034"] == Decimal("1477500.00")  # 1.5m nominal x 98.50 / 100
    assert values["CASH-USD"] == Decimal("400000.00") and values["CASH-EUR"] == Decimal("252600.00")
    assert Decimal(flagship_result["nav_gbp"]) == nav
    baseline = {row["instrument_id"]: row for row in flagship_result["baseline_allocation"]}
    for instrument_id, value in values.items():
        assert Decimal(baseline[instrument_id]["value_gbp"]) == value
        assert abs(Decimal(baseline[instrument_id]["weight"]) - value / nav) <= BP
    assert baseline["EQ-AZN-XLON"]["quote_unit"] == "GBX" and baseline["EQ-AZN-XLON"]["currency"] == "GBP"
    assert Decimal(baseline["CASH-USD"]["fx_rate_to_gbp"]) == Decimal("0.8")
    assert baseline["GILT-UKT-4.25-2034"]["asset_class"] == "fixed_income"
    exposure = flagship_result["risk"]["before"]["currency_exposure"]
    assert Decimal(exposure["USD"]) == Decimal("0.04") and Decimal(exposure["EUR"]) == Decimal("0.0253")


def test_flagship_proposal_respects_caller_constraints(flagship_result):
    assert flagship_result["status"] == "PROPOSED"
    assert flagship_result["benchmark_source"] == "current_allocation"
    assert flagship_result["reason_codes"] == ["CONSTRAINT_REMEDIATION"]
    before, after = flagship_result["constraint_checks"]["before"], flagship_result["constraint_checks"]["after"]
    assert before["violations"] == ["max_weight:EQ-AZN-XLON", "min_weight:GBP_CASH"]
    assert after["all_passed"] is True

    baseline = {row["instrument_id"]: row for row in flagship_result["baseline_allocation"]}
    proposed = {row["instrument_id"]: Decimal(row["weight"]) for row in flagship_result["proposed_allocation"]}
    assert sum(proposed.values()) == Decimal(1)
    non_cash = {k: w for k, w in proposed.items() if baseline[k]["asset_class"] != "cash"}
    assert max(non_cash.values()) <= Decimal("0.20")
    assert proposed["EQ-AZN-XLON"] == Decimal("0.2")
    cash_lines = {k: w for k, w in proposed.items() if baseline[k]["asset_class"] == "cash"}
    assert all(Decimal("0.02") <= w <= Decimal("0.20") for w in cash_lines.values())
    turnover = sum(abs(proposed[k] - Decimal(baseline[k]["weight"])) for k in proposed) / 2
    assert turnover <= Decimal("0.15")
    assert Decimal(flagship_result["estimated_costs"]["one_way_turnover"]) == turnover.quantize(BP)

    effective = flagship_result["effective_constraints"]
    assert effective["max_single_name_weight"] == "0.2" and effective["sources"]["max_single_name_weight"] == "caller"
    assert effective["sources"]["max_non_gbp_exposure"] == "sibling-default"
    assert effective["asset_class_caps"] == {} and effective["sources"]["sector_caps"] == "not-applied"


def test_flagship_trades_are_in_flagship_units_with_recomputed_costs(flagship_result):
    nav = Decimal(flagship_result["nav_gbp"])
    values = expected_values()
    by_id = {h["instrument_id"]: h for h in HOLDINGS}
    trades = {t["instrument_id"]: t for t in flagship_result["proposed_trades"]}
    azn = trades["EQ-AZN-XLON"]
    assert azn["side"] == "SELL" and azn["quote_unit"] == "GBX" and Decimal(azn["reference_price"]) == Decimal(11050)
    assert Decimal(azn["notional_gbp"]) == values["EQ-AZN-XLON"] - money(nav * Decimal("0.2")) == Decimal("1313300.00")
    assert abs(Decimal(azn["quantity"]) - Decimal(1313300) / Decimal("110.50")) <= BP
    assert "GBP_CASH" not in trades and "CASH-EUR" not in trades, "cash lines are movements, not orders"
    assert {m["cash_id"] for m in flagship_result["cash_movements"]} >= {"GBP_CASH"}

    total = Decimal(0)
    for instrument_id, trade in trades.items():
        source = by_id[instrument_id]
        notional = Decimal(trade["notional_gbp"])
        assert notional == abs(money(nav * Decimal(trade["target_weight"])) - values[instrument_id])
        assert Decimal(trade["reference_price"]) == source["price"] and trade["quote_unit"] == source["quote_unit"]
        unit_gbp = (source["price"] / Decimal(100) if source["quote_unit"] == "GBX" else source["price"]) * source.get(
            "multiplier", Decimal(1)
        )
        assert abs(Decimal(trade["quantity"]) - notional / unit_gbp) <= BP
        spread_bps = Decimal(source.get("spread_bps", "5"))
        commission = money(notional * Decimal("0.0005"))
        spread = money(notional * spread_bps / 2 / Decimal(10000))
        duty = money(notional * Decimal("0.005")) if trade["side"] == "BUY" and source.get("uk_stamp_duty") else Decimal(0)
        assert Decimal(trade["commission_gbp"]) == commission
        assert Decimal(trade["spread_cost_gbp"]) == spread
        assert Decimal(trade["stamp_duty_gbp"]) == duty
        total += commission + spread + duty
    assert Decimal(flagship_result["estimated_costs"]["total_gbp"]) == total
    gilt = trades["GILT-UKT-4.25-2034"]
    assert gilt["side"] == "BUY" and Decimal(gilt["stamp_duty_gbp"]) == 0  # gilts are SDRT exempt (not flagged)


def test_target_weights_drive_buys_with_stamp_duty(service):
    values = expected_values()
    nav = sum(values.values(), Decimal(0))
    targets = {
        "EQ-AZN-XLON": "0.20", "EQ-HSBA-XLON": "0.10", "EQ-SHEL-XLON": "0.10", "EQ-VOD-XLON": "0.06",
        "EQ-ULVR-XLON": "0.18", "EQ-BARC-XLON": "0.07", "GILT-UKT-4.25-2034": "0.18", "CASH-USD": "0.04",
        "CASH-EUR": "0.03", CASH_ID: "0.04",
    }
    assert sum(Decimal(w) for w in targets.values()) == Decimal(1)
    result = service.propose_rebalance(
        HOLDINGS, CASH_GBP, dict(CONSTRAINTS, max_turnover="0.25"), CLOCK,
        risk_model=RISK_MODEL, fx_rates=FX, target_weights=targets,
    )
    assert result["benchmark_source"] == "target_weights" and result["status"] == "PROPOSED"
    assert result["constraint_checks"]["after"]["all_passed"] is True
    reference = {row["instrument_id"]: Decimal(row["reference_weight"]) for row in result["baseline_allocation"]}
    assert reference == {k: Decimal(v) for k, v in targets.items()}
    ulvr = next(t for t in result["proposed_trades"] if t["instrument_id"] == "EQ-ULVR-XLON")
    assert ulvr["side"] == "BUY" and Decimal(ulvr["target_weight"]) > Decimal("0.0885")
    notional = Decimal(ulvr["notional_gbp"])
    assert notional == money(nav * Decimal(ulvr["target_weight"])) - values["EQ-ULVR-XLON"]
    assert Decimal(ulvr["stamp_duty_gbp"]) == money(notional * Decimal("0.005")) > 0
    assert result["risk"]["after"]["tracking_error"] < result["risk"]["before"]["tracking_error"]
    scenario = service.propose_rebalance(
        HOLDINGS, CASH_GBP, dict(CONSTRAINTS, max_turnover="0.25"), CLOCK, risk_model=RISK_MODEL, fx_rates=FX,
        target_weights=targets,
        scenarios=[{"scenario_id": "azn_shock", "asset_return_shocks": {"EQ-AZN-XLON": -0.30}, "fx_shocks_to_gbp": {"USD": 0.10}}],
    )
    hold = next(r for r in scenario["scenario_results"] if r["strategy"] == "Buy-and-Hold (Current)")
    current = {row["instrument_id"]: Decimal(row["weight"]) for row in scenario["baseline_allocation"]}
    expected_pnl = money(nav * current["EQ-AZN-XLON"] * Decimal("-0.30")) + money(nav * current["CASH-USD"] * Decimal("0.10"))
    assert Decimal(hold["pnl_gbp"]) == expected_pnl
    assert hold["worst_contributor"] == "EQ-AZN-XLON"


def test_flagship_provenance_binds_inputs(service, flagship_result):
    provenance = flagship_result["provenance"]
    assert provenance["input_source"] == "flagship" and len(provenance["inputs_hash"]) == 64
    assert provenance["correlation_id"] == f"flagship-rebalance-{provenance['inputs_hash'][:12]}"
    assert flagship_result["risk"]["model_id"] == "contract-test-synthetic-v1"
    changed = copy.deepcopy(HOLDINGS)
    changed[1]["quantity"] = Decimal(150001)
    other = service.propose_rebalance(changed, CASH_GBP, CONSTRAINTS, CLOCK, risk_model=RISK_MODEL, fx_rates=FX)
    assert other["provenance"]["inputs_hash"] != provenance["inputs_hash"]
    assert other["provenance"]["sibling_input_digest_sha256"] != provenance["sibling_input_digest_sha256"]
    assert flagship_result["approval_status"] == "HUMAN_REVIEW_REQUIRED" and flagship_result["execution"] == "NONE"
    assert not any("order_id" in trade for trade in flagship_result["proposed_trades"])


# -- missing data and unsupported inputs -------------------------------------------------------------


def test_missing_fx_stale_price_and_missing_price_raise(service):
    with pytest.raises(MissingFX) as fx_error:
        service.propose_rebalance(HOLDINGS, CASH_GBP, CONSTRAINTS, CLOCK, risk_model=RISK_MODEL, fx_rates=FX[1:])
    assert {i["subject"] for i in fx_error.value.details["issues"]} == {"USD"}

    stale = copy.deepcopy(HOLDINGS)
    stale[3]["price_time"] = CLOCK - timedelta(hours=30)
    with pytest.raises(StaleData) as stale_error:
        service.propose_rebalance(stale, CASH_GBP, CONSTRAINTS, CLOCK, risk_model=RISK_MODEL, fx_rates=FX)
    assert stale_error.value.details["issues"][0]["subject"] == "EQ-VOD-XLON"
    assert stale_error.value.details["codes"] == ["STALE_PRICE"]
    tight = service.propose_rebalance(
        stale, CASH_GBP, dict(CONSTRAINTS, max_data_age_hours="48"), CLOCK, risk_model=RISK_MODEL, fx_rates=FX
    )
    assert tight["status"] == "PROPOSED" and tight["effective_constraints"]["max_data_age_hours"] == 48.0

    old_fx = [FXRate(base="GBP", quote="USD", mid=Decimal("1.25"), timestamp=CLOCK - timedelta(days=3), source_id="t"), FX[1]]
    with pytest.raises(StaleData) as fx_stale:
        service.propose_rebalance(HOLDINGS, CASH_GBP, CONSTRAINTS, CLOCK, risk_model=RISK_MODEL, fx_rates=old_fx)
    assert fx_stale.value.details["codes"] == ["STALE_FX_RATE"]

    unpriced = copy.deepcopy(HOLDINGS)
    unpriced[0]["price"] = None
    with pytest.raises(MissingMarketData):
        service.propose_rebalance(unpriced, CASH_GBP, CONSTRAINTS, CLOCK, risk_model=RISK_MODEL, fx_rates=FX)
    no_vol = {"volatilities": {k: v for k, v in VOLS.items() if k != "EQ-BARC-XLON"}}
    with pytest.raises(MissingMarketData) as vol_error:
        service.propose_rebalance(HOLDINGS, CASH_GBP, CONSTRAINTS, CLOCK, risk_model=no_vol, fx_rates=FX)
    assert vol_error.value.details["missing_volatility"] == ["EQ-BARC-XLON"]


def test_unsupported_products_and_invalid_inputs_raise(service):
    option = HOLDINGS + [holding("OPT-AZN-C-12000", "OPTION", "10", "350", "GBX")]
    with pytest.raises(CapabilityUnsupported) as excinfo:
        service.propose_rebalance(option, CASH_GBP, CONSTRAINTS, CLOCK, risk_model=RISK_MODEL, fx_rates=FX)
    assert excinfo.value.code == "CAPABILITY_UNSUPPORTED"
    short = copy.deepcopy(HOLDINGS)
    short[0]["quantity"] = Decimal(-100)
    with pytest.raises(CapabilityUnsupported):
        service.propose_rebalance(short, CASH_GBP, CONSTRAINTS, CLOCK, risk_model=RISK_MODEL, fx_rates=FX)
    fx_pair = HOLDINGS + [holding("FX-GBPUSD", "EQUITY", "1", "1.25", "GBP/USD")]
    with pytest.raises(CapabilityUnsupported):
        service.propose_rebalance(fx_pair, CASH_GBP, CONSTRAINTS, CLOCK, risk_model=RISK_MODEL, fx_rates=FX)

    kwargs = {"risk_model": RISK_MODEL, "fx_rates": FX}
    with pytest.raises(ValidationFailure):
        service.propose_rebalance(HOLDINGS, 170400.0, CONSTRAINTS, CLOCK, **kwargs)  # float cash
    with pytest.raises(ValidationFailure):
        service.propose_rebalance(HOLDINGS, CASH_GBP, {"max_leverage": "2"}, CLOCK, **kwargs)
    with pytest.raises(ValidationFailure):
        service.propose_rebalance(HOLDINGS, CASH_GBP, CONSTRAINTS, datetime(2026, 11, 27, 9, 30), **kwargs)  # naive
    with pytest.raises(ValidationFailure):
        service.propose_rebalance(HOLDINGS + [HOLDINGS[0]], CASH_GBP, CONSTRAINTS, CLOCK, **kwargs)  # duplicate
    with pytest.raises(ValidationFailure) as target_error:
        service.propose_rebalance(HOLDINGS, CASH_GBP, CONSTRAINTS, CLOCK, target_weights={"EQ-LLOY-XLON": "1"}, **kwargs)
    assert "zero-quantity holding" in target_error.value.message
    with pytest.raises(ValidationFailure) as sum_error:
        service.propose_rebalance(
            HOLDINGS, CASH_GBP, CONSTRAINTS, CLOCK, target_weights={"EQ-AZN-XLON": "0.5", CASH_ID: "0.4"}, **kwargs
        )
    assert sum_error.value.details["codes"] == ["BENCHMARK_WEIGHTS_INVALID"]
    with pytest.raises(ValidationFailure):
        service.propose_from_sibling_fixture("live")


# -- determinism and evidence ----------------------------------------------------------------------------


def test_results_are_deterministic_and_json_safe(service, fixture_result, flagship_result):
    assert canonical_hash(service.propose_from_sibling_fixture("base", "base")) == canonical_hash(fixture_result)
    again = service.propose_rebalance(HOLDINGS, CASH_GBP, CONSTRAINTS, CLOCK, risk_model=RISK_MODEL, fx_rates=FX)
    assert canonical_hash(again) == canonical_hash(flagship_result)
    json.dumps(flagship_result)
    json.dumps(fixture_result)
    assert "created_at_utc" not in json.dumps(flagship_result)


def test_self_check_evidence(service):
    evidence = service.self_check()
    assert evidence.output_sha256 == service.self_check().output_sha256 == canonical_hash(evidence.summary)
    assert "portfolio_agent.audit.generate_rebalance_proposal" in evidence.invoked
    summary = evidence.summary
    assert summary["nav_gbp"] == "248987.92" and summary["status"] == "PROPOSED"
    assert summary["violations_before"] == 6 and summary["violations_after"] == 0
    assert summary["missing_data_handling"] == {"missing_fx": "MISSING_FX", "stale_price": "STALE_DATA"}
    assert summary["no_trade_status"] == "NO_TRADE" and summary["approval_status"] == "HUMAN_REVIEW_REQUIRED"
