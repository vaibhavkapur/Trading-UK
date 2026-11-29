from __future__ import annotations

import argparse
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import time
from typing import Dict, List, Optional, Sequence

from gbp_fx.analytics.metrics import PerformanceMetrics, compute_performance_metrics
from gbp_fx.analytics.registry import ExperimentRegistry
from gbp_fx.analytics.walk_forward import run_cost_sensitivity, run_walk_forward
from gbp_fx.api.server import run_stdlib_api_server
from gbp_fx.config import EngineConfig, load_config
from gbp_fx.data.store import FXQuoteStore
from gbp_fx.data.synthetic import generate_synthetic_fx_fixtures
from gbp_fx.data.validation import validate_candles, validate_reference_rates
from gbp_fx.execution.brokers import LocalPaperFXBroker, OandaPracticeAdapter, OandaPracticeConfig
from gbp_fx.execution.reconciler import ExecutionReconciler
from gbp_fx.execution.simulator import FXBacktestSimulator
from gbp_fx.models import FXQuote, OrderIntent, OrderSide, QuoteType, format_utc
from gbp_fx.rates import check_cross_rate_consistency, derive_cross_quote, invert_quote
from gbp_fx.signals.pipeline import SUPPORTED_STRATEGIES


def _resolve_store(config: EngineConfig) -> FXQuoteStore:
    fixture_dir = Path(config.fixture_dir)
    if not (fixture_dir / "executable_candles.csv").exists():
        generate_synthetic_fx_fixtures(fixture_dir, seed=config.seed)
    store = FXQuoteStore()
    store.load_fixture_directory(fixture_dir)
    return store


def _verify_cross_rates(store: FXQuoteStore) -> Dict[str, str]:
    """Run triangular cross-rate and reciprocal consistency checks on fixture quotes."""
    _, panel = store.load_aligned_panel(("GBP/USD", "EUR/GBP", "GBP/JPY"))
    eur_usd_crosses = store.get_cross_quotes("EUR/USD")
    usd_jpy_crosses = store.get_cross_quotes("USD/JPY")

    max_eur_usd_err = Decimal("0")
    max_usd_jpy_err = Decimal("0")
    checked = 0

    for cq in eur_usd_crosses[:50]:
        c_gu = panel["GBP/USD"].get(cq.timestamp_utc)
        c_eg = panel["EUR/GBP"].get(cq.timestamp_utc)
        if not c_gu or not c_eg or c_gu.is_missing or c_eg.is_missing:
            continue
        q_gu = FXQuote("GBP/USD", cq.timestamp_utc, c_gu.bid_close, c_gu.ask_close)
        q_eg = FXQuote("EUR/GBP", cq.timestamp_utc, c_eg.bid_close, c_eg.ask_close)
        implied = derive_cross_quote(q_eg, q_gu)
        ok, rel = check_cross_rate_consistency(cq.mid, implied.mid)
        if not ok:
            raise AssertionError(f"EUR/USD cross mismatch: rel={rel}")
        if rel > max_eur_usd_err:
            max_eur_usd_err = rel
        # Reciprocal round-trip check
        inv = invert_quote(invert_quote(q_gu))
        ok_rec, _ = check_cross_rate_consistency(q_gu.mid, inv.mid, Decimal("0.000001"))
        if not ok_rec:
            raise AssertionError("Reciprocal round-trip tolerance breach")
        checked += 1

    for cq in usd_jpy_crosses[:50]:
        c_gu = panel["GBP/USD"].get(cq.timestamp_utc)
        c_gj = panel["GBP/JPY"].get(cq.timestamp_utc)
        if not c_gu or not c_gj or c_gu.is_missing or c_gj.is_missing:
            continue
        q_gu = FXQuote("GBP/USD", cq.timestamp_utc, c_gu.bid_close, c_gu.ask_close)
        q_gj = FXQuote("GBP/JPY", cq.timestamp_utc, c_gj.bid_close, c_gj.ask_close)
        implied = derive_cross_quote(q_gu, q_gj)
        ok, rel = check_cross_rate_consistency(cq.mid, implied.mid)
        if not ok:
            raise AssertionError(f"USD/JPY cross mismatch: rel={rel}")
        if rel > max_usd_jpy_err:
            max_usd_jpy_err = rel

    return {
        "checked_snapshots": str(checked),
        "max_eur_usd_rel_err_bps": f"{float(max_eur_usd_err) * 10000:.4f}",
        "max_usd_jpy_rel_err_bps": f"{float(max_usd_jpy_err) * 10000:.4f}",
    }


