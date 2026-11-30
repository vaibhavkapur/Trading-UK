"""Project 16 adapter: FTSE 100 large-cap equity backtesting.

Translates the sibling ``ftse_quant`` package into flagship ``StrategyRun``
evidence. The adapter owns no signal, portfolio, cost or accounting logic:
the point-in-time store, the lagged momentum/trend pipeline, the next-session
fill simulator, the UK cost model (half-spread, commission, SDRT, PTM levy)
and the chronological / walk-forward evaluation are all the sibling's. The
adapter only

* picks one of the sibling's checked-in JSON configurations and its synthetic
  fixture bundle,
* asks the sibling for a full-period net replay, a zero-cost replay of the same
  configuration and an out-of-sample evaluation,
* reshapes the outcome (exact GBP amounts as decimal strings, analytics as the
  sibling's own rounded floats) and fingerprints it, and
* proves "no look-ahead" by re-running the sibling on in-memory copies of the
  dataset whose post-cut-off prices, corporate actions and index memberships
  have been rewritten or deleted.

Synthetic, offline research only: results are engineering diagnostics and
never expected returns.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Optional, Sequence

from ftse_quant.analytics.walk_forward import (
    ChronologicalSplitReport,
    WalkForwardReport,
    run_chronological_split,
    run_walk_forward,
)
from ftse_quant.config import BacktestConfig, CostConfig
from ftse_quant.data.store import PointInTimeStore
from ftse_quant.data.synthetic import SyntheticDataset, load_dataset_from_fixtures
from ftse_quant.data.validation import validate_dataset
from ftse_quant.engine import BacktestResult, QuantitativeEngine
from ftse_quant.models import Fill
from ftse_quant.signals.pipeline import SUPPORTED_STRATEGIES, SignalPipeline

from uk_trading.domain.errors import (
    CapabilityUnsupported,
    IntegrationFailure,
    ModeViolation,
    PlatformError,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash, file_sha256
from uk_trading.domain.models import AdapterEvidence, StrategyRun
from uk_trading.integrations.base import IntegrationAdapter

STRATEGY_PREFIX = "ftse100"

# Sibling configurations the adapter may run (file names under ``configs/``).
SUPPORTED_CONFIGS: dict[str, str] = {
    "default_uk_base": "default_uk_base.json",
    "high_cost": "high_cost.json",
    "zero_cost": "zero_cost.json",
}
EVALUATIONS: tuple[str, ...] = ("chronological_split", "walk_forward")
FIXTURE_DIR: tuple[str, ...] = ("fixtures", "synth_ftse100")
FIXTURE_FILES: tuple[str, ...] = (
    "corporate_actions.csv",
    "memberships.csv",
    "prices.csv",
    "provenance.json",
    "securities.csv",
)
OFFLINE_MODE = "offline_simulation"
# The sibling refuses a chronological split on fewer sessions than this.
MIN_SPLIT_SESSIONS = 300
# Fixed correlation id: the sibling would otherwise mint a uuid per run.
CORRELATION_ID = "flagship-16"
# Default cut-off of the sibling's own anti-look-ahead test.
DEFAULT_CUTOFF = date(2022, 6, 15)
DEFAULT_PRICE_MULTIPLIER = "3.75"
CONTROL_SESSIONS_AFTER_CUTOFF = 63
PERTURBATION_REASON = "FLAGSHIP_LOOKAHEAD_PERTURBATION"

DISCLAIMER = (
    "Synthetic offline simulation on the sibling's fixture bundle. Results are engineering "
    "diagnostics, not live returns, not investment advice, and imply no broker or market connectivity."
)


def _sibling_revision(sibling_root: Path) -> str:
    """Trading-UK HEAD commit read from .git with pathlib only (no subprocess)."""
    git_dir = sibling_root / ".git"
    try:
        head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref:"):
            return head or "unknown"
        ref = head.split(":", 1)[1].strip()
        ref_file = git_dir / ref
        if ref_file.is_file():
            return ref_file.read_text(encoding="utf-8").strip() or "unknown"
        packed = git_dir / "packed-refs"
        if packed.is_file():
            for line in packed.read_text(encoding="utf-8").splitlines():
                if line.endswith(" " + ref):
                    return line.split(" ", 1)[0]
    except OSError:
        pass
    return "unknown"


def _gbp(value: Decimal) -> str:
    """Exact GBP amount as a decimal string (the sibling already rounds to 0.01)."""
    return str(value)


def _repr_hash(value: Any) -> str:
    """SHA-256 of ``repr`` for sibling dataclass tuples (Decimal/date/float safe, exact)."""
    return hashlib.sha256(repr(value).encode("utf-8")).hexdigest()


def _cost_breakdown(fills: Sequence[Fill]) -> dict[str, Any]:
    """Sum the sibling's per-fill cost components (aggregation only, exact Decimal)."""
    zero = Decimal("0.00")
    spread = sum((f.costs.spread_cost for f in fills), zero)
    commission = sum((f.costs.commission for f in fills), zero)
    sdrt = sum((f.costs.sdrt_tax for f in fills), zero)
    ptm = sum((f.costs.ptm_levy for f in fills), zero)
    by_reason: dict[str, int] = {}
    for fill in fills:
        by_reason[fill.reason.value] = by_reason.get(fill.reason.value, 0) + 1
    return {
        "half_spread_slippage": _gbp(spread),
        "commission": _gbp(commission),
        "sdrt_stamp_duty": _gbp(sdrt),
        "ptm_levy": _gbp(ptm),
        "explicit_fees": _gbp(commission + sdrt + ptm),
        "all_in": _gbp(spread + commission + sdrt + ptm),
        "fills": len(fills),
        "buy_fills": sum(1 for f in fills if f.side.value == "BUY"),
        "sell_fills": sum(1 for f in fills if f.side.value == "SELL"),
        "fills_paying_sdrt": sum(1 for f in fills if f.costs.sdrt_tax > zero),
        "fills_paying_ptm_levy": sum(1 for f in fills if f.costs.ptm_levy > zero),
        "fills_by_reason": dict(sorted(by_reason.items())),
    }


