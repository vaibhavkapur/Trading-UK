"""Contract tests for project 16 (FTSE 100 quantitative trading engine).

Required proof: point-in-time universe, costs and out-of-sample metrics.
Every test drives the real sibling ``ftse_quant`` package on its own synthetic
fixture bundle; boundaries, memberships, costs and drawdown are re-derived here
from the fixture CSVs and the fill ledger.
"""

from __future__ import annotations

import csv
import re
from datetime import date, datetime
from decimal import ROUND_HALF_EVEN, Decimal

import pytest

from uk_trading.domain.errors import (
    CapabilityUnsupported,
    IntegrationFailure,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash, file_sha256
from uk_trading.domain.models import IntegrationStatus, StrategyRun
from uk_trading.integrations.research import ftse100
from uk_trading.integrations.research.ftse100 import EquityBacktestAdapter

pytestmark = pytest.mark.sibling

FIXTURE_PARTS = ("fixtures", "synth_ftse100")
FIXTURE_FILES = ("corporate_actions.csv", "memberships.csv", "prices.csv", "provenance.json", "securities.csv")
CENT = Decimal("0.01")
TICK = Decimal("0.0001")
BPS = Decimal(10000)
CUTOFF = date(2022, 6, 15)


def _money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_EVEN)


def _rows(adapter: EquityBacktestAdapter, name: str) -> list[dict[str, str]]:
    path = adapter.fixture_path(*FIXTURE_PARTS, name)
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _members(memberships: list[dict[str, str]], day: str) -> list[str]:
    """Independent half-open [effective_from, effective_to) membership filter."""
    return sorted(
        {
            row["ticker"]
            for row in memberships
            if row["effective_from"] <= day and (not row["effective_to"] or row["effective_to"] > day)
        }
    )


@pytest.fixture(scope="module")
def adapter(settings) -> EquityBacktestAdapter:
    return EquityBacktestAdapter(settings)


@pytest.fixture(scope="module")
def run(adapter) -> StrategyRun:
    return adapter.run_backtest()


@pytest.fixture(scope="module")
def ledger_run(adapter) -> StrategyRun:
    return adapter.run_backtest(include_trades=True)


@pytest.fixture(scope="module")
def check(adapter) -> dict:
    return adapter.point_in_time_check()


@pytest.fixture(scope="module")
def prices(adapter) -> list[dict[str, str]]:
    return _rows(adapter, "prices.csv")


@pytest.fixture(scope="module")
def sessions(prices) -> list[str]:
    return sorted({row["trading_date"] for row in prices})


@pytest.fixture(scope="module")
def memberships(adapter) -> list[dict[str, str]]:
    return _rows(adapter, "memberships.csv")


# -- registry ---------------------------------------------------------------


def test_registry_resolves_adapter(registry):
    assert registry.adapter_class(16) is EquityBacktestAdapter
    instance = registry.get(16)
    assert isinstance(instance, EquityBacktestAdapter)
    assert registry.by_capability("EquityBacktestAdapter") is instance
    descriptor = instance.describe()
    assert descriptor.project_dir == "ftse-100-quantitative-trading-engine"
    assert descriptor.transport == "python-import"
    assert descriptor.status is IntegrationStatus.FIXTURE_VERIFIED
    assert descriptor.operations == ["run_backtest", "point_in_time_check"]


# -- provenance and identity --------------------------------------------------


