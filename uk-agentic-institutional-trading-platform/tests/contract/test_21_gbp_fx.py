"""Contract tests for project 21: GBP foreign exchange trading engine.

Required proof: native pair units, transaction costs and strategy replay.
Arithmetic is recomputed here in ``Decimal`` straight from the sibling's CSV
fixture, independently of the adapter and of the sibling's rate helpers.
"""

from __future__ import annotations

import csv
import re
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal

import pytest

from uk_trading.domain.errors import (
    CapabilityUnsupported,
    MissingFX,
    MissingMarketData,
    PolicyDenied,
    StaleData,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash, file_sha256
from uk_trading.domain.models import FXRate, IntegrationStatus, StrategyRun
from uk_trading.integrations.research.gbp_fx import FXResearchAdapter

pytestmark = pytest.mark.sibling

UTC = timezone.utc  # noqa: UP017 - datetime.UTC does not exist on Python 3.9
PROJECT = "gbp-foreign-exchange-trading-engine"
FIXTURE_CLOCK = datetime(2024, 12, 31, 20, 0, tzinfo=UTC)
LONDON_NY = datetime(2024, 6, 12, 12, 0, tzinfo=UTC)  # Wednesday, London/NY overlap
WINDOW = {
    "start": datetime(2024, 1, 1, tzinfo=UTC),
    "end": datetime(2024, 3, 29, 20, 0, tzinfo=UTC),
}
CENT = Decimal("0.01")
ONE = Decimal(1)


def q2(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_EVEN)


def iso(ts: datetime) -> str:
    return ts.strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture(scope="module")
def adapter(settings) -> FXResearchAdapter:
    return FXResearchAdapter(settings)


@pytest.fixture(scope="module")
def candles(settings) -> dict:
    """Raw fixture rows keyed by (pair, bar-open timestamp), read without sibling code."""
    path = settings.sibling(PROJECT) / "fixtures" / "synth_gbp_fx" / "executable_candles.csv"
    with path.open("r", encoding="utf-8") as handle:
        return {(row["pair"], row["timestamp_utc"]): row for row in csv.DictReader(handle)}


@pytest.fixture(scope="module")
def full_run(adapter) -> StrategyRun:
    return adapter.run_strategy("hybrid_regime")


def open_quote(candles: dict, pair: str, ts: datetime) -> tuple:
    row = candles[(pair, iso(ts))]
    assert row["is_missing"] == "false" and row["quote_type"] == "EXECUTABLE"
    return Decimal(row["bid_open"]), Decimal(row["ask_open"])


# -- registry and self-check ------------------------------------------------


def test_registry_resolves_adapter(registry):
    assert registry.adapter_class(21) is FXResearchAdapter
    resolved = registry.get(21)
    assert isinstance(resolved, FXResearchAdapter)
    assert registry.by_capability("FXResearchAdapter") is resolved
    descriptor = resolved.describe()
    assert descriptor.project_dir == PROJECT
    assert descriptor.transport == "python-import"
    assert descriptor.operations == ["run_strategy", "quote_round_trip", "fx_rate", "convert"]


def test_self_check_reports_real_numbers(adapter, full_run):
    evidence = adapter.self_check()
    assert evidence.status is IntegrationStatus.FIXTURE_VERIFIED
    assert evidence.proof == "native pair units, transaction costs and strategy replay"
    assert any("FXBacktestSimulator.run" in call for call in evidence.invoked)
    summary = evidence.summary
    assert evidence.output_sha256 == canonical_hash(summary)
    # A second, independent full replay reproduces the fingerprint (determinism).
    assert summary["run_fingerprint"] == full_run.fingerprint
    assert summary["pair_conventions"] == {
        "GBP/USD": "USD per 1 GBP",
        "EUR/GBP": "GBP per 1 EUR",
        "GBP/JPY": "JPY per 1 GBP",
    }
    assert summary["units_currency"] == {"GBP/USD": "GBP", "EUR/GBP": "EUR", "GBP/JPY": "GBP"}
    assert summary["quote_direction_violations"] == 0
    assert summary["conversion"]["gbp_chf"] == "MISSING_FX"
    assert summary["conversion"]["eur_jpy_path"] == ["EUR/GBP", "GBP/JPY"]
    assert summary["round_trip_100000_gbp_usd"]["zero_cost_loss_gbp"] == "0.00"
    assert Decimal(summary["round_trip_100000_gbp_usd"]["retail_base_loss_gbp"]) > 0


# -- strategy replay ---------------------------------------------------------


def test_replay_matches_sibling_documented_results(full_run):
    """Known answers: the sibling README's measured hybrid_regime demo row."""
    results = full_run.results
    assert full_run.project == PROJECT
    assert full_run.universe == ["GBP/USD", "EUR/GBP", "GBP/JPY"]
    assert full_run.seed == 42
    assert results["fixture_clock_utc"] == "2024-12-31T20:00:00Z"
    assert results["window"]["start_utc"] == "2023-01-02T00:00:00Z"
    assert results["window"]["end_utc"] == "2024-12-31T20:00:00Z"
    assert results["window"]["bars"] == 3132
    perf = results["performance"]
    assert perf["total_return"] == pytest.approx(0.2716, abs=5e-5)  # README: 27.16%
    assert perf["sharpe_ratio"] == pytest.approx(1.43, abs=5e-3)
    assert perf["max_drawdown"] == pytest.approx(-0.0648, abs=5e-5)
    assert perf["trade_count"] == 7077
    assert results["costs_gbp"]["spread_cost"] == "5190.21"
    assert results["costs_gbp"]["financing_rollover_pnl"] == "-1145.56"
    assert results["data_quality"]["GBP/USD"] == {
        "executable_bars": 3132,
        "missing_bars": 1,
        "reference_fixings_not_executable": 522,
    }
    assert sum(v["missing_bars"] for v in results["data_quality"].values()) == 3
    assert results["synthetic"] is True


def test_replay_accounting_reconciles_exactly(full_run):
    results = full_run.results
    pnl = {k: Decimal(v) for k, v in results["pnl_gbp"].items() if isinstance(v, str)}
    assert results["pnl_gbp"]["reconciliation_ok"] is True
    assert pnl["cash_discrepancy"] == 0
    # Sibling identity recomputed here: cash = initial + realized + financing.
    assert pnl["initial_cash"] + pnl["realized_pnl"] + pnl["rollover_pnl"] == pnl["final_cash"]
    assert pnl["final_cash"] + pnl["unrealized_pnl"] == pnl["final_equity"]
    assert pnl["final_equity"] - pnl["initial_cash"] == pnl["net_pnl"]
    # Float return agrees with the exact Decimal ledger within the stated tolerance.
    exact_return = float(pnl["final_equity"] / pnl["initial_cash"] - 1)
    assert results["performance"]["total_return"] == pytest.approx(exact_return, abs=1e-6)

    costs = results["costs_gbp"]
    by_pair = results["by_pair"]
    assert Decimal(costs["spread_cost"]) + Decimal(costs["slippage_cost"]) == Decimal(costs["transaction_cost"])
    for total_key, pair_key in (
        ("spread_cost", "spread_cost_gbp"),
        ("slippage_cost", "slippage_cost_gbp"),
        ("financing_rollover_pnl", "rollover_pnl_gbp"),
    ):
        assert sum(Decimal(v[pair_key]) for v in by_pair.values()) == Decimal(costs[total_key])
    assert sum(Decimal(v["realized_pnl_gbp"]) for v in by_pair.values()) == pnl["realized_pnl"]
    assert sum(v["fills"] for v in by_pair.values()) == results["performance"]["trade_count"]
    assert sum(v["rollover_events"] for v in by_pair.values()) == costs["rollover_events"]
    # With costs on, costs are strictly positive and financing is a net drag.
    assert Decimal(costs["transaction_cost"]) > 0
    assert Decimal(costs["financing_rollover_pnl"]) < 0


def test_native_pair_units_and_quote_direction(full_run):
    results = full_run.results
    expected = {
        "GBP/USD": ("GBP", "USD", "0.0001", 5),
        "EUR/GBP": ("EUR", "GBP", "0.0001", 5),
        "GBP/JPY": ("GBP", "JPY", "0.01", 3),
    }
    for pair, (base, quote, pip, decimals) in expected.items():
        row = results["by_pair"][pair]
        assert (row["base_currency"], row["quote_currency"]) == (base, quote)
        assert row["price_convention"] == f"{quote} per 1 {base}"
        assert row["units_currency"] == base
        assert row["pip_size"] == pip and row["price_decimals"] == decimals
        assert row["buys"] + row["sells"] == row["fills"] > 0
        # Base-currency units are whole micro-lots of 1,000.
        assert Decimal(row["traded_base_units"]) % 1000 == 0
        assert Decimal(row["net_position_base_units"]) % 1000 == 0
    direction = results["quote_direction"]
    assert direction["fills_checked"] == 7077
    assert direction["violations"] == 0
    for pair, row in direction["by_pair"].items():
        # Every BUY filled above mid and every SELL below mid by at least the 0.2 pip slippage.
        assert Decimal(row["min_adverse_fill_pips"]) >= Decimal("0.2"), pair
    text = " ".join(full_run.assumptions)
    assert "GBP/USD = USD per 1 GBP" in text
    assert "EUR/GBP = GBP per 1 EUR" in text
    assert "GBP/JPY = JPY per 1 GBP" in text
    assert "BASE currency" in text


def test_currency_exposure_attribution(full_run):
    exposure = full_run.results["currency_exposure"]
    for key in ("final", "peak_gross"):
        snapshot = exposure[key]
        rows = {r["currency"]: r for r in snapshot["by_currency"]}
        assert set(rows) <= {"GBP", "USD", "EUR", "JPY"} and "GBP" in rows
        # Long one currency is short another: GBP equivalents net to zero (0.01 rounding per currency).
        assert abs(sum(Decimal(r["gbp_equivalent"]) for r in rows.values())) <= Decimal("0.02")
        assert rows["GBP"]["native_amount"] == rows["GBP"]["gbp_equivalent"] == snapshot["net_gbp_exposure"]
        assert Decimal(snapshot["equity_gbp"]) == Decimal(snapshot["cash_gbp"]) + Decimal(snapshot["unrealized_pnl_gbp"])
    # Final book from the documented run: +50,000 GBP/USD and -31,000 GBP/JPY are exact GBP notionals.
    final = {r["currency"]: r for r in exposure["final"]["by_currency"]}
    assert final["USD"]["gbp_equivalent"] == "-50000.00"
    assert final["JPY"]["gbp_equivalent"] == "31000.00"
    assert full_run.results["by_pair"]["GBP/USD"]["net_position_base_units"] == "50000"
    assert full_run.results["by_pair"]["GBP/JPY"]["net_position_base_units"] == "-31000"
    assert full_run.results["by_pair"]["EUR/GBP"]["net_position_base_units"] == "49000"
    assert final["EUR"]["native_amount"] == "49000.00"
    # The peak per-currency exposure bounds both reported snapshots. (The sibling's 200,000 GBP
    # net-currency limit is a pre-trade check only, so marks can drift slightly above it.)
    peaks = {ccy: Decimal(v) for ccy, v in exposure["max_abs_gbp_equivalent"].items()}
    assert set(peaks) == {"GBP", "USD", "EUR", "JPY"}
    for key in ("final", "peak_gross"):
        for row in exposure[key]["by_currency"]:
            assert abs(Decimal(row["gbp_equivalent"])) <= peaks[row["currency"]]
    assert Decimal(exposure["peak_gross"]["gross_exposure_gbp"]) >= Decimal(exposure["final"]["gross_exposure_gbp"])


def test_out_of_sample_boundaries_are_real(full_run):
    walk = full_run.results["walk_forward"]
    assert walk["num_folds"] == 4
    assert walk["stitched_oos_return"] == pytest.approx(0.2023, abs=5e-5)  # README: 20.23%
    assert walk["total_oos_trades"] == 4673
    folds = walk["folds"]

    def parse(text: str) -> datetime:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)

    for index, fold in enumerate(folds):
        assert fold["train_start_utc"] == "2023-01-02T00:00:00Z"
        # Out-of-sample starts on the 4-hour bar immediately after the training window.
        assert parse(fold["oos_start_utc"]) - parse(fold["train_end_utc"]) == timedelta(hours=4)
        assert parse(fold["oos_start_utc"]) < parse(fold["oos_end_utc"])
        if index:
            assert fold["train_end_utc"] == folds[index - 1]["oos_end_utc"]
    assert full_run.train_start == date(2023, 1, 2)
    assert full_run.train_end == parse(folds[0]["train_end_utc"]).date() == date(2023, 9, 13)
    assert full_run.test_start == parse(folds[0]["oos_start_utc"]).date()
    assert full_run.test_end == parse(folds[-1]["oos_end_utc"]).date() == date(2024, 12, 31)
    assert any("nothing is fitted" in text for text in full_run.limitations)


