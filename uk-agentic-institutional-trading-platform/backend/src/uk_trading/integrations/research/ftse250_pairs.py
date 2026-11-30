"""Project 17 adapter: FTSE 250 statistical-arbitrage (pairs) research.

Translates the sibling ``ftse250_statarb`` package into flagship
``StrategyRun`` evidence. The adapter owns no statistics or accounting: pair
selection, the two-leg fill simulator, borrow accrual and the walk-forward
evaluation are all the sibling's. The adapter only

* picks one of the sibling's checked-in configurations and fixture bundle,
* asks the sibling to select pairs on the training window, freezes that
  selection and hands it to the sibling's out-of-sample engine,
* reshapes the outcome (exact GBP amounts as decimal strings, analytics as
  rounded floats) and fingerprints it, and
* proves "training-only selection" by re-running the sibling on a temporary,
  adversarially perturbed copy of the fixture bundle.

Synthetic, offline research only: results are engineering diagnostics and
never expected returns.
"""

from __future__ import annotations

import csv
import dataclasses
import json
import math
import shutil
import tempfile
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Optional, Sequence

from ftse250_statarb.backtest.engine import BacktestResult, PairsBacktestEngine
from ftse250_statarb.config import EngineConfig, load_config
from ftse250_statarb.data.store import MarketDataStore
from ftse250_statarb.evaluation.experiments import FullEvaluationReport, run_full_evaluation
from ftse250_statarb.models import BacktestMetrics, PairCandidate
from ftse250_statarb.research.selection import (
    compute_causal_rolling_estimates,
    select_pairs_on_training_window,
)

from uk_trading.domain.errors import IntegrationFailure, PlatformError, ValidationFailure
from uk_trading.domain.hashing import canonical_hash, file_sha256
from uk_trading.domain.models import AdapterEvidence, StrategyRun
from uk_trading.integrations.base import IntegrationAdapter

STRATEGY = "ftse250-pairs-statarb"

# Sibling configurations the adapter may run (file names under ``configs/``).
SUPPORTED_CONFIGS: dict[str, str] = {
    "default": "default.json",
    "stress_regime_break": "stress_regime_break.json",
}
MULTIPLE_TESTING_METHODS: tuple[str, ...] = ("none", "bonferroni", "benjamini_hochberg")
FIXTURE_FILES: tuple[str, ...] = (
    "borrow_quotes.csv",
    "corporate_actions.csv",
    "instruments.csv",
    "market_bars.csv",
    "memberships.csv",
    "provenance.json",
)
MIN_TEST_SESSIONS = 2
FLOAT_DECIMALS = 10
OOS_SCENARIO = "flagship_frozen_selection_oos"
BORROW_REASON_MARKERS: tuple[str, ...] = ("borrow", "locate")

