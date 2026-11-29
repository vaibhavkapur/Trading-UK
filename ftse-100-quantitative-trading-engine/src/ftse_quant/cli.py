"""Command-line interface for the FTSE 100 Quantitative Trading Engine."""

from __future__ import annotations

import argparse
from dataclasses import replace
from datetime import date
from decimal import Decimal
import json
from pathlib import Path
import sys
import time
from typing import List, Optional

from ftse_quant.analytics.registry import ExperimentRegistry, RESEARCH_DISCLAIMER
from ftse_quant.analytics.walk_forward import (
    run_chronological_split,
    run_cost_sensitivity,
    run_walk_forward,
)
from ftse_quant.config import BacktestConfig, CostConfig
from ftse_quant.data.store import PointInTimeStore
from ftse_quant.data.synthetic import (
    export_dataset_to_fixtures,
    generate_synthetic_ftse_dataset,
    load_dataset_from_fixtures,
)
from ftse_quant.data.validation import validate_dataset
from ftse_quant.engine import QuantitativeEngine
from ftse_quant.models import (
    CostBreakdown,
    Fill,
    Order,
    OrderReason,
    OrderStatus,
    Side,
    new_correlation_id,
)
from ftse_quant.portfolio.controls import ExecutionReconciler, RiskControlEngine


DEFAULT_FIXTURES_DIR = Path("fixtures/synth_ftse100")
DEFAULT_CONFIG_PATH = Path("configs/default_uk_base.json")
DEFAULT_REPORTS_DIR = Path("reports")


def _load_or_build_store(fixtures_dir: Path) -> PointInTimeStore:
    if (fixtures_dir / "prices.csv").exists():
        dataset = load_dataset_from_fixtures(fixtures_dir)
    else:
        dataset = generate_synthetic_ftse_dataset()
        export_dataset_to_fixtures(dataset, fixtures_dir)
    report = validate_dataset(dataset)
    if not report.passed:
        raise RuntimeError(f"Dataset validation failed: {report.errors[:5]}")
    return PointInTimeStore.from_dataset(dataset)


def _run_failure_recovery_demo(store: PointInTimeStore, config: BacktestConfig) -> dict:
    """Demonstrate stale-data rejection and ambiguous-retry reconciliation recovery."""
    # Scenario A: Stale-data guard blocks trading after delisting / stale quote
    controls = RiskControlEngine(config.risk_controls)
    stale_eval_date = date(2023, 8, 1)  # SYN_CARL delisted in May 2022
    stale_violations = controls.validate_freshness(
        store=store,
        tickers=["SYN_ASTR", "SYN_CARL"],
        evaluation_date=stale_eval_date,
    )

    # Scenario B: Simulated transport timeout -> ambiguous order -> reconcile before retry
    corr_id = new_correlation_id("recovery")
    order = Order(
        client_order_id=f"{corr_id}-2024-01-03-SYN_ASTR-001",
        correlation_id=corr_id,
        ticker="SYN_ASTR",
        side=Side.BUY,
        quantity=500,
        signal_date=date(2024, 1, 2),
        execution_date=date(2024, 1, 3),
        reference_price=Decimal("45.0000"),
        reason=OrderReason.REBALANCE,
        estimated_notional=Decimal("22500.00"),
    )
    reconciler = ExecutionReconciler(require_reconciliation=True)
    first_status = reconciler.register_submission(order)
    # Transport times out before ACK returns -> mark ambiguous
    reconciler.mark_ambiguous(order.client_order_id)
    blind_retry_status = reconciler.register_submission(order)

    # Venue fill ledger reveals the original order WAS actually filled before timeout
    venue_fill = Fill(
        fill_id="VENUE-FILL-9001",
        client_order_id=order.client_order_id,
        correlation_id=corr_id,
        ticker=order.ticker,
        side=order.side,
        quantity=order.quantity,
        execution_date=order.execution_date,
        execution_timestamp_utc="2024-01-03T08:00:00Z",
        reference_open_price=Decimal("45.0000"),
        fill_price=Decimal("45.0225"),
        gross_notional=Decimal("22511.25"),
        costs=CostBreakdown(
            spread_cost=Decimal("11.25"),
            commission=Decimal("11.26"),
            sdrt_tax=Decimal("112.56"),
            ptm_levy=Decimal("1.00"),
        ),
        net_cash_flow=Decimal("-22636.07"),
        reason=OrderReason.REBALANCE,
    )
    recon_outcome = reconciler.reconcile_before_retry(order, venue_fills=[venue_fill])

    return {
        "stale_data_violations": [
            {"rule": v.rule_name, "ticker": v.ticker, "message": v.message}
            for v in stale_violations
        ],
        "ambiguous_retry": {
            "client_order_id": order.client_order_id,
            "initial_status": first_status.value,
            "blind_retry_status": blind_retry_status.value,
            "reconciled_status": recon_outcome.status.value,
            "allow_retry": recon_outcome.allow_retry,
            "message": recon_outcome.message,
        },
    }


