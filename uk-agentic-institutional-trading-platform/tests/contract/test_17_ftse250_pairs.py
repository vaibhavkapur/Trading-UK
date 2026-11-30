"""Contract tests for project 17 (FTSE 250 statistical-arbitrage engine).

Required proof: training-only pair selection, borrow costs and held-out test.
Every test drives the real sibling ``ftse250_statarb`` package on its own
synthetic fixture bundle; arithmetic is re-derived here from the fixture CSVs.
"""

from __future__ import annotations

import csv
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal

import pytest

from uk_trading.domain.errors import ValidationFailure
from uk_trading.domain.hashing import canonical_hash, file_sha256
from uk_trading.domain.models import IntegrationStatus, StrategyRun
from uk_trading.integrations.research.ftse250_pairs import PairsResearchAdapter

pytestmark = pytest.mark.sibling

FIXTURE_PARTS = ("fixtures", "ftse250_synthetic_v1")
SELECTED = ["CRFT/DRVN", "FNHV/GRNT", "ALBN/BRMR", "ALBN/DRVN", "ALBN/CRFT"]
CENT = Decimal("0.01")


@pytest.fixture(scope="module")
def adapter(settings) -> PairsResearchAdapter:
    return PairsResearchAdapter(settings)


@pytest.fixture(scope="module")
def run(adapter) -> StrategyRun:
    return adapter.run_pairs_research()


@pytest.fixture(scope="module")
def check(adapter) -> dict:
    return adapter.training_only_selection_check()


@pytest.fixture(scope="module")
def bars(adapter) -> dict[tuple[str, str], dict[str, str]]:
    path = adapter.fixture_path(*FIXTURE_PARTS, "market_bars.csv")
    with path.open("r", encoding="utf-8", newline="") as handle:
        return {(row["trade_date"], row["symbol"]): row for row in csv.DictReader(handle)}


@pytest.fixture(scope="module")
def borrow_fees(adapter) -> dict[tuple[str, str], Decimal]:
    path = adapter.fixture_path(*FIXTURE_PARTS, "borrow_quotes.csv")
    with path.open("r", encoding="utf-8", newline="") as handle:
        return {
            (row["trade_date"], row["symbol"]): Decimal(row["borrow_fee_bps"])
            for row in csv.DictReader(handle)
        }


@pytest.fixture(scope="module")
def sessions(bars) -> list[str]:
    return sorted({trade_date for trade_date, _ in bars})


# -- registry ---------------------------------------------------------------


def test_registry_resolves_adapter(registry):
    assert registry.adapter_class(17) is PairsResearchAdapter
    instance = registry.get(17)
    assert isinstance(instance, PairsResearchAdapter)
    assert registry.by_capability("PairsResearchAdapter") is instance
    descriptor = instance.describe()
    assert descriptor.project_dir == "ftse-250-statistical-arbitrage-engine"
    assert descriptor.transport == "python-import"
    assert descriptor.status is IntegrationStatus.FIXTURE_VERIFIED
    assert descriptor.operations == ["run_pairs_research", "training_only_selection_check"]


# -- held-out test ----------------------------------------------------------


def test_train_and_test_windows_are_real_adjacent_fixture_sessions(run, sessions):
    assert len(sessions) == 420
    assert run.results["fixture"]["sessions"] == 420
    assert run.results["fixture"]["as_of"] == "2025-08-28T16:30:00+00:00"
    assert run.results["fixture"]["synthetic"] is True
    # 160 training sessions, then every remaining session is held out.
    assert run.train_start == date.fromisoformat(sessions[0]) == date(2024, 1, 2)
    assert run.train_end == date.fromisoformat(sessions[159]) == date(2024, 8, 16)
    assert run.test_start == date.fromisoformat(sessions[160]) == date(2024, 8, 19)
    assert run.test_end == date.fromisoformat(sessions[-1]) == date(2025, 8, 28)
    assert run.train_end < run.test_start
    assert run.parameters["train_days"] == 160
    assert run.parameters["test_days"] == 260

    curve = run.results["equity_curve"]
    assert [day for day, _ in curve] == sessions[160:]
    assert curve[-1][1] == run.results["out_of_sample"]["ending_equity_gbp"]

    # Signals need one bar of delay, so no fill can happen on or before the cut-off.
    for trade in run.results["trades"]:
        assert trade["entry_date"] > run.test_start.isoformat()
        assert trade["entry_date"] < trade["exit_date"] <= run.test_end.isoformat()