def test_run_identity_hashes_and_revision(adapter, run, settings):
    files = {
        "/".join(FIXTURE_PARTS + (name,)): file_sha256(adapter.fixture_path(*FIXTURE_PARTS, name))
        for name in FIXTURE_FILES
    }
    files["configs/default_uk_base.json"] = file_sha256(adapter.fixture_path("configs", "default_uk_base.json"))
    assert run.results["dataset_files"] == files
    assert run.dataset_hash == canonical_hash(files)
    assert run.fingerprint == canonical_hash(
        {
            "dataset_hash": run.dataset_hash,
            "parameters": run.parameters,
            "seed": run.seed,
            "results": run.results,
        }
    )
    assert run.run_id == f"16-ftse100-momentum_trend-{run.fingerprint[:16]}"
    assert run.strategy == "ftse100-momentum_trend"
    assert run.project == "ftse-100-quantitative-trading-engine"
    assert run.seed == 42

    head = (settings.siblings / ".git" / "HEAD").read_text(encoding="utf-8").strip()
    expected = head
    if head.startswith("ref:"):
        expected = (settings.siblings / ".git" / head.split(":", 1)[1].strip()).read_text(encoding="utf-8").strip()
    assert run.code_revision == expected
    assert re.fullmatch(r"[0-9a-f]{40}", run.code_revision)

    fixture = run.results["fixture"]
    assert fixture["as_of_utc"] == "2024-12-31T16:30:00Z"
    assert fixture["synthetic"] is True
    assert fixture["licence"] == "SYNTHETIC-CC0-1.0"
    assert fixture["quote_unit"] == "GBP"
    # Sibling README: dataset hash 7ae4e5c0b79fa046, config hash 3ec8461fa938f9db.
    assert fixture["sibling_dataset_hash"] == "7ae4e5c0b79fa046"
    assert run.results["full_period"]["net"]["sibling_config_hash"] == "3ec8461fa938f9db"
    assert "not live returns" in run.results["disclaimer"]
    assert any("GBP per share" in line for line in run.assumptions)
    assert any("1e-6" in line for line in run.assumptions)
    assert run.limitations


# -- train/test boundaries ----------------------------------------------------


def test_boundaries_are_real_non_overlapping_sessions(run, sessions):
    n = len(sessions)
    assert n == 1286 == run.results["fixture"]["sessions"]
    assert run.results["fixture"]["first_session"] == sessions[0] == "2020-01-02"
    assert run.results["fixture"]["last_session"] == sessions[-1] == "2024-12-31"
    train_end_idx, val_end_idx = int(n * 0.50), int(n * 0.75)
    boundaries = run.results["boundaries"]
    assert boundaries["train"] == [sessions[0], sessions[train_end_idx - 1]]
    assert boundaries["validation"] == [sessions[train_end_idx], sessions[val_end_idx - 1]]
    assert boundaries["test"] == [sessions[val_end_idx], sessions[-1]]
    assert boundaries["in_sample"] == [sessions[0], sessions[val_end_idx - 1]]
    assert boundaries["out_of_sample"] == boundaries["test"]

    assert run.train_start == date.fromisoformat(sessions[0])
    assert run.train_end == date.fromisoformat(sessions[val_end_idx - 1]) == date(2023, 9, 27)
    assert run.test_start == date.fromisoformat(sessions[val_end_idx]) == date(2023, 9, 28)
    assert run.test_end == date.fromisoformat(sessions[-1])
    assert run.train_start < run.train_end < run.test_start < run.test_end
    # Consecutive sessions: nothing is skipped or shared between the windows.
    assert sessions.index(run.test_start.isoformat()) == sessions.index(run.train_end.isoformat()) + 1