def cmd_generate_fixtures(args: argparse.Namespace) -> int:
    dataset = generate_synthetic_ftse_dataset(seed=args.seed)
    validation = validate_dataset(dataset)
    if not validation.passed:
        print(f"ERROR: Generated synthetic dataset failed validation: {validation.errors}", file=sys.stderr)
        return 1
    out_dir = export_dataset_to_fixtures(dataset, Path(args.output))
    with PointInTimeStore.from_dataset(dataset) as store:
        ds_hash = store.dataset_hash()
    print(f"Generated synthetic FTSE-like fixtures at: {out_dir}")
    print(f"Stats: {json.dumps(validation.stats)} | Dataset Hash: {ds_hash}")
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    t0 = time.perf_counter()
    fixtures_dir = Path(args.fixtures)
    config_path = Path(args.config)
    reports_dir = Path(args.output_dir)

    config = BacktestConfig.from_json_file(config_path) if config_path.exists() else BacktestConfig()

    with _load_or_build_store(fixtures_dir) as store:
        engine = QuantitativeEngine(store)

        # 1. Benchmark (point-in-time equal weight)
        bench_cfg = replace(
            config,
            signal=replace(config.signal, strategy="equal_weight"),
            portfolio=replace(config.portfolio, cash_buffer=Decimal("0.005")),
        )
        bench_res = engine.run_backtest(bench_cfg)

        # 2. Active strategies
        mom_trend_cfg = replace(config, signal=replace(config.signal, strategy="momentum_trend"))
        mom_cfg = replace(config, signal=replace(config.signal, strategy="momentum"))
        trend_cfg = replace(config, signal=replace(config.signal, strategy="trend"))

        mom_trend_res = engine.run_backtest(mom_trend_cfg, benchmark_result=bench_res)
        mom_res = engine.run_backtest(mom_cfg, benchmark_result=bench_res)
        trend_res = engine.run_backtest(trend_cfg, benchmark_result=bench_res)

        # 3. Chronological split & walk-forward on primary strategy (momentum_trend)
        chrono_split = run_chronological_split(store, mom_trend_cfg)
        wf_report = run_walk_forward(store, mom_trend_cfg)

        # 4. Transaction cost sensitivity analysis
        cost_rows = run_cost_sensitivity(store, mom_trend_cfg)

        # 5. Operational failure/recovery demonstration
        recovery = _run_failure_recovery_demo(store, mom_trend_cfg)

        # 6. Publish reproducible experiment manifest & report
        registry = ExperimentRegistry(reports_dir)
        artifacts = registry.publish_experiment(
            primary_result=mom_trend_res,
            benchmark_result=bench_res,
            additional_results={"momentum": mom_res, "trend": trend_res},
            walk_forward=wf_report,
            chrono_split=chrono_split,
            cost_sensitivity=cost_rows,
            run_label="demo",
        )

    elapsed = time.perf_counter() - t0
    print("=" * 84)
    print("FTSE 100 QUANTITATIVE TRADING ENGINE — OFFLINE SYNTHETIC DEMO")
    print("=" * 84)
    print(RESEARCH_DISCLAIMER)
    print(f"Dataset Hash: {mom_trend_res.dataset_hash} | Config Hash: {mom_trend_res.config_hash}")
    print(f"Period: {mom_trend_res.metrics.start_date} -> {mom_trend_res.metrics.end_date} ({mom_trend_res.metrics.trading_days} LSE sessions)")
    print()

    print("1) Strategy Comparison (UK Base Cost Regime: 5 bps half-spread, 5 bps comm, 50 bps SDRT on buys, £1 PTM)")
    print(f"{'Strategy':<24} {'TotRet':>9} {'CAGR':>8} {'Vol':>8} {'Sharpe':>8} {'MaxDD':>9} {'Turn/yr':>9} {'AllInCost':>12} {'Recon':>6}")
    print("-" * 98)
    for label, res in (
        ("momentum_trend", mom_trend_res),
        ("momentum", mom_res),
        ("trend", trend_res),
        ("equal_weight_benchmark", bench_res),
    ):
        m = res.metrics
        rec = "OK" if res.simulation.reconciliation.reconciled else "FAIL"
        print(
            f"{label:<24} {m.total_return*100:>8.2f}% {m.cagr*100:>7.2f}% "
            f"{m.annualized_volatility*100:>7.2f}% {m.sharpe_ratio:>8.2f} "
            f"{m.max_drawdown*100:>8.2f}% {m.annualized_turnover_two_way*100:>8.1f}% "
            f"£{m.total_all_in_costs_gbp:>10,.2f} {rec:>6}"
        )
    print()

    print("2) Cost Sensitivity (momentum_trend)")
    print(f"{'Regime':<20} {'TotRet':>9} {'CAGR':>8} {'Sharpe':>8} {'ExplicitFee':>12} {'SpreadCost':>12} {'Discrep':>9} {'Recon':>6}")
    print("-" * 90)
    for row in cost_rows:
        print(
            f"{row.regime_name:<20} {row.total_return*100:>8.2f}% {row.cagr*100:>7.2f}% "
            f"{row.sharpe_ratio:>8.2f} £{row.total_explicit_costs_gbp:>10,.2f} "
            f"£{row.total_spread_costs_gbp:>10,.2f} £{row.discrepancy_gbp:>7,.2f} "
            f"{'OK' if row.reconciled else 'FAIL':>6}"
        )
    print()

    print(f"3) Walk-Forward Out-of-Sample ({len(wf_report.folds)} chronological folds)")
    print(
        f"   Stitched OOS Strategy : Return={wf_report.stitched_oos_total_return*100:.2f}%, "
        f"CAGR={wf_report.stitched_oos_cagr*100:.2f}%, Sharpe={wf_report.stitched_oos_sharpe:.2f}, "
        f"MaxDD={wf_report.stitched_oos_max_drawdown*100:.2f}%"
    )
    print(
        f"   Stitched OOS Benchmark: Return={wf_report.stitched_benchmark_total_return*100:.2f}%, "
        f"CAGR={wf_report.stitched_benchmark_cagr*100:.2f}%, Sharpe={wf_report.stitched_benchmark_sharpe:.2f}"
    )
    print()

    print("4) Operational Controls & Failure/Recovery Scenario")
    for v in recovery["stale_data_violations"]:
        print(f"   [BLOCKED] {v['rule']} ({v['ticker']}): {v['message']}")
    ar = recovery["ambiguous_retry"]
    print(f"   [TIMEOUT] Order {ar['client_order_id']}: blind retry -> {ar['blind_retry_status']}")
    print(f"   [RECONCILED] {ar['message']} (allow_retry={ar['allow_retry']})")
    print()

    print("5) Published Experiment Artifacts")
    print(f"   Run Dir : {artifacts.run_dir}")
    print(f"   Report  : {artifacts.report_path}")
    print(f"   Manifest: {artifacts.manifest_path}")
    print(f"   Trades  : {artifacts.trades_path}")
    print(f"   Elapsed : {elapsed:.2f}s")
    return 0