def test_provenance_hashes_and_fingerprint(adapter, full_run, settings):
    root = settings.sibling(PROJECT)
    files = full_run.results["dataset_files"]
    assert sorted(files) == [
        "configs/default_gbp_fx.json",
        "fixtures/synth_gbp_fx/cross_quotes.csv",
        "fixtures/synth_gbp_fx/executable_candles.csv",
        "fixtures/synth_gbp_fx/metadata.json",
        "fixtures/synth_gbp_fx/reference_rates.csv",
    ]
    assert files == {name: file_sha256(root / name) for name in files}
    assert full_run.dataset_hash == canonical_hash(files)
    assert full_run.results["sibling_dataset_hash"] == "3d88ed3333d66dd8"
    assert full_run.fingerprint == canonical_hash(
        {
            "dataset_hash": full_run.dataset_hash,
            "parameters": full_run.parameters,
            "seed": full_run.seed,
            "results": full_run.results,
        }
    )
    assert full_run.run_id == f"21-hybrid_regime-{full_run.fingerprint[:16]}"
    assert re.fullmatch(r"[0-9a-f]{40}", full_run.code_revision)
    head = (settings.siblings / ".git" / "HEAD").read_text(encoding="utf-8").strip()
    if head.startswith("ref:"):
        ref_file = settings.siblings / ".git" / head.split(":", 1)[1].strip()
        if ref_file.is_file():
            assert full_run.code_revision == ref_file.read_text(encoding="utf-8").strip()
    assert full_run.cost_model["regime_name"] == "retail_base"
    assert full_run.cost_model["slippage_pips"] == "0.20"
    assert full_run.cost_model["annual_policy_rates"]["GBP"] == "0.0475"
    assert full_run.parameters["strategy_config"]["trend_slow_window"] == 48