DISCLAIMER = (
    "Synthetic offline simulation on the sibling's fixture bundle. Results are engineering "
    "diagnostics, not expected returns, and imply no broker or market connectivity."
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


def _f(value: float) -> Optional[float]:
    """Analytics float rounded to ``FLOAT_DECIMALS``; non-finite becomes ``None``."""
    number = float(value)
    if not math.isfinite(number):
        return None
    return round(number, FLOAT_DECIMALS)


def _gbp(value: Decimal) -> str:
    """Exact GBP amount as a decimal string (the sibling already rounds to 0.01)."""
    return str(value)


def _pair_id(candidate: PairCandidate) -> str:
    return f"{candidate.leg_a}/{candidate.leg_b}"


def _config_to_dict(config: EngineConfig) -> dict[str, Any]:
    """Sibling configuration as JSON-safe data (Decimals as strings)."""

    def convert(value: Any) -> Any:
        if isinstance(value, Decimal):
            return str(value)
        if isinstance(value, dict):
            return {str(k): convert(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [convert(v) for v in value]
        return value

    return convert(dataclasses.asdict(config))


def _candidate_to_dict(candidate: PairCandidate) -> dict[str, Any]:
    return {
        "pair": _pair_id(candidate),
        "sector": candidate.sector,
        "selected": candidate.selected,
        "train_start": candidate.train_start.isoformat(),
        "train_end": candidate.train_end.isoformat(),
        "n_obs": candidate.n_obs,
        "alpha": _f(candidate.alpha),
        "beta": _f(candidate.beta),
        "adf_stat": _f(candidate.adf_stat),
        "adf_pvalue": _f(candidate.adf_pvalue),
        "adjusted_pvalue": _f(candidate.adjusted_pvalue),
        "half_life_days": _f(candidate.half_life_days),
        "spread_mean": _f(candidate.spread_mean),
        "spread_std": _f(candidate.spread_std),
        "correlation": _f(candidate.correlation),
        "rejection_reasons": list(candidate.rejection_reasons),
        "backend": candidate.backend,
    }


def _metrics_to_dict(metrics: BacktestMetrics) -> dict[str, Any]:
    return {
        "start": metrics.start_date,
        "end": metrics.end_date,
        "initial_capital_gbp": _gbp(metrics.initial_capital_gbp),
        "ending_equity_gbp": _gbp(metrics.ending_equity_gbp),
        "gross_pnl_gbp": _gbp(metrics.gross_pnl_gbp),
        "transaction_costs_gbp": _gbp(metrics.transaction_costs_gbp),
        "borrow_costs_gbp": _gbp(metrics.borrow_costs_gbp),
        "net_pnl_gbp": _gbp(metrics.net_pnl_gbp),
        "total_return_pct": _f(metrics.total_return_pct),
        "annualized_sharpe": _f(metrics.annualized_sharpe),
        "max_drawdown_pct": _f(metrics.max_drawdown_pct),
        "peak_gross_exposure_gbp": _gbp(metrics.peak_gross_exposure_gbp),
        "peak_net_exposure_gbp": _gbp(metrics.peak_net_exposure_gbp),
        "total_trades": metrics.total_trades,
        "win_rate_pct": _f(metrics.win_rate_pct),
        "blocked_entries": metrics.blocked_entries,
        "leg_risk_alerts": metrics.leg_risk_alerts,
        "leg_risk_recoveries": metrics.leg_risk_recoveries,
        "stop_loss_exits": metrics.stop_loss_exits,
        "drawdown_halt_triggered": metrics.drawdown_halt_triggered,
        "baseline_no_trade_net_pnl_gbp": _gbp(metrics.baseline_no_trade_net_pnl_gbp),
        "excess_vs_no_trade_gbp": _gbp(metrics.excess_vs_no_trade_gbp),
    }


def _trades_to_list(result: BacktestResult) -> list[dict[str, Any]]:
    trades: list[dict[str, Any]] = []
    for trade in result.trades:
        if trade.shares_a < 0:
            short_leg, short_shares = trade.leg_a, -trade.shares_a
        else:
            short_leg, short_shares = trade.leg_b, -trade.shares_b
        trades.append(
            {
                "pair": trade.pair_id,
                "direction": trade.direction.value,
                "entry_date": trade.entry_date.isoformat(),
                "exit_date": trade.exit_date.isoformat(),
                "holding_days": trade.holding_days,
                "shares_a": trade.shares_a,
                "shares_b": trade.shares_b,
                "short_leg": short_leg,
                "short_shares": short_shares,
                "entry_z": _f(trade.entry_z),
                "exit_z": _f(trade.exit_z),
                "exit_reason": trade.exit_reason,
                "gross_pnl_gbp": _gbp(trade.gross_pnl_gbp),
                "transaction_costs_gbp": _gbp(trade.transaction_costs_gbp),
                "borrow_costs_gbp": _gbp(trade.borrow_costs_gbp),
                "net_pnl_gbp": _gbp(trade.net_pnl_gbp),
                "had_leg_risk_recovery": trade.had_leg_risk_recovery,
            }
        )
    return trades


def _audit_counts(result: BacktestResult) -> dict[str, int]:
    counts: dict[str, int] = {}
    for event in result.audit_events:
        counts[event.event_type] = counts.get(event.event_type, 0) + 1
    return dict(sorted(counts.items()))


def _borrow_reasons(candidate: PairCandidate) -> list[str]:
    return [
        reason
        for reason in candidate.rejection_reasons
        if any(marker in reason for marker in BORROW_REASON_MARKERS)
    ]


def _evaluation_to_dict(report: FullEvaluationReport) -> dict[str, Any]:
    """Sibling walk-forward / sensitivity / stress report without clock or host fields."""
    stress = report.regime_break_stress
    return {
        "multiple_testing_sensitivity": [
            {
                "method": row.method,
                "tested_pairs": row.tested_pairs,
                "selected_count": row.selected_count,
                "selected_pairs": list(row.selected_pairs),
            }
            for row in report.multiple_testing
        ],
        "walk_forward": {
            "folds": [
                {
                    "fold": fold.fold_index,
                    "train_start": fold.train_start.isoformat(),
                    "train_end": fold.train_end.isoformat(),
                    "test_start": fold.test_start.isoformat(),
                    "test_end": fold.test_end.isoformat(),
                    "candidates_evaluated": fold.candidates_evaluated,
                    "selected_pairs": list(fold.selected_pairs),
                    "total_trades": fold.metrics.total_trades,
                    "gross_pnl_gbp": _gbp(fold.metrics.gross_pnl_gbp),
                    "transaction_costs_gbp": _gbp(fold.metrics.transaction_costs_gbp),
                    "borrow_costs_gbp": _gbp(fold.metrics.borrow_costs_gbp),
                    "net_pnl_gbp": _gbp(fold.metrics.net_pnl_gbp),
                    "max_drawdown_pct": _f(fold.metrics.max_drawdown_pct),
                    "leg_risk_alerts": fold.metrics.leg_risk_alerts,
                }
                for fold in report.walk_forward_folds
            ],
            "aggregate_net_pnl_gbp": _gbp(report.aggregate_wf_net_pnl_gbp),
            "aggregate_gross_pnl_gbp": _gbp(report.aggregate_wf_gross_pnl_gbp),
            "aggregate_transaction_costs_gbp": _gbp(report.aggregate_wf_tx_costs_gbp),
            "aggregate_borrow_costs_gbp": _gbp(report.aggregate_wf_borrow_costs_gbp),
            "aggregate_trades": report.aggregate_wf_trades,
            "aggregate_blocked_entries": report.aggregate_wf_blocked_entries,
        },
        "regime_break_stress": {
            "pair": stress.pair_id,
            "regime_break_date": stress.regime_break_date,
            "test_start": stress.test_start.isoformat(),
            "test_end": stress.test_end.isoformat(),
            "uncontrolled_net_pnl_gbp": _gbp(stress.uncontrolled.net_pnl_gbp),
            "risk_controlled_net_pnl_gbp": _gbp(stress.risk_controlled.net_pnl_gbp),
            "net_pnl_improvement_gbp": _gbp(stress.net_pnl_improvement_gbp),
            "uncontrolled_max_drawdown_pct": _f(stress.uncontrolled.max_drawdown_pct),
            "risk_controlled_max_drawdown_pct": _f(stress.risk_controlled.max_drawdown_pct),
            "risk_controlled_stop_loss_exits": stress.risk_controlled.stop_loss_exits,
            "pair_halted_events": stress.pair_halted_events,
        },
    }


@dataclasses.dataclass(frozen=True)
class _Inputs:
    """Validated sibling inputs for one adapter call."""

    config_name: str
    config: EngineConfig
    fixture_dir: Path
    dataset_files: dict[str, str]
    dataset_hash: str


class PairsResearchAdapter(IntegrationAdapter):
    project_number = 17
    project_dir = "ftse-250-statistical-arbitrage-engine"
    capability = "PairsResearchAdapter"
    responsibility = "Pairs trading research"
    required_proof = "training-only pair selection, borrow costs and held-out test"
    operations = ["run_pairs_research", "training_only_selection_check"]
    limitations = [
        "runs only on the sibling's own synthetic fixture bundle (ftse250_synthetic_v1, daily bars "
        "2024-01-02..2025-08-28); flagship instruments, quotes and snapshots cannot be injected, so "
        "the fixture clock and dataset hash are returned with every result",
        "pair identities and all strategy thresholds are frozen at the training cut-off, but the "
        "sibling re-estimates the hedge ratio and z-score each day on a strictly trailing [t-W, t-1] "
        "window; the training-window alpha/beta are evidence, not the traded hedge ratio",
        "the fixture's adjusted price series is backwards-adjusted using every corporate action in "
        "the file (anchored to the final bar), so a later split or dividend rescales training-window "
        "adjusted prices by a constant factor; the adapter cannot re-derive that series",
        "the sibling accrues borrow at 100 bps when a borrow quote is missing for an open short; no "
        "such gap exists in the checked-in fixtures",
        "daily bars only: fills at the next session's raw open, no intraday or order-book model; "
        "synthetic prices, not real FTSE 250 history",
        "Engle-Granger statistics use the sibling's pure-Python backend; the sibling's walk-forward "
        "report would switch to statsmodels if that optional package were installed",
        "research evidence only: no order is created and nothing here implies broker connectivity",
    ]

    # -- input handling ----------------------------------------------------

    def _inputs(
        self,
        config_name: str,
        train_days: Optional[int],
        multiple_testing_method: Optional[str],
    ) -> _Inputs:
        if not isinstance(config_name, str) or config_name not in SUPPORTED_CONFIGS:
            raise ValidationFailure(
                f"unknown pairs-research configuration {config_name!r}",
                details={"supported": sorted(SUPPORTED_CONFIGS)},
            )
        if multiple_testing_method is not None and multiple_testing_method not in MULTIPLE_TESTING_METHODS:
            raise ValidationFailure(
                f"unknown multiple-testing method {multiple_testing_method!r}",
                details={"supported": list(MULTIPLE_TESTING_METHODS)},
            )
        if train_days is not None and (isinstance(train_days, bool) or not isinstance(train_days, int)):
            raise ValidationFailure("train_days must be an integer number of trading sessions")

        config_rel = f"configs/{SUPPORTED_CONFIGS[config_name]}"
        config_path = self.fixture_path("configs", SUPPORTED_CONFIGS[config_name])
        try:
            config = load_config(config_path)
        except (ValueError, KeyError, OSError) as exc:
            raise IntegrationFailure(
                f"{self.capability}: sibling configuration could not be loaded: {exc}",
                details={"config": config_rel},
            ) from exc

        fixture_rel = Path(config.fixtures_dir)
        if fixture_rel.is_absolute() or ".." in fixture_rel.parts:
            raise IntegrationFailure(
                f"{self.capability}: sibling configuration points outside its own fixtures",
                details={"fixtures_dir": config.fixtures_dir},
            )
        fixture_dir = self.fixture_path(*fixture_rel.parts)

        dataset_files: dict[str, str] = {config_rel: file_sha256(config_path)}
        for name in FIXTURE_FILES:
            path = self.fixture_path(*fixture_rel.parts, name)
            dataset_files[(fixture_rel / name).as_posix()] = file_sha256(path)
        self._verify_fixture_checksums(fixture_dir, fixture_rel, dataset_files)

        if multiple_testing_method is not None:
            config = dataclasses.replace(
                config,
                research=dataclasses.replace(
                    config.research, multiple_testing_method=multiple_testing_method
                ),
            )
        if train_days is not None:
            if train_days < config.research.min_overlap_days:
                raise ValidationFailure(
                    "train_days is shorter than the sibling's minimum overlap for cointegration tests",
                    details={"train_days": train_days, "minimum": config.research.min_overlap_days},
                )
            config = dataclasses.replace(
                config,
                walk_forward=dataclasses.replace(config.walk_forward, train_days=train_days),
            )
        return _Inputs(
            config_name=config_name,
            config=config,
            fixture_dir=fixture_dir,
            dataset_files=dataset_files,
            dataset_hash=canonical_hash(dataset_files),
        )

    def _verify_fixture_checksums(
        self, fixture_dir: Path, fixture_rel: Path, dataset_files: dict[str, str]
    ) -> None:
        """The sibling publishes per-file SHA-256 in provenance.json; refuse a drifted bundle."""
        try:
            declared = json.loads((fixture_dir / "provenance.json").read_text(encoding="utf-8"))[
                "files_sha256"
            ]
        except (OSError, ValueError, KeyError) as exc:
            raise IntegrationFailure(
                f"{self.capability}: sibling provenance.json is unreadable: {exc}"
            ) from exc
        mismatched = sorted(
            name
            for name, digest in declared.items()
            if dataset_files.get((fixture_rel / name).as_posix()) != digest
        )
        if mismatched:
            raise IntegrationFailure(
                f"{self.capability}: sibling fixture files do not match their published checksums",
                details={"files": mismatched},
            )

    @staticmethod
    def _open_store(fixture_dir: Path) -> MarketDataStore:
        try:
            return MarketDataStore.from_fixture_dir(fixture_dir, prefer_duckdb=False)
        except (OSError, ValueError, KeyError, InvalidOperation) as exc:
            raise IntegrationFailure(f"sibling fixture bundle could not be loaded: {exc}") from exc

    @staticmethod
    def _windows(
        config: EngineConfig, dates: Sequence[date], test_days: Optional[int]
    ) -> tuple[date, date, date, date]:
        """Train/test boundaries exactly as the sibling's evaluation derives them."""
        train_days = config.walk_forward.train_days
        available = len(dates) - train_days
        if available < MIN_TEST_SESSIONS:
            raise ValidationFailure(
                "train_days leaves no held-out test window",
                details={"train_days": train_days, "sessions": len(dates)},
            )
        if test_days is None:
            test_days = available
        elif isinstance(test_days, bool) or not isinstance(test_days, int):
            raise ValidationFailure("test_days must be an integer number of trading sessions")
        elif test_days < MIN_TEST_SESSIONS or test_days > available:
            raise ValidationFailure(
                "test_days is outside the held-out window",
                details={"test_days": test_days, "minimum": MIN_TEST_SESSIONS, "maximum": available},
            )
        return (
            dates[0],
            dates[train_days - 1],
            dates[train_days],
            dates[train_days + test_days - 1],
        )

    @staticmethod
    def _select(
        store: MarketDataStore, config: EngineConfig, train_start: date, train_end: date
    ) -> list[PairCandidate]:
        return select_pairs_on_training_window(
            store=store,
            config=config,
            train_start=train_start,
            train_end=train_end,
            prefer_statsmodels=False,
        )

    @staticmethod
    def _apply_pair_filter(
        store: MarketDataStore,
        candidates: Sequence[PairCandidate],
        pairs: Optional[Sequence[str]],
    ) -> tuple[list[PairCandidate], Optional[list[str]]]:
        """Narrow (never widen) the training selection to caller-named pairs."""
        selected = [c for c in candidates if c.selected]
        if pairs is None:
            return selected, None
        if isinstance(pairs, str) or len(pairs) == 0:
            raise ValidationFailure("pairs must be a non-empty list of 'LEG_A/LEG_B' identifiers")
        by_id = {_pair_id(c): c for c in candidates}
        known = set(store.symbols)
        requested: list[str] = []
        for raw in pairs:
            if not isinstance(raw, str) or raw.count("/") != 1:
                raise ValidationFailure(f"pair {raw!r} is not of the form 'LEG_A/LEG_B'")
            leg_a, leg_b = raw.split("/")
            unknown = sorted({leg_a, leg_b} - known)
            if unknown:
                raise ValidationFailure(
                    f"pair {raw!r} references symbols absent from the sibling fixture",
                    details={"unknown_symbols": unknown},
                )
            candidate = by_id.get(raw)
            if candidate is None:
                raise ValidationFailure(
                    f"pair {raw!r} was not evaluated on the training window "
                    "(the sibling tests same-sector pairs in alphabetical leg order)",
                )
            if not candidate.selected:
                raise ValidationFailure(
                    f"pair {raw!r} was rejected on training data and cannot be traded out-of-sample",
                    details={"rejection_reasons": list(candidate.rejection_reasons)},
                )
            if raw in requested:
                raise ValidationFailure(f"pair {raw!r} was requested more than once")
            requested.append(raw)
        return [c for c in selected if _pair_id(c) in requested], requested

    # -- operations --------------------------------------------------------

    def run_pairs_research(
        self,
        *,
        config_name: str = "default",
        train_days: Optional[int] = None,
        test_days: Optional[int] = None,
        multiple_testing_method: Optional[str] = None,
        pairs: Optional[Sequence[str]] = None,
    ) -> StrategyRun:
        """Select pairs on training data only, freeze them, and evaluate out-of-sample.

        ``train_days`` (default: the sibling config's walk-forward training
        length) fixes the training window to the first N fixture sessions;
        the held-out window is the next ``test_days`` sessions (default: every
        remaining session). ``pairs`` may narrow the frozen selection but can
        never add a pair that the training window rejected.
        """
        inputs = self._inputs(config_name, train_days, multiple_testing_method)
        config = inputs.config
        store = self._open_store(inputs.fixture_dir)
        try:
            dates = store.trading_dates
            train_start, train_end, test_start, test_end = self._windows(config, dates, test_days)
            try:
                candidates = self._select(store, config, train_start, train_end)
                frozen, requested = self._apply_pair_filter(store, candidates, pairs)
                oos = PairsBacktestEngine(store, config).run(
                    selected_pairs=frozen,
                    test_start=test_start,
                    test_end=test_end,
                    scenario_name=OOS_SCENARIO,
                )
                evaluation = run_full_evaluation(store, config)
                universe = store.point_in_time_members_sql(train_end)
            except PlatformError:
                raise
            except Exception as exc:  # noqa: BLE001 - any sibling failure is an integration failure
                raise IntegrationFailure(
                    f"{self.capability}: sibling pairs research failed: {exc}",
                    details={"project": self.project_dir, "error_type": type(exc).__name__},
                ) from exc
            provenance = store.provenance
            sql_backend = store.sql_backend
        finally:
            store.close()

        candidate_rows = [_candidate_to_dict(c) for c in candidates]
        trades = _trades_to_list(oos)
        out_of_sample = _metrics_to_dict(oos.metrics)
        out_of_sample["sessions"] = len(oos.daily_snapshots)
        out_of_sample["open_pairs_at_end"] = oos.daily_snapshots[-1].open_pairs
        out_of_sample["audit_event_counts"] = _audit_counts(oos)
        borrow_rejections = {
            _pair_id(c): _borrow_reasons(c) for c in candidates if _borrow_reasons(c)
        }

        parameters: dict[str, Any] = {
            "config_name": inputs.config_name,
            "train_days": config.walk_forward.train_days,
            "test_days": len(oos.daily_snapshots),
            "multiple_testing_method": config.research.multiple_testing_method,
            "pairs": requested,
            "stats_backend": "pure_python",
            "sibling_config": _config_to_dict(config),
        }
        results: dict[str, Any] = {
            "fixture": {
                "dataset_id": provenance.dataset_id,
                "as_of": provenance.as_of_timestamp,
                "first_session": dates[0].isoformat(),
                "last_session": dates[-1].isoformat(),
                "sessions": len(dates),
                "synthetic": provenance.is_synthetic,
                "licence": provenance.licence,
                "currency": provenance.currency,
                "quote_unit": provenance.quote_unit_raw,
                "sql_backend": sql_backend,
            },
            "dataset_files": dict(inputs.dataset_files),
            "config_fingerprint": config.fingerprint(),
            "selection": {
                "train_start": train_start.isoformat(),
                "train_end": train_end.isoformat(),
                "method": config.research.multiple_testing_method,
                "candidates_tested": len(candidates),
                "selected_pairs": [_pair_id(c) for c in candidates if c.selected],
                "rejected_pairs": [_pair_id(c) for c in candidates if not c.selected],
                "traded_pairs": [_pair_id(c) for c in frozen],
                "selection_hash": canonical_hash(candidate_rows),
                "candidates": candidate_rows,
            },
            "out_of_sample": out_of_sample,
            "trades": trades,
            "equity_curve": [
                [snap.trade_date.isoformat(), _gbp(snap.equity_gbp)] for snap in oos.daily_snapshots
            ],
            "borrow": {
                "require_locate": config.borrow.require_locate,
                "max_borrow_fee_bps": str(config.borrow.max_borrow_fee_bps),
                "day_count_basis": config.borrow.day_count_basis,
                "total_borrow_costs_gbp": _gbp(oos.metrics.borrow_costs_gbp),
                "trades_with_borrow_cost": sum(
                    1 for trade in oos.trades if trade.borrow_costs_gbp > Decimal("0")
                ),
                "training_rejections": borrow_rejections,
                "blocked_entries": oos.metrics.blocked_entries,
            },
            "sibling_evaluation": _evaluation_to_dict(evaluation),
            "disclaimer": DISCLAIMER,
        }
        seed = int(provenance.seed) if provenance.seed is not None else 0
        fingerprint = canonical_hash(
            {
                "dataset_hash": inputs.dataset_hash,
                "parameters": parameters,
                "seed": seed,
                "results": results,
            }
        )
        execution = config.execution
        return StrategyRun(
            run_id=f"{self.project_number}-{STRATEGY}-{fingerprint[:16]}",
            strategy=STRATEGY,
            project=self.project_dir,
            universe=list(universe),
            dataset_hash=inputs.dataset_hash,
            code_revision=_sibling_revision(self.settings.siblings),
            parameters=parameters,
            seed=seed,
            train_start=train_start,
            train_end=train_end,
            test_start=date.fromisoformat(oos.metrics.start_date),
            test_end=date.fromisoformat(oos.metrics.end_date),
            cost_model={
                "currency": config.currency,
                "commission_bps": str(execution.commission_bps),
                "stamp_duty_bps": str(execution.stamp_duty_bps),
                "stamp_duty_applies_to": (
                    "non-exempt equity BUY fills" if execution.apply_stamp_duty_on_long_buys else "none"
                ),
                "slippage": (
                    "half quoted bid-ask spread plus impact_bps_per_pct_adv per 1% of bar volume, "
                    "embedded in the fill price (reduces gross PnL, not reported as a cost line)"
                ),
                "impact_bps_per_pct_adv": str(execution.impact_bps_per_pct_adv),
                "max_adv_participation": str(execution.max_adv_participation),
                "execution_delay_bars": execution.execution_delay_bars,
                "borrow": {
                    "accrual": (
                        "daily at the close for each open short leg: |short shares| x raw close x "
                        "(borrow_fee_bps / 10000) / day_count_basis, rounded half-even to 0.01 GBP"
                    ),
                    "day_count_basis": config.borrow.day_count_basis,
                    "require_locate": config.borrow.require_locate,
                    "max_borrow_fee_bps": str(config.borrow.max_borrow_fee_bps),
                },
                "transaction_costs_gbp": "commission plus stamp duty over entry and exit of both legs",
            },
            results=results,
            assumptions=[
                "pairs are selected on [train_start, train_end] only; the selected set and every "
                "strategy/execution/borrow/risk parameter are frozen before the first test session",
                "universe is the point-in-time index membership as of train_end",
                "signals form at the close of bar t and fill at the raw open of bar t+1; hedge ratio "
                "and z-score use the trailing 60-session window ending at t-1",
                "all prices and amounts are GBP (the sibling normalises LSE GBX quotes by /100); "
                "*_gbp values are exact decimal strings rounded half-even to 0.01",
                "analytics floats (p-values, betas, Sharpe, percentages) are rounded to 1e-10; the "
                "sibling documents <=1e-9 for OLS, <=1e-6 for the ADF statistic and <=1.5e-2 for the "
                "MacKinnon p-value against statsmodels",
                "seed is the fixture generator's seed; selection and replay themselves use no "
                "randomness, so equal inputs give an equal fingerprint",
                "the no-trade baseline is cash earning 0%, i.e. GBP 0.00 net PnL",
            ],
            limitations=list(self.limitations),
            fingerprint=fingerprint,
        )

    def training_only_selection_check(
        self,
        *,
        config_name: str = "default",
        train_days: Optional[int] = None,
        price_multiplier: str = "10",
    ) -> dict[str, Any]:
        """Prove that test-period data cannot change the selected pairs or their parameters.

        A temporary copy of the fixture bundle is rewritten so that every row
        dated after the training cut-off is hostile: prices are multiplied by
        ``price_multiplier``, liquidity is cut 100x, spreads and borrow fees
        rise 10x, every locate becomes UNAVAILABLE and every open index
        membership ends on the first test session. Selection is then run by
        the sibling on the original bundle, the perturbed copy and a copy
        truncated at the cut-off. The perturbed out-of-sample replay is the
        control showing the perturbation really reached the engine.
        """
        try:
            multiplier = Decimal(price_multiplier) if isinstance(price_multiplier, str) else None
        except InvalidOperation:
            multiplier = None
        if multiplier is None or not multiplier.is_finite():
            raise ValidationFailure("price_multiplier must be a decimal string")
        if multiplier == Decimal("1") or not (Decimal("0.01") <= multiplier <= Decimal("1000")):
            raise ValidationFailure(
                "price_multiplier must be within [0.01, 1000] and different from 1",
                details={"price_multiplier": str(multiplier)},
            )

        inputs = self._inputs(config_name, train_days, None)
        config = inputs.config
        baseline_store = self._open_store(inputs.fixture_dir)
        try:
            dates = baseline_store.trading_dates
            train_start, cut_off, test_start, test_end = self._windows(config, dates, None)
            with tempfile.TemporaryDirectory(prefix="ukt-pairs-check-") as tmp:
                perturbed_dir = Path(tmp) / "perturbed"
                counts = _write_perturbed_bundle(inputs.fixture_dir, perturbed_dir, cut_off, test_start, multiplier)
                perturbed_store = self._open_store(perturbed_dir)
                truncated_store = baseline_store.slice_until(cut_off)
                try:
                    views = {
                        "baseline": self._selection_view(baseline_store, config, train_start, cut_off),
                        "perturbed": self._selection_view(perturbed_store, config, train_start, cut_off),
                        "truncated": self._selection_view(truncated_store, config, train_start, cut_off),
                    }
                    frozen = views["baseline"].pop("_selected")
                    views["perturbed"].pop("_selected")
                    views["truncated"].pop("_selected")
                    baseline_oos = PairsBacktestEngine(baseline_store, config).run(
                        selected_pairs=frozen, test_start=test_start, test_end=test_end, scenario_name=OOS_SCENARIO
                    )
                    perturbed_oos = PairsBacktestEngine(perturbed_store, config).run(
                        selected_pairs=frozen, test_start=test_start, test_end=test_end, scenario_name=OOS_SCENARIO
                    )
                except PlatformError:
                    raise
                except Exception as exc:  # noqa: BLE001 - any sibling failure is an integration failure
                    raise IntegrationFailure(
                        f"{self.capability}: sibling selection check failed: {exc}",
                        details={"project": self.project_dir, "error_type": type(exc).__name__},
                    ) from exc
                finally:
                    perturbed_store.close()
                    truncated_store.close()
        finally:
            baseline_store.close()

        base = views["baseline"]
        selection_unchanged = all(
            views[name]["selection_hash"] == base["selection_hash"]
            and views[name]["selected_pairs"] == base["selected_pairs"]
            for name in ("perturbed", "truncated")
        )
        rolling_unchanged = all(
            views[name]["rolling_estimates_hash"] == base["rolling_estimates_hash"]
            for name in ("perturbed", "truncated")
        )
        control = {
            "baseline_net_pnl_gbp": _gbp(baseline_oos.metrics.net_pnl_gbp),
            "perturbed_net_pnl_gbp": _gbp(perturbed_oos.metrics.net_pnl_gbp),
            "baseline_trades": baseline_oos.metrics.total_trades,
            "perturbed_trades": perturbed_oos.metrics.total_trades,
            "perturbed_blocked_entries": perturbed_oos.metrics.blocked_entries,
        }
        control["test_results_changed"] = (
            control["baseline_net_pnl_gbp"] != control["perturbed_net_pnl_gbp"]
            or control["baseline_trades"] != control["perturbed_trades"]
        )
        return {
            "config_name": inputs.config_name,
            "dataset_hash": inputs.dataset_hash,
            "train_start": train_start.isoformat(),
            "cut_off": cut_off.isoformat(),
            "first_perturbed_date": test_start.isoformat(),
            "last_perturbed_date": test_end.isoformat(),
            "perturbation": {
                "price_multiplier": str(multiplier),
                "adv_divisor": "100",
                "spread_multiplier": "10",
                "borrow_fee_multiplier": "10",
                "locate_status": "UNAVAILABLE",
                "membership_exit_date": test_start.isoformat(),
                **counts,
            },
            "frozen_config_fingerprint": config.fingerprint(),
            "baseline": base,
            "perturbed": views["perturbed"],
            "truncated": views["truncated"],
            "selection_unchanged": selection_unchanged,
            "rolling_estimates_unchanged": rolling_unchanged,
            "control": control,
            "passed": bool(
                selection_unchanged
                and rolling_unchanged
                and control["test_results_changed"]
                and counts["bars_perturbed"] > 0
                and len(base["selected_pairs"]) > 0
            ),
        }

    def _selection_view(
        self, store: MarketDataStore, config: EngineConfig, train_start: date, cut_off: date
    ) -> dict[str, Any]:
        """Selection plus causal rolling estimates up to the cut-off, as comparable hashes."""
        candidates = self._select(store, config, train_start, cut_off)
        rows = [_candidate_to_dict(c) for c in candidates]
        selected = [c for c in candidates if c.selected]
        window = config.research.rolling_window_days
        rolling: dict[str, list[list[Any]]] = {}
        for candidate in selected:
            estimates = compute_causal_rolling_estimates(
                store=store,
                leg_a=candidate.leg_a,
                leg_b=candidate.leg_b,
                window_days=window,
                eval_start=train_start,
                eval_end=cut_off,
                numerical_tolerance=config.research.numerical_tolerance,
            )
            rolling[_pair_id(candidate)] = [
                [day.isoformat(), est.window_end.isoformat(), _f(est.beta), _f(est.z_score)]
                for day, est in sorted(estimates.items())
            ]
        return {
            "selected_pairs": [_pair_id(c) for c in selected],
            "selection_hash": canonical_hash(rows),
            "frozen_parameters": {
                row["pair"]: {
                    "alpha": row["alpha"],
                    "beta": row["beta"],
                    "adf_pvalue": row["adf_pvalue"],
                    "adjusted_pvalue": row["adjusted_pvalue"],
                    "half_life_days": row["half_life_days"],
                }
                for row in rows
                if row["selected"]
            },
            "rolling_estimates_hash": canonical_hash(rolling),
            "rolling_estimates_count": sum(len(v) for v in rolling.values()),
            "last_trading_date_visible": store.trading_dates[-1].isoformat(),
            "_selected": selected,
        }

    # -- self check --------------------------------------------------------

    def self_check(self) -> AdapterEvidence:
        run = self.run_pairs_research()
        check = self.training_only_selection_check()
        oos = run.results["out_of_sample"]
        if not check["passed"]:
            raise IntegrationFailure(
                f"{self.capability}: test-period data changed the training selection",
                details={
                    "selection_unchanged": check["selection_unchanged"],
                    "rolling_estimates_unchanged": check["rolling_estimates_unchanged"],
                    "control": check["control"],
                },
            )
        if run.train_end is None or run.test_start is None or not run.train_end < run.test_start:
            raise IntegrationFailure(f"{self.capability}: training and test windows overlap")
        if Decimal(oos["borrow_costs_gbp"]) <= Decimal("0"):
            raise IntegrationFailure(f"{self.capability}: sibling reported no borrow cost for short legs")
        if oos["open_pairs_at_end"] == 0:
            net = (
                Decimal(oos["gross_pnl_gbp"])
                - Decimal(oos["transaction_costs_gbp"])
                - Decimal(oos["borrow_costs_gbp"])
            )
            if net != Decimal(oos["net_pnl_gbp"]):
                raise IntegrationFailure(
                    f"{self.capability}: net PnL does not reconcile to gross less costs and borrow",
                    details={"expected": str(net), "reported": oos["net_pnl_gbp"]},
                )
        return self.evidence(
            invoked=[
                "ftse250_statarb.config.load_config",
                "ftse250_statarb.data.store.MarketDataStore.from_fixture_dir",
                "ftse250_statarb.data.store.MarketDataStore.slice_until",
                "ftse250_statarb.research.selection.select_pairs_on_training_window",
                "ftse250_statarb.research.selection.compute_causal_rolling_estimates",
                "ftse250_statarb.backtest.engine.PairsBacktestEngine.run",
                "ftse250_statarb.evaluation.experiments.run_full_evaluation",
            ],
            summary={
                "run_id": run.run_id,
                "fingerprint": run.fingerprint,
                "dataset_hash": run.dataset_hash,
                "fixture_as_of": run.results["fixture"]["as_of"],
                "train_window": [run.train_start.isoformat(), run.train_end.isoformat()],
                "test_window": [run.test_start.isoformat(), run.test_end.isoformat()],
                "candidates_tested": run.results["selection"]["candidates_tested"],
                "selected_pairs": run.results["selection"]["selected_pairs"],
                "borrow_rejected_pairs": sorted(run.results["borrow"]["training_rejections"]),
                "oos_trades": oos["total_trades"],
                "oos_gross_pnl_gbp": oos["gross_pnl_gbp"],
                "oos_transaction_costs_gbp": oos["transaction_costs_gbp"],
                "oos_borrow_costs_gbp": oos["borrow_costs_gbp"],
                "oos_net_pnl_gbp": oos["net_pnl_gbp"],
                "oos_max_drawdown_pct": oos["max_drawdown_pct"],
                "walk_forward_net_pnl_gbp": run.results["sibling_evaluation"]["walk_forward"][
                    "aggregate_net_pnl_gbp"
                ],
                "selection_check": {
                    "cut_off": check["cut_off"],
                    "bars_perturbed": check["perturbation"]["bars_perturbed"],
                    "borrow_quotes_perturbed": check["perturbation"]["borrow_quotes_perturbed"],
                    "selection_hash": check["baseline"]["selection_hash"],
                    "selection_unchanged": check["selection_unchanged"],
                    "rolling_estimates_unchanged": check["rolling_estimates_unchanged"],
                    "perturbed_oos_trades": check["control"]["perturbed_trades"],
                    "test_results_changed": check["control"]["test_results_changed"],
                },
            },
        )


def _write_perturbed_bundle(
    source: Path, target: Path, cut_off: date, first_test_date: date, multiplier: Decimal
) -> dict[str, int]:
    """Copy the fixture bundle to ``target`` and corrupt every row dated after ``cut_off``.

    Only the temporary copy is written; the sibling's files are opened read-only.
    """
    target.mkdir(parents=True)
    for name in ("corporate_actions.csv", "instruments.csv", "provenance.json"):
        shutil.copyfile(source / name, target / name)

    def rewrite(name: str, mutate: Any) -> int:
        changed = 0
        with (source / name).open("r", encoding="utf-8", newline="") as src:
            reader = csv.DictReader(src)
            fieldnames = list(reader.fieldnames or [])
            rows = []
            for row in reader:
                if mutate(row):
                    changed += 1
                rows.append(row)
        with (target / name).open("w", encoding="utf-8", newline="") as dst:
            writer = csv.DictWriter(dst, fieldnames=fieldnames, lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
        return changed

    price_quant = Decimal("0.0001")
    cents = Decimal("0.01")

    def mutate_bar(row: dict[str, str]) -> bool:
        if date.fromisoformat(row["trade_date"]) <= cut_off:
            return False
        for column in ("raw_open_gbp", "raw_close_gbp", "adj_open_gbp", "adj_close_gbp"):
            row[column] = str((Decimal(row[column]) * multiplier).quantize(price_quant))
        row["adv_20d_gbp"] = str((Decimal(row["adv_20d_gbp"]) / Decimal("100")).quantize(cents))
        row["bid_ask_spread_bps"] = str(Decimal(row["bid_ask_spread_bps"]) * Decimal("10"))
        return True

    def mutate_borrow(row: dict[str, str]) -> bool:
        if date.fromisoformat(row["trade_date"]) <= cut_off:
            return False
        row["locate_status"] = "UNAVAILABLE"
        row["available_shares"] = "0"
        row["borrow_fee_bps"] = str(Decimal(row["borrow_fee_bps"]) * Decimal("10"))
        return True

    def mutate_membership(row: dict[str, str]) -> bool:
        exit_date = row["exit_date"]
        if exit_date and date.fromisoformat(exit_date) <= cut_off:
            return False
        if date.fromisoformat(row["effective_date"]) > cut_off:
            return False
        row["exit_date"] = first_test_date.isoformat()
        return True

    return {
        "bars_perturbed": rewrite("market_bars.csv", mutate_bar),
        "borrow_quotes_perturbed": rewrite("borrow_quotes.csv", mutate_borrow),
        "memberships_perturbed": rewrite("memberships.csv", mutate_membership),
    }