def _run_paper_exposure_replay(config: EngineConfig, store: FXQuoteStore) -> str:
    """Replay GBP/USD and EUR/GBP through LocalPaperFXBroker and report currency-level exposure."""
    sim = FXBacktestSimulator(config)
    res = sim.run(
        store=store,
        strategy="trend_following",
        pairs=("GBP/USD", "EUR/GBP"),
        correlation_id="demo-paper-replay",
    )
    # Find a representative snapshot with open multi-pair currency exposures (or final snapshot)
    rich_snap = next(
        (s for s in reversed(res.snapshots) if len(s.currency_exposures) >= 3),
        res.snapshots[-1],
    )
    lines = [
        f"   Replay Window : {format_utc(res.start_utc)} -> {format_utc(res.end_utc)} "
        f"(pairs: GBP/USD, EUR/GBP)",
        f"   Snapshot UTC  : {format_utc(rich_snap.timestamp_utc)} | Equity: £{rich_snap.equity_gbp:,.2f} | "
        f"Used Margin: £{rich_snap.used_margin_gbp:,.2f} | Free Margin: £{rich_snap.free_margin_gbp:,.2f}",
        f"   Gross FX Exp  : £{rich_snap.gross_exposure_gbp:,.2f} | Net GBP Exposure: £{rich_snap.net_gbp_exposure:,.2f} | "
        f"Cash Discrepancy: £{res.cash_discrepancy_gbp}",
        "   Currency-Level Exposure Decomposition:",
        f"   {'Currency':<10} {'Native Amount':>18} {'GBP Equivalent':>18}",
        "   " + "-" * 48,
    ]
    for exp in rich_snap.currency_exposures:
        lines.append(
            f"   {exp.currency:<10} {exp.native_amount:>18,.2f} £{exp.gbp_equivalent:>17,.2f}"
        )
    return "\n".join(lines)


def _run_failure_and_recovery_demo(config: EngineConfig, store: FXQuoteStore) -> List[str]:
    """Demonstrate deterministic failure guards and recovery paths."""
    lines: List[str] = []
    broker = LocalPaperFXBroker(config.initial_cash_gbp, config.costs, config.risk)

    # 1) Reject fill against non-executable BoE-style Reference Rate
    ref_quote = store.get_reference_as_quote("GBP/USD", datetime(2024, 6, 12, 16, 0, tzinfo=timezone.utc))
    assert ref_quote is not None
    intent_ref = OrderIntent(
        client_order_id="fail-ref-001",
        correlation_id="corr-demo-ctrl",
        pair="GBP/USD",
        side=OrderSide.BUY,
        units=Decimal("25000"),
        timestamp_utc=ref_quote.timestamp_utc,
        strategy="demo_guard",
    )
    dec_ref, _ = broker.submit_order(intent_ref, ref_quote, {"GBP/USD": ref_quote}, ref_quote.timestamp_utc)
    lines.append(f"   [BLOCKED] {dec_ref.code}: {dec_ref.message}")

    # 2) Reject execution during DST-aware FX weekend closure (Saturday UTC)
    weekend_ts = datetime(2024, 3, 16, 14, 0, tzinfo=timezone.utc)
    exec_q = FXQuote("GBP/USD", weekend_ts, Decimal("1.27300"), Decimal("1.27312"), QuoteType.EXECUTABLE, "demo")
    intent_wk = OrderIntent(
        client_order_id="fail-wknd-002",
        correlation_id="corr-demo-ctrl",
        pair="GBP/USD",
        side=OrderSide.BUY,
        units=Decimal("25000"),
        timestamp_utc=weekend_ts,
        strategy="demo_guard",
    )
    dec_wk, _ = broker.submit_order(intent_wk, exec_q, {"GBP/USD": exec_q}, weekend_ts)
    lines.append(f"   [BLOCKED] {dec_wk.code}: {dec_wk.message}")

    # 3) Drawdown circuit breaker activation & recovery
    t_open = datetime(2024, 6, 12, 13, 0, tzinfo=timezone.utc)
    broker.risk_engine.update_drawdown(Decimal("100000.00"), t_open)
    broker.risk_engine.update_drawdown(Decimal("88500.00"), t_open)  # 11.5% > 10% limit
    open_q = FXQuote("GBP/USD", t_open, Decimal("1.27500"), Decimal("1.27510"), QuoteType.EXECUTABLE, "demo")
    intent_cb = OrderIntent(
        client_order_id="fail-cb-003",
        correlation_id="corr-demo-ctrl",
        pair="GBP/USD",
        side=OrderSide.BUY,
        units=Decimal("25000"),
        timestamp_utc=t_open,
        strategy="demo_guard",
    )
    dec_cb, _ = broker.submit_order(intent_cb, open_q, {"GBP/USD": open_q}, t_open)
    lines.append(f"   [HALTED]  {dec_cb.code}: {dec_cb.message}")

    # 4) Ambiguous timeout & venue reconciliation preventing duplicate FX fill
    reconciler = ExecutionReconciler()
    amb_intent = OrderIntent(
        client_order_id="fx-ord-20240612-GBPUSD-001",
        correlation_id="corr-recon-001",
        pair="GBP/USD",
        side=OrderSide.BUY,
        units=Decimal("50000"),
        timestamp_utc=t_open,
        strategy="trend_following",
    )
    reconciler.register_submission(amb_intent)
    amb_status = reconciler.mark_ambiguous(amb_intent.client_order_id, t_open)
    blind_retry_ok = reconciler.can_submit_retry(amb_intent.client_order_id)
    recon = reconciler.reconcile_with_venue(
        amb_intent.client_order_id,
        {amb_intent.client_order_id: {"status": "FILLED", "fill_id": "VENUE-FX-7741"}},
        t_open,
    )
    lines.append(
        f"   [TIMEOUT] Order {amb_intent.client_order_id}: status={amb_status.value}, "
        f"blind_retry_allowed={blind_retry_ok}"
    )
    lines.append(
        f"   [RECON]   {recon.message} (allow_retry={recon.allow_retry})"
    )

    # 5) Practice-only guard blocking live OANDA host
    try:
        OandaPracticeAdapter(OandaPracticeConfig(base_url="https://api-fxtrade.oanda.com"))
    except PermissionError as exc:
        lines.append(f"   [GUARD]   OANDA_PRACTICE_ONLY: {exc}")

    return lines