def test_out_of_sample_metrics(run, sessions):
    oos = run.results["out_of_sample"]
    metrics = oos["net"]["metrics"]
    assert [metrics["start_date"], metrics["end_date"]] == run.results["boundaries"]["test"]
    assert metrics["trading_days"] == len(sessions) - int(len(sessions) * 0.75) == 322
    assert oos["net"]["reconciliation"]["reconciled"] is True
    assert oos["net"]["reconciliation"]["discrepancy_gbp"] == "0.00"

    selection = run.results["selection"]
    grid = run.parameters["sibling_config"]["walk_forward"]
    assert selection["selected_lookback_days"] in grid["candidate_lookbacks"]
    assert selection["selected_top_n"] in grid["candidate_top_n"]
    assert selection["selection_window"] == run.results["boundaries"]["validation"]
    assert selection["selection_window"][1] < oos["start"]

    # Known answers from a real sibling run (rounded by the sibling to 6 / 4 dp).
    assert (selection["selected_lookback_days"], selection["selected_top_n"]) == (126, 10)
    assert selection["validation_sharpe"] == pytest.approx(0.8207, abs=1e-6)
    assert metrics["total_return"] == pytest.approx(0.531834, abs=1e-6)
    assert metrics["sharpe_ratio"] == pytest.approx(2.2779, abs=1e-6)
    assert metrics["max_drawdown"] == pytest.approx(-0.083939, abs=1e-6)
    assert oos["net"]["costs_gbp"]["all_in"] == "43522.82"

    # Net return is the reconciled NAV change on the initial capital.
    recon = oos["net"]["reconciliation"]
    nav_return = Decimal(recon["ending_nav_gbp"]) / Decimal(recon["initial_capital_gbp"]) - 1
    assert float(nav_return) == pytest.approx(metrics["total_return"], abs=1e-6)
    assert Decimal(recon["ending_nav_gbp"]) == Decimal(recon["ending_cash_gbp"]) + Decimal(
        recon["ending_equity_value_gbp"]
    )

    benchmark = oos["benchmark"]
    assert benchmark["reconciled"] is True
    assert benchmark["metrics"]["trading_days"] == 322
    excess = metrics["total_return"] - benchmark["metrics"]["total_return"]
    assert oos["versus_benchmark"]["excess_total_return"] == pytest.approx(excess, abs=2e-6)


# -- point-in-time universe ---------------------------------------------------


def test_point_in_time_universe_matches_dated_memberships(run, memberships, sessions):
    universe = run.results["universe"]
    assert universe["index_name"] == "SYNTH_FTSE100"
    for key, day in (
        ("at_window_start", sessions[0]),
        ("at_in_sample_end", run.train_end.isoformat()),
        ("at_out_of_sample_start", run.test_start.isoformat()),
        ("at_window_end", sessions[-1]),
    ):
        expected = _members(memberships, day)
        assert universe[key] == {"date": day, "count": len(expected), "members": expected}, key

    ever = sorted({ticker for day in sessions for ticker in _members(memberships, day)})
    assert run.universe == ever
    assert universe["ever_members"] == len(ever) == 24
    sizes = [len(_members(memberships, day)) for day in sessions]
    assert (universe["min_members"], universe["max_members"]) == (min(sizes), max(sizes))

    # Survivorship: delisted names stay in the historical universe and leave on their dates.
    assert universe["historical_members_not_in_final_universe"] == ["SYN_CARL", "SYN_DEBN"]
    assert "SYN_CARL" in universe["at_window_start"]["members"]
    assert "SYN_CARL" not in universe["at_in_sample_end"]["members"]
    assert "SYN_DEBN" in _members(memberships, "2023-07-14")
    assert "SYN_DEBN" not in _members(memberships, "2023-07-17")  # effective_to is exclusive
    # SYN_PRUD is demoted on 2023-12-18 and re-promoted on 2024-06-24.
    changes = {(row["ticker"], row["effective_from"], row["effective_to"]) for row in universe["membership_changes"]}
    assert ("SYN_PRUD", "2020-01-02", "2023-12-18") in changes
    assert ("SYN_PRUD", "2024-06-24", None) in changes
    assert ("SYN_HALE", "2022-03-21", None) in changes
    assert "SYN_PRUD" in universe["at_window_end"]["members"]


# -- costs --------------------------------------------------------------------


