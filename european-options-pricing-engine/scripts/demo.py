#!/usr/bin/env python3
"""Offline portfolio demonstration for the European Options Pricing Engine.

Runs entirely from local synthetic fixtures with zero credentials or network access:
1. Prices a synthetic UK/European equity, index (BSM), and futures (Black-76) option chain
   and displays implied volatility and delta/vega sensitivity.
2. Verifies analytic Greeks against central finite differences.
3. Evaluates clean and arbitrage-violating synthetic volatility surfaces.
4. Aggregates a multi-currency UK/EU portfolio and renders the 2D spot × vol scenario dashboard.
5. Cross-checks against benchmark fixtures (and live QuantLib if installed) with measured timings.
6. Demonstrates explicit domain failure & recovery scenarios (American exercise rejection,
   stale market data rejection, and arbitrage-violating quote rejection).
"""

from __future__ import annotations

import sys
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from options_engine.benchmarks.quantlib_crosscheck import run_local_timing_benchmark  # noqa: E402
from options_engine.config import load_config  # noqa: E402
from options_engine.models import ExerciseStyle, PricingRequest  # noqa: E402
from options_engine.portfolio.scenarios import render_scenario_ascii  # noqa: E402
from options_engine.service import PricingService  # noqa: E402
from options_engine.validation import (  # noqa: E402
    NoArbitrageViolationError,
    StaleMarketDataError,
    UnsupportedExerciseStyleError,
)