def test_selection_is_reported_for_the_training_window_only(run):
    selection = run.results["selection"]
    assert selection["train_start"] == "2024-01-02"
    assert selection["train_end"] == "2024-08-16"
    assert selection["candidates_tested"] == 13
    assert selection["selected_pairs"] == SELECTED
    assert selection["traded_pairs"] == SELECTED
    assert len(selection["rejected_pairs"]) == 8
    assert selection["selection_hash"] == canonical_hash(selection["candidates"])
    for row in selection["candidates"]:
        assert row["train_end"] == "2024-08-16"
        assert row["n_obs"] == 160
        assert row["backend"] == "pure_python"
        assert row["selected"] is (row["rejection_reasons"] == [])
    # Only pairs that were selected on training data are ever traded.
    assert {trade["pair"] for trade in run.results["trades"]} <= set(SELECTED)
    assert run.universe == sorted(run.universe) and len(run.universe) == 12


def test_benjamini_hochberg_adjustment_recomputed_independently(run):
    rows = run.results["selection"]["candidates"]
    raw = sorted(row["adf_pvalue"] for row in rows)
    count = len(raw)
    expected: dict[float, float] = {}
    running = 1.0
    for rank in range(count, 0, -1):
        running = min(running, raw[rank - 1] * count / rank)
        expected[raw[rank - 1]] = running
    for row in rows:
        assert row["adjusted_pvalue"] == pytest.approx(expected[row["adf_pvalue"]], abs=1e-9)
        if row["selected"]:
            assert row["adf_pvalue"] <= 0.05
            assert row["adjusted_pvalue"] <= 0.10
            assert 0.1 < row["beta"] < 5.0
            assert 2.0 <= row["half_life_days"] <= 45.0


# -- training-only selection ------------------------------------------------


def test_perturbing_test_period_data_does_not_change_selection(check, run):
    assert check["cut_off"] == "2024-08-16"
    assert check["first_perturbed_date"] == "2024-08-19"
    # 12 symbols x 260 held-out sessions of bars and borrow quotes were corrupted.
    assert check["perturbation"]["bars_perturbed"] == 12 * 260
    assert check["perturbation"]["borrow_quotes_perturbed"] == 12 * 260
    assert check["perturbation"]["memberships_perturbed"] == 12
    assert check["perturbation"]["price_multiplier"] == "10"

    baseline, perturbed, truncated = check["baseline"], check["perturbed"], check["truncated"]
    assert baseline["selected_pairs"] == SELECTED
    assert perturbed["selected_pairs"] == SELECTED
    assert truncated["selected_pairs"] == SELECTED
    assert perturbed["selection_hash"] == baseline["selection_hash"]
    assert truncated["selection_hash"] == baseline["selection_hash"]
    assert perturbed["frozen_parameters"] == baseline["frozen_parameters"]
    assert truncated["frozen_parameters"] == baseline["frozen_parameters"]
    assert set(baseline["frozen_parameters"]) == set(SELECTED)
    # The truncated store genuinely cannot see the future; the others can.
    assert truncated["last_trading_date_visible"] == "2024-08-16"
    assert perturbed["last_trading_date_visible"] == "2025-08-28"
    # Causal rolling hedge ratios / z-scores up to the cut-off are untouched too.
    assert baseline["rolling_estimates_count"] == 5 * (160 - 60)
    assert perturbed["rolling_estimates_hash"] == baseline["rolling_estimates_hash"]
    assert truncated["rolling_estimates_hash"] == baseline["rolling_estimates_hash"]
    assert check["selection_unchanged"] is True
    assert check["rolling_estimates_unchanged"] is True
    assert check["passed"] is True

    # Same frozen selection as the research run itself.
    assert baseline["selection_hash"] == run.results["selection"]["selection_hash"]
    assert check["frozen_config_fingerprint"] == run.results["config_fingerprint"]
    assert check["dataset_hash"] == run.dataset_hash


def test_perturbation_control_reaches_the_out_of_sample_engine(check, run):
    """The corrupted test period must change test results, or the check proves nothing."""
    control = check["control"]
    oos = run.results["out_of_sample"]
    assert control["baseline_net_pnl_gbp"] == oos["net_pnl_gbp"]
    assert control["baseline_trades"] == oos["total_trades"] == 29
    # With every locate withdrawn and liquidity cut, no pair can be opened.
    assert control["perturbed_trades"] == 0
    assert control["perturbed_net_pnl_gbp"] == "0.00"
    assert control["perturbed_blocked_entries"] > 0
    assert control["test_results_changed"] is True