def test_every_fill_reprices_under_the_uk_cost_model(adapter, ledger_run, prices):
    cost_model = ledger_run.cost_model
    assert cost_model["name"] == "uk_base"
    assert cost_model["currency"] == "GBP"
    half_spread = Decimal(cost_model["half_spread_bps"]) / BPS
    commission_rate = Decimal(cost_model["commission_bps"]) / BPS
    min_commission = Decimal(cost_model["min_commission_gbp"])
    sdrt_rate = Decimal(cost_model["sdrt_bps"]) / BPS
    ptm_levy = Decimal(cost_model["ptm_levy_gbp"])
    ptm_threshold = Decimal(cost_model["ptm_threshold_gbp"])
    assert (half_spread, commission_rate, sdrt_rate) == (Decimal("0.0005"), Decimal("0.0005"), Decimal("0.005"))

    opens = {(row["ticker"], row["trading_date"]): Decimal(row["open"]) for row in prices}
    sdrt_eligible = {row["ticker"]: row["sdrt_eligible"] == "true" for row in _rows(adapter, "securities.csv")}
    assert [ticker for ticker, ok in sdrt_eligible.items() if not ok] == ["SYN_GLEN"]

    trades = ledger_run.results["trades"]
    assert len(trades) == 434
    totals = {key: Decimal(0) for key in ("spread", "commission", "sdrt", "ptm", "notional")}
    exempt_buys = 0
    for trade in trades:
        quantity = Decimal(trade["quantity"])
        reference = Decimal(trade["reference_open_price_gbp"])
        fill_price = Decimal(trade["fill_price_gbp"])
        gross = Decimal(trade["gross_notional_gbp"])
        fees = Decimal(trade["commission_gbp"]) + Decimal(trade["sdrt_gbp"]) + Decimal(trade["ptm_levy_gbp"])
        is_buy = trade["side"] == "BUY"
        if trade["reason"] == "DELISTING_LIQUIDATION":
            # Forced cash settlement: no spread, commission, SDRT or levy.
            assert not is_buy
            assert fill_price == reference
            assert fees == 0 and Decimal(trade["spread_cost_gbp"]) == 0
        else:
            # Next-session execution at the raw open of the execution date.
            assert reference == opens[(trade["ticker"], trade["execution_date"])]
            sign = Decimal(1) if is_buy else Decimal(-1)
            expected_price = (reference * (1 + sign * half_spread)).quantize(TICK, rounding=ROUND_HALF_EVEN)
            assert fill_price == expected_price
            assert gross == _money(fill_price * quantity)
            assert Decimal(trade["spread_cost_gbp"]) == abs(gross - _money(reference * quantity))
            assert Decimal(trade["commission_gbp"]) == _money(max(min_commission, gross * commission_rate))
            charge_sdrt = is_buy and sdrt_eligible[trade["ticker"]]
            assert Decimal(trade["sdrt_gbp"]) == (_money(gross * sdrt_rate) if charge_sdrt else Decimal("0.00"))
            assert Decimal(trade["ptm_levy_gbp"]) == (ptm_levy if gross > ptm_threshold else Decimal("0.00"))
            if is_buy and not sdrt_eligible[trade["ticker"]]:
                exempt_buys += 1
        expected_cash = -(gross + fees) if is_buy else gross - fees
        assert Decimal(trade["net_cash_flow_gbp"]) == expected_cash
        totals["spread"] += Decimal(trade["spread_cost_gbp"])
        totals["commission"] += Decimal(trade["commission_gbp"])
        totals["sdrt"] += Decimal(trade["sdrt_gbp"])
        totals["ptm"] += Decimal(trade["ptm_levy_gbp"])
        totals["notional"] += gross

    net = ledger_run.results["full_period"]["net"]
    costs = net["costs_gbp"]
    assert Decimal(costs["half_spread_slippage"]) == totals["spread"] == Decimal("20090.60")
    assert Decimal(costs["commission"]) == totals["commission"]
    assert Decimal(costs["sdrt_stamp_duty"]) == totals["sdrt"] == Decimal("99246.31")
    assert Decimal(costs["ptm_levy"]) == totals["ptm"]
    explicit = totals["commission"] + totals["sdrt"] + totals["ptm"]
    assert Decimal(costs["explicit_fees"]) == explicit == Decimal(net["metrics"]["total_explicit_costs_gbp"])
    assert Decimal(costs["all_in"]) == explicit + totals["spread"] == Decimal("139921.98")
    assert Decimal(net["metrics"]["total_all_in_costs_gbp"]) == Decimal("139921.98")
    assert Decimal(net["turnover"]["total_traded_notional_gbp"]) == totals["notional"]
    assert costs["fills"] == 434 == costs["buy_fills"] + costs["sell_fills"]
    assert costs["fills_by_reason"]["DELISTING_LIQUIDATION"] == 1
    assert exempt_buys > 0  # SDRT-exempt buys were really exercised
    assert costs["fills_paying_sdrt"] == costs["buy_fills"] - exempt_buys
    assert net["corporate_actions_applied"]["SPLIT"] >= 1
    assert net["corporate_actions_applied"]["DIVIDEND"] >= 1