def cmd_demo(config: EngineConfig) -> int:
    t0 = time.perf_counter()
    store = _resolve_store(config)
    try:
        meta = store.metadata
        # Validate executable candles and reference rates
        total_exec = 0
        total_missing = 0
        total_ref = 0
        for p in config.pairs:
            c_rep = validate_candles(store.get_executable_candles(p, include_missing=True))
            if not c_rep.is_valid:
                raise RuntimeError(f"Validation failed for {p}: {c_rep.errors[:3]}")
            total_exec += c_rep.total_rows
            total_missing += c_rep.missing_rows
            r_rep = validate_reference_rates(store.get_reference_rates(p))
            if not r_rep.is_valid:
                raise RuntimeError(f"Reference validation failed for {p}: {r_rep.errors[:3]}")
            total_ref += r_rep.total_rows

        cross_info = _verify_cross_rates(store)

        print("=" * 94)
        print("GBP FOREIGN EXCHANGE TRADING ENGINE — OFFLINE SYNTHETIC DEMO")
        print("=" * 94)
        print(
            f"Dataset Hash: {meta.get('dataset_hash')} | Config Hash: {config.config_hash()} | "
            f"Licence: {meta.get('licence')}"
        )
        print(
            f"Period (UTC): {meta.get('start_utc')} -> {meta.get('end_utc')} | "
            f"Executable Bars: {total_exec} (missing gaps: {total_missing}) | Reference Fixings: {total_ref}"
        )
        print(
            f"Cross-Rate Consistency ({cross_info['checked_snapshots']} snapshots): "
            f"max EUR/USD err = {cross_info['max_eur_usd_rel_err_bps']} bps | "
            f"max USD/JPY err = {cross_info['max_usd_jpy_rel_err_bps']} bps"
        )
        print()

        # 1) Strategy comparison on GBP/USD, EUR/GBP, GBP/JPY
        print("1) Strategy Comparison (GBP/USD, EUR/GBP, GBP/JPY — Retail Base Spread & Rollover)")
        print(
            f"{'Strategy':<18} {'TotRet':>8} {'CAGR':>8} {'Vol':>7} {'Sharpe':>7} "
            f"{'MaxDD':>8} {'Trades':>6} {'SpreadGBP':>11} {'RolloverGBP':>12} {'Recon':>6}"
        )
        print("-" * 94)

        sim = FXBacktestSimulator(config)
        comp_metrics: List[PerformanceMetrics] = []
        primary_result = None
        primary_metrics = None

        for strat in SUPPORTED_STRATEGIES:
            res = sim.run(store=store, strategy=strat, correlation_id=f"demo-{strat}")
            m = compute_performance_metrics(res, bars_per_year=config.strategy.bars_per_year)
            comp_metrics.append(m)
            if strat == "hybrid_regime":
                primary_result = res
                primary_metrics = m
            print(
                f"{m.strategy:<18} {m.total_return:>7.2%} {m.cagr:>7.2%} {m.annualized_vol:>6.2%} "
                f"{m.sharpe_ratio:>7.2f} {m.max_drawdown:>7.2%} {m.trade_count:>6d} "
                f"£{m.total_spread_cost_gbp:>10,.2f} £{m.total_rollover_pnl_gbp:>11,.2f} "
                f"{'OK' if res.reconciliation_ok else 'FAIL':>6}"
            )
        print()

        # 2) Portfolio Demo: Local Paper Replay & Currency-Level Exposure
        print("2) Local FX Paper Simulator Replay (GBP/USD & EUR/GBP Currency-Level Exposure)")
        print(_run_paper_exposure_replay(config, store))
        print()

        # 3) Out-of-Sample Walk-Forward Comparison
        print("3) Walk-Forward Out-of-Sample Comparison (4 Chronological Expanding Folds)")
        wf_summaries = []
        for strat in SUPPORTED_STRATEGIES:
            wf = run_walk_forward(config, store, strategy=strat, num_folds=4)
            wf_summaries.append(wf)
            print(
                f"   {strat:<18}: Stitched OOS Ret={wf.stitched_oos_return:>7.2%} | "
                f"OOS Sharpe={wf.stitched_oos_sharpe:>6.2f} | OOS MaxDD={wf.stitched_oos_max_dd:>7.2%} | "
                f"OOS Trades={wf.total_oos_trades:>4d}"
            )
        print()

        # 4) Cost Sensitivity Sweep
        print("4) Cost & Financing Sensitivity (hybrid_regime)")
        print(
            f"{'Regime':<20} {'SpMult':>6} {'Slip':>5} {'Markup':>7} {'TotRet':>8} "
            f"{'Sharpe':>7} {'SpreadGBP':>11} {'RolloverGBP':>12} {'Recon':>6}"
        )
        print("-" * 94)
        sens_rows = run_cost_sensitivity(config, store, strategy="hybrid_regime")
        for row in sens_rows:
            m = row.metrics
            print(
                f"{row.regime_name:<20} {row.spread_multiplier:>6} {row.slippage_pips:>5} "
                f"{str(row.financing_markup_bps)+'bps':>7} {m.total_return:>7.2%} "
                f"{m.sharpe_ratio:>7.2f} £{m.total_spread_cost_gbp:>10,.2f} "
                f"£{m.total_rollover_pnl_gbp:>11,.2f} {'OK' if m.cash_discrepancy_gbp == Decimal('0.00') else 'FAIL':>6}"
            )
        print()

        # 5) Operational Controls & Failure/Recovery Scenario
        print("5) Operational Controls, DST/Session Guards & Failure/Recovery Scenario")
        for line in _run_failure_and_recovery_demo(config, store):
            print(line)
        print()

        # 6) Publish reproducible report bundle
        assert primary_result is not None and primary_metrics is not None
        registry = ExperimentRegistry(Path(config.report_dir))
        out_dir = registry.publish_run(
            config=config,
            dataset_metadata=meta,
            primary_result=primary_result,
            primary_metrics=primary_metrics,
            strategy_comparison=comp_metrics,
            walk_forward_summaries=wf_summaries,
            cost_sensitivity=sens_rows,
        )
        elapsed = time.perf_counter() - t0
        print(f"Published reproducible report bundle -> {out_dir}")
        print(f"Completed offline synthetic demo in {elapsed:.2f}s (disclaimer: synthetic data only).")
    finally:
        store.close()
    return 0