def test_replay_is_deterministic_and_order_independent(adapter):
    first = adapter.run_strategy("trend_following", pairs=["GBP/USD", "EUR/GBP"], **WINDOW)
    second = adapter.run_strategy("trend_following", pairs=["eur_gbp", "GBP/USD"], **WINDOW)
    assert first.fingerprint == second.fingerprint
    assert first.run_id == second.run_id
    assert first.canonical_hash() == second.canonical_hash()
    assert first.universe == ["GBP/USD", "EUR/GBP"]
    # A sub-window has no train/test split and says so.
    assert first.train_start is None and first.test_end is None
    assert first.results["walk_forward"] is None
    assert first.results["window"] == {
        "start_utc": "2024-01-01T00:00:00Z",
        "end_utc": "2024-03-29T20:00:00Z",
        "bars": 390,
        "bar_interval": "4H_UTC",
        "timestamp_semantics": "bar_open_utc_iso8601_Z",
    }
    other = adapter.run_strategy("mean_reversion", pairs=["GBP/USD", "EUR/GBP"], **WINDOW)
    assert other.fingerprint != first.fingerprint


# -- transaction costs -------------------------------------------------------


def test_transaction_costs_reconcile_to_the_fill_ledger(adapter):
    costed = adapter.run_strategy("trend_following", include_ledger=True, **WINDOW)
    free = adapter.run_strategy("trend_following", cost_regime="zero_cost", include_ledger=True, **WINDOW)

    # Zero-cost regime: no spread, slippage or financing anywhere.
    assert free.results["costs_gbp"]["transaction_cost"] == "0.00"
    assert free.results["costs_gbp"]["financing_rollover_pnl"] == "0.00"
    assert free.results["costs_gbp"]["rollover_events"] == 0
    assert free.results["ledger"]["rollover_events"] == []
    half_tick = {"GBP/USD": Decimal("0.000005"), "EUR/GBP": Decimal("0.000005"), "GBP/JPY": Decimal("0.0005")}
    for fill in free.results["ledger"]["fills"]:
        assert abs(Decimal(fill["execution_price"]) - Decimal(fill["mid_price"])) <= half_tick[fill["pair"]]
        assert fill["spread_cost_gbp"] == fill["slippage_cost_gbp"] == "0.00"

    # With costs: every fill is priced against the trader, and the attributed GBP cost equals
    # units x |fill - mid| in the QUOTE currency converted to GBP at that fill's own mid.
    fills = costed.results["ledger"]["fills"]
    assert len(fills) == costed.results["performance"]["trade_count"] > 100
    for fill in fills:
        units = Decimal(fill["units"])
        price, mid = Decimal(fill["execution_price"]), Decimal(fill["mid_price"])
        assert (price > mid) if fill["side"] == "BUY" else (price < mid)
        quote_ccy = fill["pair"].split("/")[1]
        to_gbp = ONE if quote_ccy == "GBP" else ONE / mid
        independent = units * abs(price - mid) * to_gbp
        reported = Decimal(fill["spread_cost_gbp"]) + Decimal(fill["slippage_cost_gbp"])
        tolerance = units * half_tick[fill["pair"]] * to_gbp + CENT
        assert abs(independent - reported) <= tolerance, fill

    # Aggregates are the ledger sums, and cash reconciles from the ledger alone.
    costs = costed.results["costs_gbp"]
    assert sum(Decimal(f["spread_cost_gbp"]) for f in fills) == Decimal(costs["spread_cost"])
    assert sum(Decimal(f["slippage_cost_gbp"]) for f in fills) == Decimal(costs["slippage_cost"])
    rollovers = costed.results["ledger"]["rollover_events"]
    financing = sum(Decimal(r["rollover_pnl_gbp"]) for r in rollovers)
    assert financing == Decimal(costs["financing_rollover_pnl"]) < 0
    realized = sum(Decimal(f["realized_pnl_gbp"]) for f in fills)
    pnl = costed.results["pnl_gbp"]
    assert Decimal(pnl["initial_cash"]) + realized + financing == Decimal(pnl["final_cash"])

    # Costs reduce the net result relative to the zero-cost replay of the same window.
    assert Decimal(pnl["final_equity"]) < Decimal(free.results["pnl_gbp"]["final_equity"])
    assert costed.results["performance"]["total_return"] < free.results["performance"]["total_return"]
    assert costed.fingerprint != free.fingerprint