def test_net_performance_drawdown_and_reconciliation(ledger_run):
    net = ledger_run.results["full_period"]["net"]
    metrics, recon = net["metrics"], net["reconciliation"]
    # Sibling README: momentum_trend 79.26% total return, -23.96% max drawdown, 710.3% turnover.
    assert metrics["total_return"] == pytest.approx(0.792571, abs=1e-6)
    assert metrics["max_drawdown"] == pytest.approx(-0.239559, abs=1e-6)
    assert metrics["annualized_turnover_two_way"] == pytest.approx(7.1026, abs=1e-4)
    assert recon["reconciled"] is True and recon["discrepancy_gbp"] == "0.00"
    assert Decimal(recon["ending_nav_gbp"]) - Decimal(recon["initial_capital_gbp"]) == Decimal(
        recon["total_nav_change_gbp"]
    )

    curve = [(day, Decimal(nav)) for day, nav in ledger_run.results["equity_curve"]]
    assert len(curve) == metrics["trading_days"] == 1286
    initial = Decimal(recon["initial_capital_gbp"])
    assert curve[-1][1] == Decimal(recon["ending_nav_gbp"])
    assert float(curve[-1][1] / initial - 1) == pytest.approx(metrics["total_return"], abs=1e-6)
    peak, worst, trough_day = initial, Decimal(0), None
    for day, nav in curve:
        peak = max(peak, nav)
        drawdown = (nav - peak) / peak
        if drawdown < worst:
            worst, trough_day = drawdown, day
    assert float(worst) == pytest.approx(metrics["max_drawdown"], abs=1e-6)
    assert net["drawdown"]["max_drawdown"] == metrics["max_drawdown"]
    assert net["drawdown"]["episodes"][0]["trough_date"] == trough_day == "2022-10-11"
    assert net["turnover"]["annualized_one_way"] == pytest.approx(metrics["annualized_turnover_two_way"] / 2, abs=1e-4)


def test_cost_regimes_order_net_returns(adapter, run):
    zero = adapter.run_backtest(config_name="zero_cost")
    high = adapter.run_backtest(config_name="high_cost")
    base_full = run.results["full_period"]
    zero_net = zero.results["full_period"]["net"]
    high_net = high.results["full_period"]["net"]

    assert zero.cost_model["name"] == "zero_cost" and high.cost_model["name"] == "high_cost"
    assert zero_net["costs_gbp"]["all_in"] == "0.00"
    # The gross block of the default run is exactly the sibling's zero-cost configuration.
    assert base_full["gross_zero_cost"]["metrics"] == zero_net["metrics"]
    assert zero_net["metrics"]["total_return"] == pytest.approx(0.926221, abs=1e-6)  # README 92.62%
    assert high_net["metrics"]["total_return"] == pytest.approx(0.5508, abs=5e-5)  # README 55.08%
    assert (
        zero_net["metrics"]["total_return"]
        > base_full["net"]["metrics"]["total_return"]
        > high_net["metrics"]["total_return"]
    )
    drag = base_full["cost_drag"]
    assert drag["total_return"] == pytest.approx(0.926221 - 0.792571, abs=2e-6)
    assert Decimal(drag["ending_nav_gbp"]) == Decimal(zero_net["reconciliation"]["ending_nav_gbp"]) - Decimal(
        base_full["net"]["reconciliation"]["ending_nav_gbp"]
    )
    assert Decimal(high_net["costs_gbp"]["all_in"]) > Decimal(base_full["net"]["costs_gbp"]["all_in"])
    assert len({zero.fingerprint, run.fingerprint, high.fingerprint}) == 3
    assert len({zero.dataset_hash, run.dataset_hash, high.dataset_hash}) == 3  # config file is hashed


# -- no look-ahead ------------------------------------------------------------