def _result_block(result: BacktestResult) -> dict[str, Any]:
    """One sibling ``BacktestResult`` as JSON-safe data (net of all modelled costs)."""
    recon = result.simulation.reconciliation
    violations: dict[str, int] = {}
    for violation in result.simulation.violations:
        violations[violation.rule_name] = violations.get(violation.rule_name, 0) + 1
    actions: dict[str, int] = {}
    for line in result.simulation.corporate_action_log:
        parts = line.split()
        kind = parts[1] if len(parts) > 1 else "UNKNOWN"
        actions[kind] = actions.get(kind, 0) + 1
    metrics = result.metrics.to_dict()
    return {
        "metrics": metrics,
        "turnover": {
            "annualized_two_way": metrics["annualized_turnover_two_way"],
            "annualized_one_way": metrics["annualized_turnover_one_way"],
            "total_traded_notional_gbp": _gbp(recon.total_traded_notional),
        },
        "drawdown": {
            "max_drawdown": metrics["max_drawdown"],
            "max_drawdown_duration_days": metrics["max_drawdown_duration_days"],
            "episodes": [episode.to_dict() for episode in result.drawdown_episodes],
        },
        "costs_gbp": _cost_breakdown(result.simulation.fills),
        "reconciliation": {
            "initial_capital_gbp": _gbp(recon.initial_capital),
            "ending_nav_gbp": _gbp(recon.ending_nav),
            "ending_cash_gbp": _gbp(recon.ending_cash),
            "ending_equity_value_gbp": _gbp(recon.ending_equity_value),
            "total_nav_change_gbp": _gbp(recon.total_nav_change),
            "realized_pnl_gbp": _gbp(recon.realized_pnl),
            "unrealized_pnl_gbp": _gbp(recon.unrealized_pnl),
            "total_dividends_gbp": _gbp(recon.total_dividends),
            "total_explicit_costs_gbp": _gbp(recon.total_explicit_costs),
            "total_spread_costs_gbp": _gbp(recon.total_spread_costs),
            "discrepancy_gbp": _gbp(recon.discrepancy_gbp),
            "reconciled": recon.reconciled,
        },
        "control_violations": dict(sorted(violations.items())),
        "corporate_actions_applied": dict(sorted(actions.items())),
        "sibling_config_hash": result.config_hash,
    }


def _fill_to_dict(fill: Fill) -> dict[str, Any]:
    """Sibling fill without its correlation/client-order ids (prices and amounts in GBP)."""
    return {
        "fill_id": fill.fill_id,
        "ticker": fill.ticker,
        "side": fill.side.value,
        "quantity": fill.quantity,
        "execution_date": fill.execution_date.isoformat(),
        "execution_timestamp_utc": fill.execution_timestamp_utc,
        "reference_open_price_gbp": str(fill.reference_open_price),
        "fill_price_gbp": str(fill.fill_price),
        "gross_notional_gbp": _gbp(fill.gross_notional),
        "spread_cost_gbp": _gbp(fill.costs.spread_cost),
        "commission_gbp": _gbp(fill.costs.commission),
        "sdrt_gbp": _gbp(fill.costs.sdrt_tax),
        "ptm_levy_gbp": _gbp(fill.costs.ptm_levy),
        "net_cash_flow_gbp": _gbp(fill.net_cash_flow),
        "reason": fill.reason.value,
    }