def test_financing_known_answers_for_gbp_base_pairs(adapter):
    """GBP-base pairs have a GBP notional equal to |units|, so rollover is checkable by hand."""
    run = adapter.run_strategy("trend_following", include_ledger=True, **WINDOW)
    rates = {k: Decimal(v) for k, v in run.cost_model["annual_policy_rates"].items()}
    markup = Decimal(run.cost_model["broker_financing_markup_bps"]) / Decimal(10000)
    assert rates == {
        "GBP": Decimal("0.0475"),
        "USD": Decimal("0.0500"),
        "EUR": Decimal("0.0325"),
        "JPY": Decimal("0.0025"),
    }
    assert markup == Decimal("0.005")
    checked = {"GBP/USD": 0, "GBP/JPY": 0}
    triple = 0
    for event in run.results["ledger"]["rollover_events"]:
        pair = event["pair"]
        if pair not in checked:
            continue
        base, quote = pair.split("/")
        units = Decimal(event["units"])
        diff = rates[base] - rates[quote]
        assert Decimal(event["annual_rate_diff"]) == diff
        effective = (diff if units > 0 else -diff) - markup
        expected = q2(abs(units) * effective * Decimal(event["swap_days"]) / Decimal(365))
        assert Decimal(event["rollover_pnl_gbp"]) == expected, event
        assert event["swap_days"] in (1, 3)
        triple += event["swap_days"] == 3
        checked[pair] += 1
    assert min(checked.values()) > 10
    assert triple > 0  # Wednesday triple rollover occurs in the window
    # Long GBP/USD pays (4.75% - 5.00% - 0.50% markup); the markup is always a drag.
    longs = [e for e in run.results["ledger"]["rollover_events"] if e["pair"] == "GBP/USD" and Decimal(e["units"]) > 0]
    assert longs and all(Decimal(e["rollover_pnl_gbp"]) < 0 for e in longs)