def test_point_in_time_check_proves_no_lookahead(adapter, check, prices, memberships, sessions):
    before_hashes = {name: file_sha256(adapter.fixture_path(*FIXTURE_PARTS, name)) for name in FIXTURE_FILES}
    again = adapter.point_in_time_check()
    after_hashes = {name: file_sha256(adapter.fixture_path(*FIXTURE_PARTS, name)) for name in FIXTURE_FILES}
    assert before_hashes == after_hashes  # perturbation never touches sibling files
    assert again == check

    cutoff = CUTOFF.isoformat()
    assert check["passed"] is True
    assert check["cutoff"] == cutoff
    assert check["first_perturbed_session"] == min(day for day in sessions if day > cutoff) == "2022-06-16"
    assert check["sessions_compared"] == sum(1 for day in sessions if day <= cutoff)

    actions = _rows(adapter, "corporate_actions.csv")
    perturbation = check["perturbation"]
    assert perturbation["price_multiplier"] == "3.75"
    assert perturbation["bars_perturbed"] == sum(1 for row in prices if row["trading_date"] > cutoff)
    assert perturbation["truncated_bars_removed"] == perturbation["bars_perturbed"] > 10000
    assert perturbation["corporate_actions_removed"] == sum(1 for row in actions if row["ex_date"] > cutoff) > 0
    assert perturbation["memberships_removed"] == sum(1 for row in memberships if row["effective_from"] > cutoff)
    assert perturbation["memberships_removed"] == 2  # SYN_DARK promotion, SYN_PRUD re-promotion
    assert perturbation["memberships_ended_after_cutoff"] == sum(
        1
        for row in memberships
        if row["effective_from"] <= cutoff and (not row["effective_to"] or row["effective_to"] > cutoff)
    )

    baseline, perturbed, truncated = check["baseline"], check["perturbed"], check["truncated"]
    assert baseline["last_bar_in_store"] == perturbed["last_bar_in_store"] == "2024-12-31"
    assert truncated["last_bar_in_store"] == cutoff
    for key in (
        "universe_hash",
        "universe_at_cutoff",
        "signals_at_cutoff_hash",
        "eligible_at_cutoff",
        "rebalance_signals_hash",
        "rebalance_signal_dates",
        "targets_hash",
        "fills_hash",
        "fills",
        "daily_states_hash",
        "nav_at_cutoff_gbp",
        "total_return_to_cutoff",
    ):
        assert baseline[key] == perturbed[key] == truncated[key], key
    assert baseline["universe_at_cutoff"] == _members(memberships, cutoff)
    assert baseline["fills"] > 100 and baseline["rebalance_signal_dates"] >= 24
    assert baseline["eligible_at_cutoff"]  # the comparison is not vacuous
    assert check["universe_unchanged"] and check["signals_unchanged"] and check["results_unchanged"]
    assert check["signals_at_cutoff_unchanged_by_strategy"] == {
        "momentum": True,
        "trend": True,
        "momentum_trend": True,
        "equal_weight": True,
    }

    # Control: the same perturbation does change everything once the replay passes the cut-off.
    control = check["control"]
    assert check["perturbation_effective"] is True
    assert control["replay_end"] == sessions[sessions.index("2022-06-16") + 62]
    assert control["baseline_universe_size_after_cutoff"] == len(_members(memberships, "2022-06-16"))
    assert control["perturbed_universe_size_after_cutoff"] == 0
    assert control["universe_after_cutoff_changed"] and control["results_after_cutoff_changed"]
    assert Decimal(control["perturbed_nav_gbp"]) > 3 * Decimal(control["baseline_nav_gbp"])


def test_point_in_time_check_other_cutoff_and_strategy(adapter, sessions):
    result = adapter.point_in_time_check(cutoff=date(2023, 7, 1), strategy="momentum", price_multiplier="0.2")
    # 2023-07-01 is a Saturday: the last session on or before it is used for signals.
    assert result["last_session_on_or_before_cutoff"] == max(d for d in sessions if d <= "2023-07-01") == "2023-06-30"
    assert result["passed"] is True
    assert result["perturbation"]["price_multiplier"] == "0.2"
    assert result["baseline"]["daily_states_hash"] == result["perturbed"]["daily_states_hash"]
    assert result["baseline"]["fills_hash"] == result["truncated"]["fills_hash"]
    assert "SYN_DEBN" in result["baseline"]["universe_at_cutoff"]  # delists 2023-07-17, after the cut-off
    assert Decimal(result["control"]["perturbed_nav_gbp"]) < Decimal(result["control"]["baseline_nav_gbp"])