class EquityBacktestAdapter(IntegrationAdapter):
    project_number = 16
    project_dir = "ftse-100-quantitative-trading-engine"
    capability = "EquityBacktestAdapter"
    responsibility = "Large-cap equity backtesting"
    required_proof = "point-in-time universe, costs and out-of-sample metrics"
    operations = ["run_backtest", "point_in_time_check"]
    limitations = [
        "runs only from the sibling's synthetic fixture bundle (24 SYN_* names, 2020-01-02..2024-12-31); "
        "flagship instruments, quotes and snapshots cannot be injected and no venue_ids key is used",
        "fixture clock is 2024-12-31T16:30:00Z, not the flagship scenario clock",
        "sibling prices are GBP per share (not GBX); every amount is GBP",
        "long-only cash account: no shorting, leverage, financing, market impact or intraday liquidity model",
        "the sibling's 'train' window only supplies signal history; lookback_days/top_n are chosen on the "
        "validation window, so train_* covers train+validation (everything in-sample)",
        "the full-period replay uses the configured (not validation-selected) parameters over the whole "
        "fixture and is descriptive only; the out-of-sample block is the held-out evidence",
        "gross figures come from a separate zero-cost replay, so net is not gross minus reported costs",
        "dividends are credited on ex-date; fills are complete at the next-session open +/- half-spread",
    ]

    # -- sibling inputs ----------------------------------------------------

    def _dataset_files(self, config_name: str) -> dict[str, str]:
        files = {
            "/".join(FIXTURE_DIR + (name,)): file_sha256(self.fixture_path(*FIXTURE_DIR, name))
            for name in FIXTURE_FILES
        }
        config_file = SUPPORTED_CONFIGS[config_name]
        files[f"configs/{config_file}"] = file_sha256(self.fixture_path("configs", config_file))
        return dict(sorted(files.items()))

    def _load_dataset(self) -> SyntheticDataset:
        fixtures_dir = self.fixture_path(*FIXTURE_DIR)
        for name in FIXTURE_FILES:
            self.fixture_path(*FIXTURE_DIR, name)
        try:
            dataset = load_dataset_from_fixtures(fixtures_dir)
            report = validate_dataset(dataset)
        except (OSError, ValueError, KeyError, InvalidOperation) as exc:
            raise IntegrationFailure(
                f"{self.capability}: sibling fixture bundle could not be loaded: {exc}",
                details={"project": self.project_dir},
            ) from exc
        if not report.passed:
            raise IntegrationFailure(
                f"{self.capability}: sibling dataset validation failed",
                details={"errors": list(report.errors[:5])},
            )
        if not dataset.provenance.is_synthetic:
            raise IntegrationFailure(f"{self.capability}: fixture bundle is not marked synthetic")
        return dataset

    def _load_config(self, config_name: str) -> BacktestConfig:
        if not isinstance(config_name, str) or config_name not in SUPPORTED_CONFIGS:
            raise ValidationFailure(
                f"unknown sibling configuration {config_name!r}",
                details={"supported": sorted(SUPPORTED_CONFIGS)},
            )
        path = self.fixture_path("configs", SUPPORTED_CONFIGS[config_name])
        try:
            # ``BacktestConfig.from_dict`` (not ``from_json_file``) so no environment
            # variable can change the configuration between two calls.
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("configuration file must contain a JSON object")
            config = BacktestConfig.from_dict(raw)
        except (OSError, ValueError, KeyError, InvalidOperation) as exc:
            raise IntegrationFailure(
                f"{self.capability}: sibling configuration {config_name!r} could not be loaded: {exc}"
            ) from exc
        if config.mode != OFFLINE_MODE:
            raise ModeViolation(
                f"sibling configuration {config_name!r} is not an offline simulation",
                details={"mode": config.mode},
            )
        return config

    @staticmethod
    def _check_strategy(strategy: str) -> str:
        if not isinstance(strategy, str) or strategy not in SUPPORTED_STRATEGIES:
            raise CapabilityUnsupported(
                f"strategy {strategy!r} is not implemented by the sibling engine",
                details={"supported": list(SUPPORTED_STRATEGIES)},
            )
        return strategy

    @staticmethod
    def _fixture_seed(dataset: SyntheticDataset) -> int:
        match = re.search(r"seed=?(\d+)", f"{dataset.provenance.source} {dataset.provenance.revision}")
        if match is None:
            raise IntegrationFailure("sibling fixture provenance does not record its generator seed")
        return int(match.group(1))

    @staticmethod
    def _cost_model(costs: CostConfig) -> dict[str, Any]:
        return {
            "name": costs.name,
            "currency": "GBP",
            "half_spread_bps": str(costs.half_spread_bps),
            "commission_bps": str(costs.commission_bps),
            "min_commission_gbp": str(costs.min_commission_gbp),
            "sdrt_bps": str(costs.sdrt_bps),
            "sdrt_applies_to": "BUY fills in sdrt_eligible securities only (sells and exempt names pay none)",
            "ptm_levy_gbp": str(costs.ptm_levy_gbp),
            "ptm_threshold_gbp": str(costs.ptm_threshold_gbp),
            "ptm_levy_applies_to": "fills with gross notional strictly above the threshold",
            "fill_convention": (
                "signal at close t, fill at the raw open of session t+1 moved by the half-spread "
                "against the order; forced delisting settlements pay no spread or SDRT"
            ),
            "rounding": "Decimal ROUND_HALF_EVEN; cash and fees 0.01 GBP, prices 0.0001 GBP, whole shares",
        }

    # -- operations --------------------------------------------------------

    def run_backtest(
        self,
        *,
        strategy: str = "momentum_trend",
        config_name: str = "default_uk_base",
        evaluation: str = "chronological_split",
        start: Optional[date] = None,
        end: Optional[date] = None,
        include_trades: bool = False,
    ) -> StrategyRun:
        """Run the sibling's point-in-time backtest and out-of-sample evaluation.

        ``strategy`` is one of the sibling's ``SUPPORTED_STRATEGIES``;
        ``config_name`` one of ``SUPPORTED_CONFIGS`` (it fixes the cost regime);
        ``evaluation`` is ``chronological_split`` (50/25/25 train/validation/test)
        or ``walk_forward`` (expanding folds, slower); ``start``/``end`` narrow the
        fixture window; ``include_trades`` adds the full-period fill ledger.
        """
        self._check_strategy(strategy)
        if evaluation not in EVALUATIONS:
            raise ValidationFailure(
                f"unknown evaluation {evaluation!r}", details={"supported": list(EVALUATIONS)}
            )
        for label, value in (("start", start), ("end", end)):
            if value is not None and (not isinstance(value, date) or hasattr(value, "hour")):
                raise ValidationFailure(f"{label} must be a datetime.date")
        if start is not None and end is not None and start >= end:
            raise ValidationFailure("start must be before end")
        if not isinstance(include_trades, bool):
            raise ValidationFailure("include_trades must be a bool")

        base = self._load_config(config_name)
        config = dataclasses.replace(
            base,
            start_date=start,
            end_date=end,
            signal=dataclasses.replace(base.signal, strategy=strategy),
        )
        dataset = self._load_dataset()
        dataset_files = self._dataset_files(config_name)
        dataset_hash = canonical_hash(dataset_files)
        seed = self._fixture_seed(dataset)

        try:
            with PointInTimeStore.from_dataset(dataset) as store:
                all_sessions = store.get_trading_dates()
                sessions = store.get_trading_dates(start, end)
                wf = config.walk_forward
                required = (
                    MIN_SPLIT_SESSIONS
                    if evaluation == "chronological_split"
                    else wf.train_days + wf.validation_days + wf.test_days
                )
                if len(sessions) < required:
                    raise ValidationFailure(
                        f"{evaluation} needs at least {required} fixture sessions in the window; "
                        f"found {len(sessions)}",
                        details={
                            "fixture_first_session": all_sessions[0].isoformat(),
                            "fixture_last_session": all_sessions[-1].isoformat(),
                        },
                    )
                engine = QuantitativeEngine(store)
                net = engine.run_backtest(config, correlation_id=CORRELATION_ID)
                gross = engine.run_backtest(
                    dataclasses.replace(config, costs=CostConfig.zero_cost()),
                    correlation_id=CORRELATION_ID,
                )
                if evaluation == "chronological_split":
                    split = run_chronological_split(store, config)
                    boundaries, selection, out_of_sample = self._split_blocks(split)
                else:
                    report = run_walk_forward(store, config)
                    boundaries, selection, out_of_sample = self._walk_forward_blocks(report)
                universe_block, universe = self._universe_block(
                    store, dataset, config.index_name, sessions, boundaries
                )
                sibling_dataset_hash = store.dataset_hash()
        except PlatformError:
            raise
        except Exception as exc:  # noqa: BLE001 - any sibling failure becomes an explicit error
            raise IntegrationFailure(
                f"{self.capability}: sibling backtest failed: {exc}",
                details={"project": self.project_dir, "error": type(exc).__name__},
            ) from exc

        net_block = _result_block(net)
        gross_metrics = gross.metrics.to_dict()
        if not net.simulation.reconciliation.reconciled:
            raise IntegrationFailure(
                f"{self.capability}: sibling accounting did not reconcile",
                details={"discrepancy_gbp": net_block["reconciliation"]["discrepancy_gbp"]},
            )
        provenance = dataset.provenance
        results: dict[str, Any] = {
            "fixture": {
                "source": provenance.source,
                "revision": provenance.revision,
                "as_of_utc": provenance.as_of_utc,
                "licence": provenance.licence,
                "synthetic": provenance.is_synthetic,
                "currency": provenance.currency,
                "quote_unit": "GBP",
                "timezone": provenance.timezone_name,
                "price_adjustment_convention": provenance.price_adjustment_convention,
                "first_session": all_sessions[0].isoformat(),
                "last_session": all_sessions[-1].isoformat(),
                "sessions": len(all_sessions),
                "securities": len(dataset.securities),
                "memberships": len(dataset.memberships),
                "corporate_actions": len(dataset.corporate_actions),
                "price_bars": len(dataset.price_bars),
                "sibling_dataset_hash": sibling_dataset_hash,
            },
            "dataset_files": dataset_files,
            "window": {
                "first_session": sessions[0].isoformat(),
                "last_session": sessions[-1].isoformat(),
                "sessions": len(sessions),
            },
            "evaluation": evaluation,
            "boundaries": boundaries,
            "selection": selection,
            "out_of_sample": out_of_sample,
            "full_period": {
                "net": net_block,
                "gross_zero_cost": {
                    "metrics": gross_metrics,
                    "ending_nav_gbp": _gbp(gross.simulation.reconciliation.ending_nav),
                    "reconciled": gross.simulation.reconciliation.reconciled,
                },
                "cost_drag": {
                    "total_return": round(
                        float(gross_metrics["total_return"]) - float(net_block["metrics"]["total_return"]), 6
                    ),
                    "cagr": round(float(gross_metrics["cagr"]) - float(net_block["metrics"]["cagr"]), 6),
                    "ending_nav_gbp": _gbp(
                        gross.simulation.reconciliation.ending_nav - net.simulation.reconciliation.ending_nav
                    ),
                },
            },
            "universe": universe_block,
            "disclaimer": DISCLAIMER,
        }
        if include_trades:
            results["trades"] = [_fill_to_dict(fill) for fill in net.simulation.fills]
            results["equity_curve"] = [
                [state.trading_date.isoformat(), _gbp(state.nav)] for state in net.simulation.daily_states
            ]

        parameters: dict[str, Any] = {
            "strategy": strategy,
            "config_name": config_name,
            "evaluation": evaluation,
            "start": start.isoformat() if start else None,
            "end": end.isoformat() if end else None,
            "include_trades": include_trades,
            "sibling_config": config.to_serializable_dict(),
        }
        fingerprint = canonical_hash(
            {"dataset_hash": dataset_hash, "parameters": parameters, "seed": seed, "results": results}
        )
        strategy_id = f"{STRATEGY_PREFIX}-{strategy}"
        return StrategyRun(
            run_id=f"16-{strategy_id}-{fingerprint[:16]}",
            strategy=strategy_id,
            project=self.project_dir,
            universe=universe,
            dataset_hash=dataset_hash,
            code_revision=_sibling_revision(self.settings.siblings),
            parameters=parameters,
            seed=seed,
            train_start=date.fromisoformat(boundaries["in_sample"][0]),
            train_end=date.fromisoformat(boundaries["in_sample"][1]),
            test_start=date.fromisoformat(boundaries["out_of_sample"][0]),
            test_end=date.fromisoformat(boundaries["out_of_sample"][1]),
            cost_model=self._cost_model(config.costs),
            results=results,
            assumptions=[
                "all prices, cash, fees and P&L are GBP; share prices are GBP per share (not GBX)",
                "signals use only bars with trading_date <= signal_date and corporate actions with "
                "ex_date <= signal_date; index membership is the half-open interval [effective_from, effective_to)",
                "signals are evaluated at the LSE close (16:30 Europe/London) and filled at the next "
                "session's open (08:00 Europe/London)",
                "reported performance is net of half-spread slippage, commission, SDRT and PTM levy",
                "train_* is the in-sample span (sibling train + validation windows); test_* is the held-out "
                "span; the windows never overlap",
                "walk_forward: train_* is the first fold's in-sample span and test_* the stitched "
                "out-of-sample span; each later fold re-selects on a window that precedes its own test "
                "window (results.boundaries.folds)",
                "money is exact Decimal (ROUND_HALF_EVEN, 0.01 GBP) serialised as strings; analytics are "
                "floats rounded by the sibling to 6 dp (returns, drawdown) or 4 dp (ratios, turnover); "
                "compare with absolute tolerance 1e-6",
                "annualisation uses 252 sessions and a 0% risk-free rate",
                f"seed {seed} is the fixture generator seed; the backtest itself has no randomness",
            ],
            limitations=list(self.limitations),
            fingerprint=fingerprint,
        )

    @staticmethod
    def _split_blocks(
        split: ChronologicalSplitReport,
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        boundaries = {
            "train": [d.isoformat() for d in split.train_range],
            "validation": [d.isoformat() for d in split.validation_range],
            "test": [d.isoformat() for d in split.test_range],
            "in_sample": [split.train_range[0].isoformat(), split.validation_range[1].isoformat()],
            "out_of_sample": [d.isoformat() for d in split.test_range],
        }
        selection = {
            "method": "validation-window Sharpe over the sibling's candidate grid",
            "selection_window": boundaries["validation"],
            "selected_lookback_days": split.selected_lookback_days,
            "selected_top_n": split.selected_top_n,
            "validation_sharpe": round(split.validation_sharpe, 4),
        }
        test = split.test_result
        comparison = test.benchmark_comparison
        out_of_sample = {
            "start": boundaries["test"][0],
            "end": boundaries["test"][1],
            "net": _result_block(test),
            "benchmark": {
                "name": "equal_weight point-in-time index (0.5% cash buffer, same cost model)",
                "metrics": split.benchmark_test_result.metrics.to_dict(),
                "reconciled": split.benchmark_test_result.simulation.reconciliation.reconciled,
            },
            "versus_benchmark": comparison.to_dict() if comparison is not None else None,
        }
        return boundaries, selection, out_of_sample

    @staticmethod
    def _walk_forward_blocks(
        report: WalkForwardReport,
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        folds = [fold.to_dict() for fold in report.folds]
        first, last = report.folds[0], report.folds[-1]
        boundaries = {
            "train": [first.train_start.isoformat(), first.train_end.isoformat()],
            "validation": [first.validation_start.isoformat(), first.validation_end.isoformat()],
            "test": [first.test_start.isoformat(), last.test_end.isoformat()],
            "in_sample": [first.train_start.isoformat(), first.validation_end.isoformat()],
            "out_of_sample": [first.test_start.isoformat(), last.test_end.isoformat()],
            "folds": [
                {
                    key: fold[key]
                    for key in (
                        "fold_index",
                        "train_start",
                        "train_end",
                        "validation_start",
                        "validation_end",
                        "test_start",
                        "test_end",
                    )
                }
                for fold in folds
            ],
        }
        selection = {
            "method": "per-fold validation-window Sharpe over the sibling's candidate grid",
            "per_fold": [
                {
                    key: fold[key]
                    for key in ("fold_index", "selected_lookback_days", "selected_top_n", "validation_sharpe")
                }
                for fold in folds
            ],
        }
        summary = report.to_dict()
        out_of_sample = {
            "start": boundaries["out_of_sample"][0],
            "end": boundaries["out_of_sample"][1],
            "num_folds": summary["num_folds"],
            "stitched_net": {
                "total_return": summary["stitched_oos_total_return"],
                "cagr": summary["stitched_oos_cagr"],
                "sharpe_ratio": summary["stitched_oos_sharpe"],
                "max_drawdown": summary["stitched_oos_max_drawdown"],
            },
            "stitched_benchmark": {
                "name": "equal_weight point-in-time index (0.5% cash buffer, same cost model)",
                "total_return": summary["stitched_benchmark_total_return"],
                "cagr": summary["stitched_benchmark_cagr"],
                "sharpe_ratio": summary["stitched_benchmark_sharpe"],
            },
            "folds": folds,
        }
        return boundaries, selection, out_of_sample

    @staticmethod
    def _universe_block(
        store: PointInTimeStore,
        dataset: SyntheticDataset,
        index_name: str,
        sessions: Sequence[date],
        boundaries: dict[str, Any],
    ) -> tuple[dict[str, Any], list[str]]:
        """Point-in-time membership from the sibling store at every session of the window."""
        ever: set[str] = set()
        sizes: list[int] = []
        for session in sessions:
            members = store.get_universe(index_name, session)
            ever.update(members)
            sizes.append(len(members))

        def snapshot(day: date) -> dict[str, Any]:
            members = store.get_universe(index_name, day)
            return {"date": day.isoformat(), "count": len(members), "members": members}

        changes = [
            {
                "ticker": m.ticker,
                "effective_from": m.effective_from.isoformat(),
                "effective_to": m.effective_to.isoformat() if m.effective_to else None,
                "reason": m.reason,
            }
            for m in dataset.memberships
            if m.index_name == index_name and (m.effective_to is not None or m.effective_from > sessions[0])
        ]
        changes.sort(key=lambda row: (row["effective_from"], row["ticker"]))
        final_members = set(store.get_universe(index_name, sessions[-1]))
        block = {
            "index_name": index_name,
            "membership_convention": "[effective_from, effective_to) queried per session with as_of_date SQL",
            "ever_members": len(ever),
            "min_members": min(sizes),
            "max_members": max(sizes),
            "at_window_start": snapshot(sessions[0]),
            "at_in_sample_end": snapshot(date.fromisoformat(boundaries["in_sample"][1])),
            "at_out_of_sample_start": snapshot(date.fromisoformat(boundaries["out_of_sample"][0])),
            "at_window_end": snapshot(sessions[-1]),
            "membership_changes": changes,
            "historical_members_not_in_final_universe": sorted(ever - final_members),
        }
        return block, sorted(ever)

    def point_in_time_check(
        self,
        *,
        cutoff: Optional[date] = None,
        strategy: str = "momentum_trend",
        config_name: str = "default_uk_base",
        price_multiplier: str = DEFAULT_PRICE_MULTIPLIER,
    ) -> dict[str, Any]:
        """Prove that nothing dated after ``cutoff`` reaches universe, signals or results.

        Three in-memory copies of the fixture dataset are replayed by the sibling
        up to the cut-off: the original, a hostile copy (every later price scaled
        by ``price_multiplier``, every later corporate action deleted, every later
        index promotion deleted and every open membership ended on the first
        later session) and a truncated copy with no later bars or actions at all.
        Universe, signals, targets, fills and daily NAV must be identical; a
        control replay past the cut-off must differ. Sibling files are never
        written.
        """
        self._check_strategy(strategy)
        cutoff_date = DEFAULT_CUTOFF if cutoff is None else cutoff
        if not isinstance(cutoff_date, date) or hasattr(cutoff_date, "hour"):
            raise ValidationFailure("cutoff must be a datetime.date")
        if not isinstance(price_multiplier, str):
            raise ValidationFailure("price_multiplier must be a decimal string")
        try:
            multiplier = Decimal(price_multiplier)
        except InvalidOperation as exc:
            raise ValidationFailure("price_multiplier must be a decimal string") from exc
        if (
            not multiplier.is_finite()
            or multiplier < Decimal("0.01")
            or multiplier > Decimal("100")
            or multiplier == Decimal("1")
        ):
            raise ValidationFailure("price_multiplier must be within [0.01, 100] and not equal to 1")

        base = self._load_config(config_name)
        config = dataclasses.replace(base, signal=dataclasses.replace(base.signal, strategy=strategy))
        dataset = self._load_dataset()
        dataset_hash = canonical_hash(self._dataset_files(config_name))
        all_sessions = sorted({bar.trading_date for bar in dataset.price_bars})
        before = [d for d in all_sessions if d <= cutoff_date]
        after = [d for d in all_sessions if d > cutoff_date]
        min_history = max(2, config.signal.min_history_days)
        if len(before) < min_history or not after:
            raise ValidationFailure(
                f"cutoff must leave at least {min_history} fixture sessions on or before it and one after",
                details={
                    "fixture_first_session": all_sessions[0].isoformat(),
                    "fixture_last_session": all_sessions[-1].isoformat(),
                    "sessions_on_or_before": len(before),
                    "sessions_after": len(after),
                },
            )
        signal_date, next_session = before[-1], after[0]
        control_end = after[min(CONTROL_SESSIONS_AFTER_CUTOFF, len(after)) - 1]

        # Hostile copy: memberships and corporate actions rewritten in memory.
        memberships = []
        memberships_removed = 0
        memberships_ended = 0
        for membership in dataset.memberships:
            if membership.effective_from > cutoff_date:
                memberships_removed += 1
                continue
            if membership.effective_to is None or membership.effective_to > cutoff_date:
                memberships_ended += 1
                membership = dataclasses.replace(
                    membership, effective_to=next_session, reason=PERTURBATION_REASON
                )
            memberships.append(membership)
        kept_actions = tuple(a for a in dataset.corporate_actions if a.ex_date <= cutoff_date)
        hostile = dataclasses.replace(
            dataset, memberships=tuple(memberships), corporate_actions=kept_actions
        )
        truncated = dataclasses.replace(
            dataset,
            corporate_actions=kept_actions,
            price_bars=tuple(b for b in dataset.price_bars if b.trading_date <= cutoff_date),
        )
        cutoff_config = dataclasses.replace(config, end_date=cutoff_date)
        control_config = dataclasses.replace(config, end_date=control_end)

        def replay(store: PointInTimeStore) -> dict[str, Any]:
            universe = tuple((d, tuple(store.get_universe(config.index_name, d))) for d in before)
            signals_at_cutoff = {
                name: tuple(
                    SignalPipeline(dataclasses.replace(config.signal, strategy=name)).generate_signals(
                        store, config.index_name, signal_date
                    )
                )
                for name in SUPPORTED_STRATEGIES
            }
            result = QuantitativeEngine(store).run_backtest(
                cutoff_config, correlation_id=CORRELATION_ID, record_signals=True
            )
            return {
                "universe": universe,
                "signals_at_cutoff": signals_at_cutoff,
                "signals_by_date": tuple(sorted(result.signals_by_date.items())),
                "targets": result.targets,
                "fills": result.simulation.fills,
                "daily_states": result.simulation.daily_states,
                "metrics": result.metrics,
            }

        def summarise(run: dict[str, Any], last_bar: date) -> dict[str, Any]:
            eligible = [s.ticker for s in run["signals_at_cutoff"][strategy] if s.eligible]
            return {
                "last_bar_in_store": last_bar.isoformat(),
                "universe_hash": _repr_hash(run["universe"]),
                "universe_at_cutoff": list(run["universe"][-1][1]),
                "signals_at_cutoff_hash": _repr_hash(sorted(run["signals_at_cutoff"].items())),
                "eligible_at_cutoff": eligible,
                "rebalance_signals_hash": _repr_hash(run["signals_by_date"]),
                "rebalance_signal_dates": len(run["signals_by_date"]),
                "targets_hash": _repr_hash(run["targets"]),
                "fills_hash": _repr_hash(run["fills"]),
                "fills": len(run["fills"]),
                "daily_states_hash": _repr_hash(run["daily_states"]),
                "nav_at_cutoff_gbp": _gbp(run["daily_states"][-1].nav),
                "total_return_to_cutoff": round(run["metrics"].total_return, 6),
            }

        try:
            with PointInTimeStore.from_dataset(dataset) as clean_store, PointInTimeStore.from_dataset(
                hostile
            ) as hostile_store, PointInTimeStore.from_dataset(truncated) as truncated_store:
                bars_perturbed = hostile_store.perturb_prices_after(cutoff_date, multiplier)
                clean = replay(clean_store)
                perturbed = replay(hostile_store)
                cut = replay(truncated_store)
                clean_control = QuantitativeEngine(clean_store).run_backtest(
                    control_config, correlation_id=CORRELATION_ID
                )
                hostile_control = QuantitativeEngine(hostile_store).run_backtest(
                    control_config, correlation_id=CORRELATION_ID
                )
                clean_universe_after = clean_store.get_universe(config.index_name, next_session)
                hostile_universe_after = hostile_store.get_universe(config.index_name, next_session)
                truncated_last_bar = truncated_store.get_trading_dates()[-1]
        except PlatformError:
            raise
        except Exception as exc:  # noqa: BLE001 - any sibling failure becomes an explicit error
            raise IntegrationFailure(
                f"{self.capability}: sibling look-ahead replay failed: {exc}",
                details={"project": self.project_dir, "error": type(exc).__name__},
            ) from exc

        def same(key: str) -> bool:
            return clean[key] == perturbed[key] == cut[key]

        universe_unchanged = same("universe")
        signals_unchanged = same("signals_by_date") and same("signals_at_cutoff")
        results_unchanged = same("targets") and same("fills") and same("daily_states") and same("metrics")
        per_strategy = {
            name: clean["signals_at_cutoff"][name]
            == perturbed["signals_at_cutoff"][name]
            == cut["signals_at_cutoff"][name]
            for name in SUPPORTED_STRATEGIES
        }
        clean_nav = clean_control.simulation.daily_states[-1].nav
        hostile_nav = hostile_control.simulation.daily_states[-1].nav
        control = {
            "replay_end": control_end.isoformat(),
            "sessions_after_cutoff": min(CONTROL_SESSIONS_AFTER_CUTOFF, len(after)),
            "baseline_universe_size_after_cutoff": len(clean_universe_after),
            "perturbed_universe_size_after_cutoff": len(hostile_universe_after),
            "universe_after_cutoff_changed": clean_universe_after != hostile_universe_after,
            "baseline_nav_gbp": _gbp(clean_nav),
            "perturbed_nav_gbp": _gbp(hostile_nav),
            "baseline_fills": len(clean_control.simulation.fills),
            "perturbed_fills": len(hostile_control.simulation.fills),
            "results_after_cutoff_changed": (
                clean_control.simulation.daily_states != hostile_control.simulation.daily_states
            ),
        }
        perturbation_effective = bars_perturbed > 0 and (
            control["universe_after_cutoff_changed"] or control["results_after_cutoff_changed"]
        )
        return {
            "check": "point_in_time_no_lookahead",
            "strategy": strategy,
            "config_name": config_name,
            "dataset_hash": dataset_hash,
            "cutoff": cutoff_date.isoformat(),
            "last_session_on_or_before_cutoff": signal_date.isoformat(),
            "first_perturbed_session": next_session.isoformat(),
            "last_perturbed_session": all_sessions[-1].isoformat(),
            "sessions_compared": len(before),
            "perturbation": {
                "price_multiplier": str(multiplier),
                "bars_perturbed": bars_perturbed,
                "corporate_actions_removed": len(dataset.corporate_actions) - len(kept_actions),
                "memberships_removed": memberships_removed,
                "memberships_ended_after_cutoff": memberships_ended,
                "truncated_bars_removed": len(dataset.price_bars) - len(truncated.price_bars),
            },
            "baseline": summarise(clean, all_sessions[-1]),
            "perturbed": summarise(perturbed, all_sessions[-1]),
            "truncated": summarise(cut, truncated_last_bar),
            "universe_unchanged": universe_unchanged,
            "signals_unchanged": signals_unchanged,
            "signals_at_cutoff_unchanged_by_strategy": per_strategy,
            "results_unchanged": results_unchanged,
            "control": control,
            "perturbation_effective": perturbation_effective,
            "passed": universe_unchanged and signals_unchanged and results_unchanged and perturbation_effective,
        }

    # -- contract ----------------------------------------------------------

    def self_check(self) -> AdapterEvidence:
        run = self.run_backtest()
        check = self.point_in_time_check()
        if not check["passed"]:
            raise IntegrationFailure(
                f"{self.capability}: look-ahead check failed",
                details={key: check[key] for key in ("universe_unchanged", "signals_unchanged", "results_unchanged")},
            )
        if run.train_end is None or run.test_start is None or run.train_end >= run.test_start:
            raise IntegrationFailure(f"{self.capability}: in-sample and out-of-sample windows overlap")
        full = run.results["full_period"]
        oos = run.results["out_of_sample"]
        if not oos["net"]["reconciliation"]["reconciled"]:
            raise IntegrationFailure(f"{self.capability}: out-of-sample accounting did not reconcile")
        if Decimal(full["net"]["costs_gbp"]["sdrt_stamp_duty"]) <= 0:
            raise IntegrationFailure(f"{self.capability}: default cost regime charged no SDRT")
        universe = run.results["universe"]
        return self.evidence(
            invoked=[
                "ftse_quant.data.synthetic.load_dataset_from_fixtures",
                "ftse_quant.data.validation.validate_dataset",
                "ftse_quant.config.BacktestConfig.from_dict",
                "ftse_quant.data.store.PointInTimeStore.from_dataset",
                "ftse_quant.data.store.PointInTimeStore.get_universe",
                "ftse_quant.data.store.PointInTimeStore.perturb_prices_after",
                "ftse_quant.engine.QuantitativeEngine.run_backtest",
                "ftse_quant.analytics.walk_forward.run_chronological_split",
                "ftse_quant.signals.pipeline.SignalPipeline.generate_signals",
            ],
            summary={
                "fixture_clock": run.results["fixture"]["as_of_utc"],
                "dataset_hash": run.dataset_hash,
                "fingerprint": run.fingerprint,
                "strategy": run.strategy,
                "boundaries": run.results["boundaries"],
                "selection": run.results["selection"],
                "universe": {
                    "ever_members": universe["ever_members"],
                    "at_window_start": universe["at_window_start"]["count"],
                    "at_window_end": universe["at_window_end"]["count"],
                    "historical_members_not_in_final_universe": universe[
                        "historical_members_not_in_final_universe"
                    ],
                },
                "cost_model": run.cost_model["name"],
                "full_period_net": {
                    "total_return": full["net"]["metrics"]["total_return"],
                    "sharpe_ratio": full["net"]["metrics"]["sharpe_ratio"],
                    "max_drawdown": full["net"]["metrics"]["max_drawdown"],
                    "annualized_turnover_two_way": full["net"]["metrics"]["annualized_turnover_two_way"],
                    "costs_gbp": {
                        key: full["net"]["costs_gbp"][key]
                        for key in ("half_spread_slippage", "commission", "sdrt_stamp_duty", "ptm_levy", "all_in")
                    },
                    "discrepancy_gbp": full["net"]["reconciliation"]["discrepancy_gbp"],
                },
                "full_period_gross_total_return": full["gross_zero_cost"]["metrics"]["total_return"],
                "out_of_sample_net": {
                    "start": oos["start"],
                    "end": oos["end"],
                    "total_return": oos["net"]["metrics"]["total_return"],
                    "sharpe_ratio": oos["net"]["metrics"]["sharpe_ratio"],
                    "max_drawdown": oos["net"]["metrics"]["max_drawdown"],
                    "all_in_costs_gbp": oos["net"]["costs_gbp"]["all_in"],
                    "benchmark_total_return": oos["benchmark"]["metrics"]["total_return"],
                },
                "point_in_time_check": {
                    "cutoff": check["cutoff"],
                    "sessions_compared": check["sessions_compared"],
                    "perturbation": check["perturbation"],
                    "universe_unchanged": check["universe_unchanged"],
                    "signals_unchanged": check["signals_unchanged"],
                    "results_unchanged": check["results_unchanged"],
                    "nav_at_cutoff_gbp": check["baseline"]["nav_at_cutoff_gbp"],
                    "control": check["control"],
                    "passed": check["passed"],
                },
            },
        )