def test_selection_does_not_depend_on_the_length_of_the_test_window(adapter, run):
    short = adapter.run_pairs_research(test_days=60)
    assert short.train_end == run.train_end
    assert short.test_start == run.test_start
    assert short.test_end == date(2024, 11, 11)
    assert short.results["selection"]["selection_hash"] == run.results["selection"]["selection_hash"]
    assert short.fingerprint != run.fingerprint
    # Known answer: this is the sibling's first walk-forward fold.
    fold_one = run.results["sibling_evaluation"]["walk_forward"]["folds"][0]
    assert fold_one["test_end"] == "2024-11-11"
    assert short.results["out_of_sample"]["net_pnl_gbp"] == fold_one["net_pnl_gbp"] == "-2976.89"
    assert short.results["out_of_sample"]["total_trades"] == fold_one["total_trades"] == 9


def test_check_never_writes_to_the_sibling_fixture(adapter, run, check):
    for relative, digest in run.results["dataset_files"].items():
        assert file_sha256(adapter.project_path / relative) == digest
    assert len(run.results["dataset_files"]) == 7
    assert run.dataset_hash == canonical_hash(run.results["dataset_files"])


# -- borrow costs and constraints -------------------------------------------


def test_borrow_accrual_recomputed_from_fixture_quotes(run, bars, borrow_fees, sessions):
    """|short shares| x raw close x fee_bps/10000/365 per session held, rounded to 0.01."""
    trades = run.results["trades"]
    assert len(trades) == 29
    total = Decimal(0)
    for trade in trades:
        short_leg = trade["short_leg"]
        assert short_leg in trade["pair"].split("/")
        assert trade["short_shares"] > 0
        expected = Decimal(0)
        for day in sessions:
            if trade["entry_date"] <= day < trade["exit_date"]:
                notional = Decimal(trade["short_shares"]) * Decimal(bars[(day, short_leg)]["raw_close_gbp"])
                daily = notional * borrow_fees[(day, short_leg)] / Decimal(10000) / Decimal(365)
                expected += daily.quantize(CENT, rounding=ROUND_HALF_EVEN)
        assert Decimal(trade["borrow_costs_gbp"]) == expected, trade
        assert expected > 0
        total += expected
    oos = run.results["out_of_sample"]
    assert total == Decimal(oos["borrow_costs_gbp"]) == Decimal("88.63")
    assert run.results["borrow"]["total_borrow_costs_gbp"] == "88.63"
    assert run.results["borrow"]["trades_with_borrow_cost"] == 29
    assert run.cost_model["borrow"]["day_count_basis"] == 365


def test_net_pnl_reconciles_to_gross_less_costs_and_borrow(run):
    oos = run.results["out_of_sample"]
    assert oos["open_pairs_at_end"] == 0
    gross = Decimal(oos["gross_pnl_gbp"])
    costs = Decimal(oos["transaction_costs_gbp"])
    borrow = Decimal(oos["borrow_costs_gbp"])
    net = Decimal(oos["net_pnl_gbp"])
    assert gross - costs - borrow == net == Decimal("706.62")
    assert Decimal(oos["ending_equity_gbp"]) - Decimal(oos["initial_capital_gbp"]) == net
    assert costs == sum(Decimal(t["transaction_costs_gbp"]) for t in run.results["trades"])
    # Costs matter: the frozen selection grosses 16,339.83 but nets only 706.62.
    assert (gross, costs) == (Decimal("16339.83"), Decimal("15544.58"))
    assert oos["baseline_no_trade_net_pnl_gbp"] == "0.00"
    assert oos["excess_vs_no_trade_gbp"] == oos["net_pnl_gbp"]