# -- determinism --------------------------------------------------------------


def test_runs_are_deterministic(settings, run):
    other = EquityBacktestAdapter(settings).run_backtest()
    assert other.fingerprint == run.fingerprint
    assert other.run_id == run.run_id
    assert other.canonical_hash() == run.canonical_hash()


def test_window_and_strategy_change_the_fingerprint(adapter, run, sessions):
    start, end = date(2021, 1, 4), date(2023, 12, 29)
    windowed = adapter.run_backtest(strategy="momentum", start=start, end=end)
    inside = [day for day in sessions if start.isoformat() <= day <= end.isoformat()]
    assert windowed.results["window"] == {
        "first_session": inside[0],
        "last_session": inside[-1],
        "sessions": len(inside),
    }
    n = len(inside)
    assert windowed.results["boundaries"]["test"] == [inside[int(n * 0.75)], inside[-1]]
    assert windowed.train_start == date.fromisoformat(inside[0])
    assert windowed.train_end < windowed.test_start
    assert windowed.test_end == date.fromisoformat(inside[-1])
    assert windowed.strategy == "ftse100-momentum"
    assert windowed.parameters["start"] == "2021-01-04" and windowed.parameters["end"] == "2023-12-29"
    assert windowed.dataset_hash == run.dataset_hash
    assert windowed.fingerprint != run.fingerprint
    assert windowed.results["full_period"]["net"]["reconciliation"]["reconciled"] is True


def test_walk_forward_folds_are_chronological_and_out_of_sample(adapter, sessions):
    wf = adapter.run_backtest(evaluation="walk_forward")
    folds = wf.results["boundaries"]["folds"]
    assert len(folds) == wf.results["out_of_sample"]["num_folds"] == 7
    for index, fold in enumerate(folds):
        assert fold["train_start"] == sessions[0]  # expanding window
        assert fold["train_end"] < fold["validation_start"] <= fold["validation_end"] < fold["test_start"]
        assert sessions.index(fold["test_end"]) - sessions.index(fold["test_start"]) + 1 == 126
        if index:
            assert folds[index - 1]["test_end"] < fold["test_start"]
    assert folds[0]["train_end"] == sessions[251]
    assert folds[0]["test_start"] == sessions[378]
    assert wf.train_end == date.fromisoformat(folds[0]["validation_end"])
    assert wf.test_start == date.fromisoformat(folds[0]["test_start"])
    assert wf.test_end == date.fromisoformat(folds[-1]["test_end"])
    assert wf.train_end < wf.test_start
    # Sibling README: stitched OOS return 48.25%, Sharpe 0.78; benchmark 40.81%.
    stitched = wf.results["out_of_sample"]["stitched_net"]
    assert stitched["total_return"] == pytest.approx(0.482539, abs=1e-6)
    assert stitched["sharpe_ratio"] == pytest.approx(0.7807, abs=1e-4)
    assert wf.results["out_of_sample"]["stitched_benchmark"]["total_return"] == pytest.approx(0.408085, abs=1e-6)
    compounded = 1.0
    for fold in wf.results["out_of_sample"]["folds"]:
        compounded *= 1.0 + fold["oos_total_return"]
    assert compounded - 1.0 == pytest.approx(stitched["total_return"], abs=1e-3)


# -- invalid and unsupported inputs ---------------------------------------------