def cmd_backtest(args: argparse.Namespace) -> int:
    config = BacktestConfig.from_json_file(Path(args.config))
    if args.strategy:
        config = replace(config, signal=replace(config.signal, strategy=args.strategy))
    with _load_or_build_store(Path(args.fixtures)) as store:
        engine = QuantitativeEngine(store)
        res = engine.run_backtest(config)
        if args.output_dir:
            registry = ExperimentRegistry(Path(args.output_dir))
            artifacts = registry.publish_experiment(res, run_label=config.signal.strategy)
            print(f"Published report: {artifacts.report_path}")
        print(json.dumps(res.metrics.to_dict(), indent=2, sort_keys=True))
    return 0


def cmd_walk_forward(args: argparse.Namespace) -> int:
    config = BacktestConfig.from_json_file(Path(args.config))
    with _load_or_build_store(Path(args.fixtures)) as store:
        wf = run_walk_forward(store, config)
        print(json.dumps(wf.to_dict(), indent=2, sort_keys=True))
    return 0


def cmd_sensitivity(args: argparse.Namespace) -> int:
    config = BacktestConfig.from_json_file(Path(args.config))
    with _load_or_build_store(Path(args.fixtures)) as store:
        rows = run_cost_sensitivity(store, config)
        print(json.dumps([r.to_dict() for r in rows], indent=2, sort_keys=True))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ftse-quant",
        description="FTSE 100 Quantitative Trading Engine (offline synthetic research prototype)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_gen = sub.add_parser("generate-fixtures", help="Generate deterministic synthetic FTSE fixtures.")
    p_gen.add_argument("--seed", type=int, default=42, help="Deterministic PRNG seed.")
    p_gen.add_argument("--output", default=str(DEFAULT_FIXTURES_DIR), help="Fixtures output directory.")
    p_gen.set_defaults(func=cmd_generate_fixtures)

    p_demo = sub.add_parser("demo", help="Run full offline demo comparing momentum, trend, and benchmark.")
    p_demo.add_argument("--fixtures", default=str(DEFAULT_FIXTURES_DIR), help="Fixtures directory.")
    p_demo.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="Backtest JSON config.")
    p_demo.add_argument("--output-dir", default=str(DEFAULT_REPORTS_DIR), help="Directory for reports & manifests.")
    p_demo.set_defaults(func=cmd_demo)

    p_bt = sub.add_parser("backtest", help="Run a single strategy backtest.")
    p_bt.add_argument("--fixtures", default=str(DEFAULT_FIXTURES_DIR))
    p_bt.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    p_bt.add_argument("--strategy", default=None, choices=("momentum", "trend", "momentum_trend", "equal_weight"))
    p_bt.add_argument("--output-dir", default=None)
    p_bt.set_defaults(func=cmd_backtest)

    p_wf = sub.add_parser("walk-forward", help="Run chronological walk-forward analysis.")
    p_wf.add_argument("--fixtures", default=str(DEFAULT_FIXTURES_DIR))
    p_wf.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    p_wf.set_defaults(func=cmd_walk_forward)

    p_sens = sub.add_parser("sensitivity", help="Run transaction cost sensitivity sweep.")
    p_sens.add_argument("--fixtures", default=str(DEFAULT_FIXTURES_DIR))
    p_sens.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    p_sens.set_defaults(func=cmd_sensitivity)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