def test_round_trip_cost_known_answer(adapter, candles):
    units = Decimal(100000)
    result = adapter.quote_round_trip("GBP/USD", units, as_of=LONDON_NY)
    bid, ask = open_quote(candles, "GBP/USD", LONDON_NY)
    mid = (bid + ask) / 2
    assert (result["quote"]["bid"], result["quote"]["ask"]) == (str(bid), str(ask))
    assert result["quote"]["price_point"] == "bar open"
    assert result["price_convention"] == "USD per 1 GBP" and result["units_currency"] == "GBP"
    assert result["buy"]["session"] == result["sell"]["session"] == "LONDON_NY_OVERLAP"  # no session widening
    slip = Decimal("0.2") * Decimal("0.0001")  # 0.2 pip retail_base slippage in USD per GBP
    assert Decimal(result["buy"]["execution_price"]) == ask + slip
    assert Decimal(result["sell"]["execution_price"]) == bid - slip
    loss_usd = units * ((ask + slip) - (bid - slip))
    assert Decimal(result["round_trip_loss_gbp"]) == q2(loss_usd / mid)
    assert Decimal(result["spread_cost_gbp"]) == 2 * q2(units * (ask - bid) / 2 / mid)
    assert Decimal(result["slippage_cost_gbp"]) == 2 * q2(units * slip / mid)
    assert Decimal(result["cash_after_gbp"]) == Decimal("100000.00") - q2(loss_usd / mid)
    assert result["cash_discrepancy_gbp"] == "0.00"
    assert result["risk_decisions"] == ["APPROVED", "APPROVED_RISK_REDUCING"]

    free = adapter.quote_round_trip("GBP/USD", units, as_of=LONDON_NY, cost_regime="zero_cost")
    assert free["round_trip_loss_gbp"] == "0.00"
    assert free["spread_cost_gbp"] == free["slippage_cost_gbp"] == "0.00"
    # The cost difference between the two regimes is exactly the reported cost breakdown (0.01 rounding).
    drag = Decimal(result["round_trip_loss_gbp"]) - Decimal(free["round_trip_loss_gbp"])
    breakdown = Decimal(result["spread_cost_gbp"]) + Decimal(result["slippage_cost_gbp"])
    assert abs(drag - breakdown) <= Decimal("0.02")

    # EUR/GBP is quoted in GBP per EUR: the loss on EUR units is already GBP, no conversion.
    eur = adapter.quote_round_trip("EUR/GBP", Decimal(50000), as_of=LONDON_NY)
    eur_bid, eur_ask = open_quote(candles, "EUR/GBP", LONDON_NY)
    assert eur["units_currency"] == "EUR" and eur["price_convention"] == "GBP per 1 EUR"
    assert Decimal(eur["round_trip_loss_gbp"]) == q2(Decimal(50000) * (eur_ask - eur_bid + 2 * slip))
    assert adapter.quote_round_trip("GBP/USD", units, as_of=LONDON_NY) == result