@pytest.mark.parametrize("strategy", ["pairs", "", "MOMENTUM", None, 7])
def test_unsupported_strategy_is_rejected(adapter, strategy):
    with pytest.raises(CapabilityUnsupported) as excinfo:
        adapter.run_backtest(strategy=strategy)
    assert excinfo.value.details["supported"] == ["momentum", "trend", "momentum_trend", "equal_weight"]
    with pytest.raises(CapabilityUnsupported):
        adapter.point_in_time_check(strategy=strategy)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"config_name": "live"},
        {"config_name": "../configs/default_uk_base"},
        {"config_name": None},
        {"evaluation": "in_sample"},
        {"start": date(2024, 1, 2), "end": date(2024, 1, 2)},
        {"start": date(2024, 6, 3), "end": date(2023, 6, 1)},
        {"start": "2021-01-04"},
        {"end": datetime(2023, 12, 29, 16, 30)},
        {"start": date(2024, 1, 2)},  # 253 sessions: too few for the 50/25/25 split
        {"start": date(2023, 6, 1), "evaluation": "walk_forward"},  # needs 504 sessions
        {"start": date(2030, 1, 1)},
        {"include_trades": "yes"},
    ],
)
def test_invalid_backtest_inputs_are_rejected(adapter, kwargs):
    with pytest.raises(ValidationFailure):
        adapter.run_backtest(**kwargs)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"cutoff": date(2020, 3, 2)},  # fewer than min_history_days sessions before it
        {"cutoff": date(2024, 12, 31)},  # nothing after it to perturb
        {"cutoff": date(2019, 1, 1)},
        {"cutoff": "2022-06-15"},
        {"cutoff": datetime(2022, 6, 15, 16, 30)},
        {"price_multiplier": "1"},
        {"price_multiplier": "1.000"},
        {"price_multiplier": "0"},
        {"price_multiplier": "-2"},
        {"price_multiplier": "1000"},
        {"price_multiplier": "NaN"},
        {"price_multiplier": "abc"},
        {"price_multiplier": 3.75},
        {"config_name": "unknown"},
    ],
)
def test_invalid_point_in_time_inputs_are_rejected(adapter, kwargs):
    with pytest.raises(ValidationFailure):
        adapter.point_in_time_check(**kwargs)


def test_sibling_failure_is_an_integration_failure(adapter, monkeypatch):
    def broken(*_args, **_kwargs):
        raise RuntimeError("sibling exploded")

    monkeypatch.setattr(ftse100, "run_chronological_split", broken)
    with pytest.raises(IntegrationFailure) as excinfo:
        adapter.run_backtest()
    assert "sibling exploded" in excinfo.value.message
    assert excinfo.value.details["error"] == "RuntimeError"


def test_missing_fixture_is_an_integration_failure(adapter, monkeypatch):
    monkeypatch.setattr(ftse100, "FIXTURE_DIR", ("fixtures", "does_not_exist"))
    with pytest.raises(IntegrationFailure):
        adapter.run_backtest()


# -- self check -----------------------------------------------------------------


def test_self_check_evidence(adapter, run):
    evidence = adapter.self_check()
    assert evidence.project_number == 16
    assert evidence.status is IntegrationStatus.FIXTURE_VERIFIED
    assert evidence.proof == "point-in-time universe, costs and out-of-sample metrics"
    assert "ftse_quant.engine.QuantitativeEngine.run_backtest" in evidence.invoked
    assert "ftse_quant.analytics.walk_forward.run_chronological_split" in evidence.invoked
    summary = evidence.summary
    assert summary["fingerprint"] == run.fingerprint
    assert summary["fixture_clock"] == "2024-12-31T16:30:00Z"
    assert summary["boundaries"]["out_of_sample"] == ["2023-09-28", "2024-12-31"]
    assert summary["universe"]["historical_members_not_in_final_universe"] == ["SYN_CARL", "SYN_DEBN"]
    assert summary["full_period_net"]["costs_gbp"]["sdrt_stamp_duty"] == "99246.31"
    assert summary["full_period_net"]["discrepancy_gbp"] == "0.00"
    assert summary["out_of_sample_net"]["total_return"] == pytest.approx(0.531834, abs=1e-6)
    assert summary["point_in_time_check"]["passed"] is True
    assert evidence.output_sha256 == canonical_hash(summary)
    assert adapter.self_check().output_sha256 == evidence.output_sha256