def test_transaction_costs_match_commission_and_stamp_duty_model(run, bars):
    """2 bps commission on all four fills plus 50 bps SDRT on the two buys.

    Fills are at the raw open adjusted for spread/impact slippage, which the
    sibling does not expose per fill, so the open-price estimate is held to 0.5%.
    """
    assert run.cost_model["commission_bps"] == "2.0"
    assert run.cost_model["stamp_duty_bps"] == "50.0"
    checked = 0
    for trade in run.results["trades"]:
        if trade["had_leg_risk_recovery"]:
            continue  # recovery unwinds add fills the estimate does not model
        leg_a, leg_b = trade["pair"].split("/")
        entry_a = abs(trade["shares_a"]) * Decimal(bars[(trade["entry_date"], leg_a)]["raw_open_gbp"])
        entry_b = abs(trade["shares_b"]) * Decimal(bars[(trade["entry_date"], leg_b)]["raw_open_gbp"])
        exit_a = abs(trade["shares_a"]) * Decimal(bars[(trade["exit_date"], leg_a)]["raw_open_gbp"])
        exit_b = abs(trade["shares_b"]) * Decimal(bars[(trade["exit_date"], leg_b)]["raw_open_gbp"])
        long_a = trade["shares_a"] > 0
        bought = (entry_a + exit_b) if long_a else (entry_b + exit_a)
        estimate = (entry_a + entry_b + exit_a + exit_b) * Decimal("0.0002") + bought * Decimal("0.005")
        reported = Decimal(trade["transaction_costs_gbp"])
        assert abs(reported - estimate) / estimate < Decimal("0.005"), trade
        checked += 1
    assert checked == 28


def test_borrow_constraints_reject_pairs_on_training_data(adapter, run):
    borrow = run.results["borrow"]
    assert borrow["require_locate"] is True
    assert borrow["max_borrow_fee_bps"] == "250.0"
    assert set(borrow["training_rejections"]) == {"HLTN/IVRY", "HLTN/JNSN", "IVRY/JNSN"}
    assert "HLTN:unreliable_borrow_locate:35%<80%" in borrow["training_rejections"]["HLTN/IVRY"]
    assert "HLTN:excessive_borrow_fee:420.00bps>250.0bps" in borrow["training_rejections"]["HLTN/IVRY"]
    # HLTN/IVRY is statistically cointegrated in-sample yet is not tradable.
    row = next(r for r in run.results["selection"]["candidates"] if r["pair"] == "HLTN/IVRY")
    assert row["adf_pvalue"] < 0.05 and row["adjusted_pvalue"] < 0.10
    assert row["selected"] is False
    with pytest.raises(ValidationFailure) as excinfo:
        adapter.run_pairs_research(pairs=["HLTN/IVRY"])
    assert "rejected on training data" in excinfo.value.message
    assert any("borrow" in reason for reason in excinfo.value.details["rejection_reasons"])


# -- known answers against the sibling's documented demo ---------------------


def test_pair_filter_reproduces_sibling_stable_pair_replay(adapter):
    stable = adapter.run_pairs_research(pairs=["ALBN/BRMR", "FNHV/GRNT"])
    oos = stable.results["out_of_sample"]
    assert stable.parameters["pairs"] == ["ALBN/BRMR", "FNHV/GRNT"]
    assert sorted(stable.results["selection"]["traded_pairs"]) == ["ALBN/BRMR", "FNHV/GRNT"]
    # Figures published in the sibling README for the same replay.
    assert oos["total_trades"] == 21
    assert oos["gross_pnl_gbp"] == "22367.57"
    assert oos["transaction_costs_gbp"] == "11236.62"
    assert oos["borrow_costs_gbp"] == "73.89"
    assert oos["net_pnl_gbp"] == "11057.06"
    assert (oos["leg_risk_alerts"], oos["leg_risk_recoveries"]) == (1, 1)


def test_sibling_walk_forward_folds_are_out_of_sample(run):
    walk_forward = run.results["sibling_evaluation"]["walk_forward"]
    folds = walk_forward["folds"]
    assert len(folds) == 4
    previous_test_end = ""
    for fold in folds:
        assert fold["train_start"] < fold["train_end"] < fold["test_start"] < fold["test_end"]
        assert fold["test_start"] > previous_test_end
        previous_test_end = fold["test_end"]
    assert sum(Decimal(f["net_pnl_gbp"]) for f in folds) == Decimal(walk_forward["aggregate_net_pnl_gbp"])
    assert sum(Decimal(f["borrow_costs_gbp"]) for f in folds) == Decimal(
        walk_forward["aggregate_borrow_costs_gbp"]
    )
    assert walk_forward["aggregate_net_pnl_gbp"] == "6367.38"
    assert walk_forward["aggregate_trades"] == 22
    # The losing first fold is published, not hidden.
    assert Decimal(folds[0]["net_pnl_gbp"]) < 0
    sensitivity = {
        row["method"]: row["selected_count"]
        for row in run.results["sibling_evaluation"]["multiple_testing_sensitivity"]
    }
    assert sensitivity == {"none": 5, "benjamini_hochberg": 5, "bonferroni": 1}