# -- FX rates and conversion -------------------------------------------------


def test_convert_uses_native_quote_direction(adapter, candles):
    gu_bid, gu_ask = open_quote(candles, "GBP/USD", FIXTURE_CLOCK)
    eg_bid, eg_ask = open_quote(candles, "EUR/GBP", FIXTURE_CLOCK)
    gj_bid, gj_ask = open_quote(candles, "GBP/JPY", FIXTURE_CLOCK)
    assert gu_bid < gu_ask and gu_bid > 1  # GBP/USD is USD per 1 GBP
    amount = Decimal(1000)

    # Selling GBP for USD hits the GBP/USD bid; buying GBP back with USD pays the ask.
    usd = adapter.convert(amount, "GBP", "USD", use_side="bid")
    assert usd == q2(amount * gu_bid)
    assert adapter.convert(amount, "GBP", "USD") == q2(amount * (gu_bid + gu_ask) / 2)
    assert adapter.convert(amount, "GBP", "USD", use_side="ask") == q2(amount * gu_ask)
    back = adapter.convert(usd, "USD", "GBP", use_side="bid")
    assert back == q2(usd / gu_ask)
    assert back < amount  # the round trip loses the spread
    assert amount - back == q2(amount - q2(amount * gu_bid) / gu_ask)
    assert adapter.convert(amount, "USD", "GBP") == q2(amount / ((gu_bid + gu_ask) / 2))
    assert adapter.convert(adapter.convert(amount, "GBP", "USD", quantize=False), "USD", "GBP") == amount

    # EUR/GBP is GBP per 1 EUR: EUR -> GBP multiplies by the bid, GBP -> EUR divides by the ask.
    assert adapter.convert(amount, "EUR", "GBP", use_side="bid") == q2(amount * eg_bid)
    assert adapter.convert(amount, "GBP", "EUR", use_side="bid") == q2(amount / eg_ask)
    assert adapter.convert(amount, "GBP", "EUR", use_side="bid") > amount  # one pound buys more than one euro

    # JPY and crosses (triangulated through GBP by the sibling, path reported).
    assert adapter.convert(amount, "GBP", "JPY", use_side="bid") == q2(amount * gj_bid)
    assert adapter.convert(Decimal(100000), "JPY", "GBP", use_side="bid") == q2(Decimal(100000) / gj_ask)
    assert adapter.convert(amount, "EUR", "USD", use_side="bid") == q2(amount * eg_bid * gu_bid)
    assert adapter.convert(amount, "USD", "JPY", use_side="bid") == q2(amount * gj_bid / gu_ask)
    assert adapter.convert(Decimal("-250.50"), "GBP", "USD") == -adapter.convert(Decimal("250.50"), "GBP", "USD")
    assert adapter.convert(Decimal("12.345"), "GBP", "GBP") == Decimal("12.34")  # sibling money quantum, half-even
    assert adapter.convert("1000", "GBP", "USD") == adapter.convert(amount, "GBP", "USD")

    rate = adapter.fx_rate("GBP", "USD")
    assert isinstance(rate, FXRate)
    assert (rate.base, rate.quote, rate.bid, rate.ask) == ("GBP", "USD", gu_bid, gu_ask)
    assert rate.mid == (gu_bid + gu_ask) / 2 and rate.timestamp == FIXTURE_CLOCK
    assert rate.triangulation_path == [] and rate.source_id == "gbp_fx:synthetic_fx_v1"
    inverse = adapter.fx_rate("USD", "GBP")
    assert inverse.triangulation_path == ["GBP/USD"]
    assert inverse.bid == ONE / gu_ask and inverse.ask == ONE / gu_bid and inverse.bid < inverse.ask
    cross = adapter.fx_rate("EUR", "USD")
    assert cross.triangulation_path == ["EUR/GBP", "GBP/USD"]
    assert cross.bid == eg_bid * gu_bid and cross.ask == eg_ask * gu_ask
    assert adapter.fx_rate("USD", "JPY").triangulation_path == ["GBP/USD", "GBP/JPY"]
    assert adapter.fx_rate("USD", "JPY").bid == gj_bid / gu_ask