def main() -> int:
    config = load_config()
    service = PricingService(config=config)

    print("=" * 108)
    print("EUROPEAN OPTIONS PRICING ENGINE — OFFLINE PORTFOLIO DEMONSTRATION")
    print(f"Mode: {config.mode} | Config Version: {config.config_version} | Day Count: {config.day_count_convention} | TZ: {config.timezone}")
    print("=" * 108)

    # 1. Synthetic UK/EU Option Chain: Pricing, IV Inversion & Delta/Vega Sensitivity
    val_time, chain = service.load_option_chain_fixture()
    print(f"\n[1] Synthetic UK/European Option Chain (Valuation Time: {val_time.isoformat()})")
    print(
        f"{'Contract ID':<26} {'Model':<8} {'Ccy':<4} {'Strike':>8} {'Mkt Px':>9} "
        f"{'Mod Px':>9} {'IV (%)':>8} {'Delta':>8} {'Gamma':>10} {'Vega/1%':>9} {'Theta/d':>9}"
    )
    print("-" * 118)
    for contract, market in chain:
        res = service.price(PricingRequest(contract=contract, market=market, valuation_time=val_time))
        iv_str = "     N/A"
        if market.market_price is not None and not res.is_expired:
            iv_res = service.implied_volatility(
                contract=contract,
                market=market,
                market_price=market.market_price,
                valuation_time=val_time,
            )
            iv_str = f"{iv_res.implied_volatility * 100:7.2f}%"
        mkt_str = f"{market.market_price:9.4f}" if market.market_price is not None else "      N/A"
        print(
            f"{contract.contract_id:<26} {res.model.value:<8} {contract.currency.value:<4} "
            f"{float(contract.strike):>8.1f} {mkt_str} {res.unit_price:>9.4f} "
            f"{iv_str:>8} {res.greeks.delta:>8.4f} {res.greeks.gamma:>10.6f} "
            f"{res.greeks.vega_per_1pct:>9.4f} {res.greeks.theta_per_day:>9.4f}"
        )

    # 2. Finite-Difference Greek Verification on sample BSM and Black-76 contracts
    print("\n[2] Analytic vs Central Finite-Difference Greek Verification")
    for idx in (2, 7):
        contract, market = chain[idx]
        fd = service.verify_greeks(contract, market, valuation_time=val_time)
        max_rel = max(c.rel_error for c in fd.checks.values())
        print(
            f"  {contract.contract_id:<26} ({fd.model.value:<7}) -> "
            f"ALL_PASSED={fd.all_passed} | max relative error={max_rel:.2e}"
        )

    # 3. Volatility Surface Interpolation & Static-Arbitrage Diagnostics
    print("\n[3] Volatility Surface Interpolation & Static-Arbitrage Diagnostics (FTSE 100)")
    clean_surf = service.load_vol_surface_fixture(key="clean_surface")
    clean_diag = service.diagnose_surface(clean_surf)
    interp = clean_surf.implied_volatility(strike=8150.0, expiry_years=0.35)
    print(
        f"  Clean surface:     arbitrage_free={clean_diag.is_arbitrage_free} "
        f"(checks={clean_diag.checks_run}, violations={len(clean_diag.violations)})"
    )
    print(
        f"  Interpolated IV at K=8150.0, T=0.35y -> {interp.implied_volatility * 100:.2f}% "
        f"(total_var={interp.total_variance:.6f}, log_m={interp.log_moneyness:+.4f})"
    )

    broken_surf = service.load_vol_surface_fixture(key="arbitrage_surface")
    broken_diag = service.diagnose_surface(broken_surf)
    print(
        f"  Perturbed surface: arbitrage_free={broken_diag.is_arbitrage_free} "
        f"(checks={broken_diag.checks_run}, violations={len(broken_diag.violations)}, "
        f"summary={broken_diag.summary_by_check})"
    )

    # 4. Portfolio Greek Aggregation & Scenario Dashboard
    print("\n[4] Portfolio Greek Aggregation & 2D Spot x Volatility Scenario Dashboard")
    port_val_time, positions = service.load_portfolio_fixture()
    port_report = service.evaluate_portfolio(positions, port_val_time)
    for ccy, tot in port_report.totals_by_currency.items():
        print(
            f"  [{ccy}] Positions={tot.position_count} | Market Value={tot.total_market_value:>12,.2f} | "
            f"Delta Notional={tot.net_delta_notional:>13,.2f} | "
            f"Gamma(1%)={tot.net_gamma_1pct_cash:>11,.2f} | "
            f"Vega/1%={tot.net_vega_per_1pct_cash:>10,.2f} | "
            f"Theta/d={tot.net_theta_per_day_cash:>9,.2f}"
        )
    print(f"  Risk Limit Breaches: {port_report.limit_breaches or 'None'}")

    dashboard = service.run_scenarios(
        positions,
        port_val_time,
        spot_shocks_pct=(-0.10, -0.05, 0.0, 0.05, 0.10),
        vol_shocks_abs=(-0.03, 0.0, 0.03),
        horizon_days=5,
    )
    for ccy in dashboard.currencies:
        print()
        print(render_scenario_ascii(dashboard, ccy))

    # 5. Benchmark Cross-Check & Measured Local Throughput
    print("\n[5] Benchmark Cross-Check & Measured Local Performance")
    bench = service.run_benchmarks()
    print(
        f"  Cases passed: {bench.cases_passed}/{bench.cases_run} | "
        f"Live QuantLib installed: {bench.quantlib_live_available} | "
        f"Max price diff: {bench.max_price_diff:.2e} | Max Greek diff: {bench.max_greek_diff:.2e}"
    )
    for t in run_local_timing_benchmark(iterations=10000):
        print(
            f"  {t.workload}: {t.ops_per_second:,.0f} ops/sec "
            f"({t.iterations} ops in {t.elapsed_seconds:.3f}s | Python {t.python_version} on {t.platform_info})"
        )

    # 6. Failure & Recovery Scenarios
    print("\n[6] Domain Control Failure & Recovery Scenarios")
    sample_contract, sample_market = chain[2]

    # Failure 6a: Unsupported American exercise style
    try:
        american = replace(sample_contract, exercise_style=ExerciseStyle.AMERICAN)
        service.price(PricingRequest(contract=american, market=sample_market, valuation_time=val_time))
    except UnsupportedExerciseStyleError as exc:
        print(f"  [REJECTED] {exc.error_code}: {exc}")

    # Failure 6b: Stale market data -> recover by refreshing market snapshot timestamp
    stale_prov = replace(sample_market.provenance, as_of=val_time - timedelta(hours=48))
    stale_market = replace(sample_market, provenance=stale_prov)
    try:
        service.price(PricingRequest(contract=sample_contract, market=stale_market, valuation_time=val_time))
    except StaleMarketDataError as exc:
        print(f"  [REJECTED] {exc.error_code}: {exc}")
        recovered = service.price(PricingRequest(contract=sample_contract, market=sample_market, valuation_time=val_time))
        print(f"  [RECOVERED] Refreshed market snapshot -> price={recovered.unit_price:.4f} (corr_id={recovered.correlation_id})")

    # Failure 6c: Arbitrage-violating quote below intrinsic bound
    try:
        service.implied_volatility(
            contract=chain[0][0],  # Deep ITM call
            market=chain[0][1],
            market_price=1.0,
            valuation_time=val_time,
        )
    except NoArbitrageViolationError as exc:
        print(f"  [REJECTED] {exc.error_code}: {exc}")

    print(f"\nAudit records captured during demo: {len(service.audit_log)}")
    print("=" * 108)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