# -- determinism ------------------------------------------------------------


def test_run_is_deterministic_and_fingerprinted(adapter, run, settings):
    again = PairsResearchAdapter(settings).run_pairs_research()
    assert again.fingerprint == run.fingerprint
    assert again.run_id == run.run_id == f"17-ftse250-pairs-statarb-{run.fingerprint[:16]}"
    assert again.canonical_hash() == run.canonical_hash()
    assert run.fingerprint == canonical_hash(
        {
            "dataset_hash": run.dataset_hash,
            "parameters": run.parameters,
            "seed": run.seed,
            "results": run.results,
        }
    )
    assert run.seed == 20250250
    assert run.project == "ftse-250-statistical-arbitrage-engine"
    assert len(run.code_revision) == 40 or run.code_revision == "unknown"
    assert run.assumptions and run.limitations
    # Different parameters must not collide.
    bonferroni = adapter.run_pairs_research(multiple_testing_method="bonferroni")
    assert bonferroni.fingerprint != run.fingerprint
    assert bonferroni.results["selection"]["selected_pairs"] == ["CRFT/DRVN"]


def test_selection_check_is_deterministic(adapter, check):
    assert canonical_hash(adapter.training_only_selection_check()) == canonical_hash(check)


# -- invalid and unsupported input ------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        {"config_name": "live"},
        {"config_name": "../configs/default"},
        {"train_days": 100},  # below the sibling's 120-session minimum overlap
        {"train_days": 419},  # leaves a single held-out session
        {"train_days": True},
        {"train_days": "160"},
        {"test_days": 1},
        {"test_days": 261},  # only 260 sessions are held out
        {"multiple_testing_method": "holm"},
        {"pairs": []},
        {"pairs": "ALBN/BRMR"},
        {"pairs": ["ALBN-BRMR"]},
        {"pairs": ["ALBN/ZZZZ"]},
        {"pairs": ["ALBN/FNHV"]},  # cross-sector: never a training candidate
        {"pairs": ["ALBN/BRMR", "ALBN/BRMR"]},
    ],
)
def test_invalid_research_inputs_are_rejected(adapter, kwargs):
    with pytest.raises(ValidationFailure):
        adapter.run_pairs_research(**kwargs)


@pytest.mark.parametrize("multiplier", ["1", "0", "-10", "1e9", "abc", "NaN"])
def test_invalid_perturbation_is_rejected(adapter, multiplier):
    with pytest.raises(ValidationFailure):
        adapter.training_only_selection_check(price_multiplier=multiplier)


def test_non_string_perturbation_is_rejected(adapter):
    with pytest.raises(ValidationFailure):
        adapter.training_only_selection_check(price_multiplier=10.0)  # type: ignore[arg-type]


# -- self check -------------------------------------------------------------


def test_self_check_evidence(adapter, run):
    evidence = adapter.self_check()
    assert evidence.project_number == 17
    assert evidence.status is IntegrationStatus.FIXTURE_VERIFIED
    assert evidence.proof == "training-only pair selection, borrow costs and held-out test"
    assert "ftse250_statarb.research.selection.select_pairs_on_training_window" in evidence.invoked
    assert "ftse250_statarb.backtest.engine.PairsBacktestEngine.run" in evidence.invoked
    summary = evidence.summary
    assert summary["fingerprint"] == run.fingerprint
    assert summary["train_window"] == ["2024-01-02", "2024-08-16"]
    assert summary["test_window"] == ["2024-08-19", "2025-08-28"]
    assert summary["selected_pairs"] == SELECTED
    assert summary["oos_borrow_costs_gbp"] == "88.63"
    assert summary["oos_net_pnl_gbp"] == "706.62"
    assert summary["selection_check"]["selection_unchanged"] is True
    assert summary["selection_check"]["test_results_changed"] is True
    assert evidence.output_sha256 == canonical_hash(summary)
    assert adapter.self_check().output_sha256 == evidence.output_sha256