def test_convert_has_no_look_ahead_and_rejects_stale_quotes(adapter, candles):
    bar_open = datetime(2024, 6, 12, 12, 0, tzinfo=UTC)
    bid, _ = open_quote(candles, "GBP/USD", bar_open)
    row = candles[("GBP/USD", iso(bar_open))]
    assert row["bid_close"] != row["bid_open"]
    for as_of in (bar_open, bar_open + timedelta(hours=3, minutes=59)):
        # Mid-bar the adapter still uses that bar's OPEN quote, never its (future) close.
        assert adapter.convert(Decimal(1000000), "GBP", "USD", as_of=as_of, use_side="bid") == q2(
            Decimal(1000000) * bid
        )
        assert adapter.fx_rate("GBP", "USD", as_of=as_of).timestamp == bar_open

    saturday = datetime(2024, 3, 16, 14, 0, tzinfo=UTC)
    with pytest.raises(StaleData) as stale:
        adapter.convert(Decimal(1000), "GBP", "USD", as_of=saturday)
    assert stale.value.details["stale_age_seconds"]["GBP/USD"] == 18 * 3600  # last bar Friday 20:00Z
    with pytest.raises(StaleData):
        adapter.fx_rate("EUR", "JPY", as_of=datetime(2026, 11, 27, 9, 30, tzinfo=UTC))
    with pytest.raises(MissingFX):
        adapter.convert(Decimal(1000), "GBP", "USD", as_of=datetime(2022, 12, 30, 12, 0, tzinfo=UTC))


def test_missing_pair_is_an_explicit_error_never_zero(adapter):
    for source, target in (("GBP", "CHF"), ("CHF", "GBP"), ("AUD", "CAD"), ("USD", "CHF")):
        with pytest.raises(MissingFX) as missing:
            adapter.convert(Decimal(1000), source, target)
        assert missing.value.code == "MISSING_FX"
        assert missing.value.details["available_pairs"] == ["EUR/GBP", "GBP/JPY", "GBP/USD"]
    with pytest.raises(MissingFX):
        adapter.fx_rate("GBP", "CHF")


def test_convert_with_flagship_fx_rates(adapter):
    stamp = datetime(2026, 11, 27, 9, 29, tzinfo=UTC)
    clock = datetime(2026, 11, 27, 9, 30, tzinfo=UTC)
    chf = FXRate(
        base="GBP",
        quote="CHF",
        bid=Decimal("1.1200"),
        ask=Decimal("1.1210"),
        mid=Decimal("1.1205"),
        timestamp=stamp,
        source_id="test-fixture",
    )
    usd = FXRate(base="GBP", quote="USD", mid=Decimal("1.2500"), timestamp=stamp, source_id="test-reference")
    rates = [chf, usd]
    assert adapter.convert(Decimal(1000), "GBP", "CHF", as_of=clock, use_side="bid", rates=rates) == Decimal("1120.00")
    assert adapter.convert(Decimal(1121), "CHF", "GBP", as_of=clock, use_side="bid", rates=rates) == Decimal("1000.00")
    derived = adapter.fx_rate("CHF", "GBP", as_of=clock, rates=rates)
    assert derived.triangulation_path == ["GBP/CHF"] and derived.timestamp == stamp
    # A mid-only (reference) rate values at mid but is never treated as executable.
    assert adapter.convert(Decimal(1000), "GBP", "USD", as_of=clock, rates=rates) == Decimal("1250.00")
    reference = adapter.fx_rate("GBP", "USD", as_of=clock, rates=rates)
    assert reference.bid is None and reference.ask is None and reference.mid == Decimal("1.2500")
    with pytest.raises(MissingFX):
        adapter.convert(Decimal(1000), "GBP", "USD", as_of=clock, use_side="bid", rates=rates)
    with pytest.raises(MissingFX):
        adapter.convert(Decimal(1000), "GBP", "EUR", as_of=clock, rates=rates)
    with pytest.raises(StaleData):
        adapter.convert(Decimal(1000), "GBP", "CHF", as_of=clock + timedelta(hours=5), rates=rates)
    with pytest.raises(ValidationFailure):  # rate from the future relative to as_of
        adapter.convert(Decimal(1000), "GBP", "CHF", as_of=stamp - timedelta(minutes=1), rates=rates)
    with pytest.raises(ValidationFailure):
        adapter.convert(Decimal(1000), "GBP", "CHF", as_of=clock, rates=[chf, chf])