def cmd_backtest(config: EngineConfig, strategy: str) -> int:
    store = _resolve_store(config)
    try:
        sim = FXBacktestSimulator(config)
        res = sim.run(store=store, strategy=strategy)
        m = compute_performance_metrics(res, bars_per_year=config.strategy.bars_per_year)
        registry = ExperimentRegistry(Path(config.report_dir))
        out_dir = registry.publish_run(
            config=config,
            dataset_metadata=store.metadata,
            primary_result=res,
            primary_metrics=m,
        )
        print(
            f"[{m.strategy} | {m.regime_name}] Return={m.total_return:.2%}, CAGR={m.cagr:.2%}, "
            f"Sharpe={m.sharpe_ratio:.2f}, MaxDD={m.max_drawdown:.2%}, "
            f"Spread=£{m.total_spread_cost_gbp}, Rollover=£{m.total_rollover_pnl_gbp}, "
            f"Recon={'OK' if res.reconciliation_ok else 'FAIL'} -> {out_dir}"
        )
    finally:
        store.close()
    return 0


def cmd_walk_forward(config: EngineConfig, strategy: str, folds: int) -> int:
    store = _resolve_store(config)
    try:
        wf = run_walk_forward(config, store, strategy=strategy, num_folds=folds)
        print(f"Walk-Forward OOS ({strategy}, {len(wf.folds)} folds):")
        for f in wf.folds:
            print(
                f"  Fold {f.fold_index}: OOS {format_utc(f.oos_start_utc)} -> {format_utc(f.oos_end_utc)} | "
                f"Ret={f.oos_return:.2%} | Sharpe={f.oos_sharpe:.2f} | MaxDD={f.oos_max_dd:.2%} | Trades={f.oos_trades}"
            )
        print(
            f"  Stitched OOS: Ret={wf.stitched_oos_return:.2%}, Sharpe={wf.stitched_oos_sharpe:.2f}, "
            f"MaxDD={wf.stitched_oos_max_dd:.2%}, Trades={wf.total_oos_trades}"
        )
    finally:
        store.close()
    return 0