# -- invalid and unsupported input -------------------------------------------


def test_invalid_conversion_inputs_are_rejected(adapter):
    with pytest.raises(ValidationFailure):
        adapter.convert(1000.0, "GBP", "USD")  # floats never enter Decimal money
    with pytest.raises(ValidationFailure):
        adapter.convert(Decimal("NaN"), "GBP", "USD")
    with pytest.raises(ValidationFailure):
        adapter.convert(Decimal(1000), "GBP", "DOLLARS")
    with pytest.raises(ValidationFailure):
        adapter.convert(Decimal(1000), "GBP", "USD", use_side="last")
    with pytest.raises(ValidationFailure):
        adapter.convert(Decimal(1000), "GBP", "USD", as_of=datetime(2024, 6, 12, 12, 0))  # naive clock
    with pytest.raises(ValidationFailure):
        adapter.fx_rate("GBP", "GBP")
    with pytest.raises(ValidationFailure):
        adapter.convert(Decimal(1000), "GBP", "USD", rates=["GBP/USD=1.25"])


def test_unsupported_and_invalid_strategy_requests(adapter):
    with pytest.raises(CapabilityUnsupported) as unsupported:
        adapter.run_strategy("carry_trade")
    assert unsupported.value.details["supported"] == ["trend_following", "mean_reversion", "hybrid_regime"]
    with pytest.raises(CapabilityUnsupported):
        adapter.run_strategy("trend_following", pairs=["EUR/USD"], **WINDOW)  # no executable candles
    with pytest.raises(ValidationFailure):
        adapter.run_strategy("trend_following", pairs=["GBPUSD"], **WINDOW)
    with pytest.raises(ValidationFailure):
        adapter.run_strategy("trend_following", pairs=[], **WINDOW)
    with pytest.raises(ValidationFailure):
        adapter.run_strategy("trend_following", pairs=["GBP/USD", "gbp_usd"], **WINDOW)
    with pytest.raises(ValidationFailure):
        adapter.run_strategy("trend_following", cost_regime="free_lunch", **WINDOW)
    with pytest.raises(ValidationFailure):
        adapter.run_strategy("trend_following", start=WINDOW["end"], end=WINDOW["start"])
    with pytest.raises(ValidationFailure):
        adapter.run_strategy("trend_following", start=datetime(2024, 1, 1))  # naive
    with pytest.raises(ValidationFailure):
        adapter.run_strategy("trend_following", walk_forward_folds=4, **WINDOW)  # sibling WF spans the full fixture
    with pytest.raises(ValidationFailure):
        adapter.run_strategy("trend_following", walk_forward_folds=99)
    with pytest.raises(MissingMarketData):
        adapter.run_strategy(
            "trend_following",
            start=datetime(2030, 1, 1, tzinfo=UTC),
            end=datetime(2030, 2, 1, tzinfo=UTC),
        )


def test_round_trip_rejections(adapter):
    with pytest.raises(PolicyDenied) as closed:  # Friday 17:00 New York (EDT) = 21:00Z: weekend closure
        adapter.quote_round_trip("GBP/USD", Decimal(100000), as_of=datetime(2024, 3, 15, 21, 0, tzinfo=UTC))
    assert closed.value.details["sibling_code"] == "WEEKEND_MARKET_CLOSED"
    with pytest.raises(PolicyDenied) as capped:  # above the sibling's 150,000 GBP single-pair notional limit
        adapter.quote_round_trip("GBP/USD", Decimal(400000))
    assert capped.value.details["sibling_code"] == "APPROVED_CAPPED"
    with pytest.raises(StaleData):
        adapter.quote_round_trip("GBP/USD", Decimal(100000), as_of=datetime(2024, 3, 16, 14, 0, tzinfo=UTC))
    with pytest.raises(ValidationFailure):
        adapter.quote_round_trip("GBP/USD", Decimal(500))  # below the 1,000-unit micro lot
    with pytest.raises(ValidationFailure):
        adapter.quote_round_trip("GBP/USD", Decimal("1000.5"))
    with pytest.raises(ValidationFailure):
        adapter.quote_round_trip("GBP/USD", 100000.0)
    with pytest.raises(CapabilityUnsupported):
        adapter.quote_round_trip("USD/JPY", Decimal(100000))