def cmd_sensitivity(config: EngineConfig, strategy: str) -> int:
    store = _resolve_store(config)
    try:
        rows = run_cost_sensitivity(config, store, strategy=strategy)
        for r in rows:
            m = r.metrics
            print(
                f"{r.regime_name:<20} Ret={m.total_return:>7.2%} Sharpe={m.sharpe_ratio:>6.2f} "
                f"Spread=£{m.total_spread_cost_gbp:>10,.2f} Rollover=£{m.total_rollover_pnl_gbp:>10,.2f}"
            )
    finally:
        store.close()
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="gbp-fx",
        description="GBP Foreign Exchange Trading Engine (Offline Research & Paper Simulator)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="Run full offline synthetic demo and report generation")
    p_demo.add_argument("--config", default="configs/default_gbp_fx.json")

    p_bt = sub.add_parser("backtest", help="Run a single strategy backtest")
    p_bt.add_argument("--config", default="configs/default_gbp_fx.json")
    p_bt.add_argument("--strategy", choices=SUPPORTED_STRATEGIES, default="hybrid_regime")

    p_wf = sub.add_parser("walk-forward", help="Run chronological out-of-sample walk-forward analysis")
    p_wf.add_argument("--config", default="configs/default_gbp_fx.json")
    p_wf.add_argument("--strategy", choices=SUPPORTED_STRATEGIES, default="hybrid_regime")
    p_wf.add_argument("--folds", type=int, default=4)

    p_sens = sub.add_parser("sensitivity", help="Run spread/slippage/rollover cost sensitivity sweep")
    p_sens.add_argument("--config", default="configs/default_gbp_fx.json")
    p_sens.add_argument("--strategy", choices=SUPPORTED_STRATEGIES, default="hybrid_regime")

    p_api = sub.add_parser("api", help="Start read-only local HTTP API exposing offline simulation status")
    p_api.add_argument("--config", default="configs/default_gbp_fx.json")
    p_api.add_argument("--strategy", choices=SUPPORTED_STRATEGIES, default="hybrid_regime")
    p_api.add_argument("--host", default="127.0.0.1")
    p_api.add_argument("--port", type=int, default=8088)

    args = parser.parse_args(argv)
    cfg = load_config(Path(args.config))

    if args.command == "demo":
        return cmd_demo(cfg)
    if args.command == "backtest":
        return cmd_backtest(cfg, strategy=args.strategy)
    if args.command == "walk-forward":
        return cmd_walk_forward(cfg, strategy=args.strategy, folds=args.folds)
    if args.command == "sensitivity":
        return cmd_sensitivity(cfg, strategy=args.strategy)
    if args.command == "api":
        print(f"Serving read-only offline FX simulation API on http://{args.host}:{args.port} (/health, /summary, /exposure)")
        run_stdlib_api_server(cfg, strategy=args.strategy, host=args.host, port=args.port)
        return 0
    return 1
