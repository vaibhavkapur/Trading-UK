"""Command-line interface for the European Options Pricing Engine."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from options_engine.api.http_server import run_stdlib_server
from options_engine.benchmarks.quantlib_crosscheck import run_local_timing_benchmark
from options_engine.config import load_config
from options_engine.models import PricingRequest
from options_engine.portfolio.scenarios import render_scenario_ascii
from options_engine.service import PricingService


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="options-engine",
        description="European Options Pricing Engine (offline simulation CLI)",
    )
    parser.add_argument("--config", type=Path, default=None, help="Path to JSON configuration file")
    sub = parser.add_subparsers(dest="command", required=True)

    p_chain = sub.add_parser("chain", help="Price the synthetic UK/EU option chain fixture")
    p_chain.add_argument("--fixture", type=Path, default=None)
    p_chain.add_argument("--json", action="store_true", dest="as_json")

    p_surf = sub.add_parser("surface", help="Run volatility surface interpolation and static-arbitrage diagnostics")
    p_surf.add_argument("--fixture", type=Path, default=None)
    p_surf.add_argument("--surface-key", default="clean_surface", choices=["clean_surface", "arbitrage_surface"])
    p_surf.add_argument("--query-strike", type=float, default=8150.0)
    p_surf.add_argument("--query-expiry", type=float, default=0.35)
    p_surf.add_argument("--json", action="store_true", dest="as_json")

    p_port = sub.add_parser("portfolio", help="Aggregate portfolio Greeks and render scenario dashboard")
    p_port.add_argument("--fixture", type=Path, default=None)
    p_port.add_argument("--horizon-days", type=int, default=0)
    p_port.add_argument("--json", action="store_true", dest="as_json")

    p_bench = sub.add_parser("benchmark", help="Run benchmark cross-check (and optional timing)")
    p_bench.add_argument("--fixture", type=Path, default=None)
    p_bench.add_argument("--timing-iterations", type=int, default=5000)
    p_bench.add_argument("--json", action="store_true", dest="as_json")

    p_serve = sub.add_parser("serve", help="Start local HTTP JSON pricing API server")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8000)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    config = load_config(args.config)
    service = PricingService(config=config)

    if args.command == "chain":
        val_time, entries = service.load_option_chain_fixture(args.fixture)
        rows = []
        for contract, market in entries:
            res = service.price(PricingRequest(contract=contract, market=market, valuation_time=val_time))
            iv_val = None
            if market.market_price is not None and not res.is_expired:
                iv_res = service.implied_volatility(contract, market, market.market_price, valuation_time=val_time)
                iv_val = iv_res.implied_volatility
            rows.append({"strike": float(contract.strike), "pricing": res.to_dict(), "implied_vol": iv_val})

        if args.as_json:
            print(json.dumps(rows, indent=2))
            return 0

        print(
            f"{'Contract':<26} {'Model':<8} {'Strike':>8} {'Price':>10} {'IV %':>8} "
            f"{'Delta':>8} {'Gamma':>10} {'Vega/1%':>9} {'Theta/d':>9}"
        )
        print("-" * 105)
        for row in rows:
            p = row["pricing"]
            g = p["greeks"]
            iv_str = f"{row['implied_vol'] * 100:7.2f}%" if row["implied_vol"] is not None else "     N/A"
            print(
                f"{p['contract_id']:<26} {p['model']:<8} {row['strike']:>8.1f} "
                f"{p['unit_price']:>10.4f} {iv_str:>8} "
                f"{g['delta']:>8.4f} {g['gamma']:>10.6f} "
                f"{g['vega_per_1pct']:>9.4f} {g['theta_per_day']:>9.4f}"
            )
        return 0

    if args.command == "surface":
        surface = service.load_vol_surface_fixture(args.fixture, key=args.surface_key)
        diag = service.diagnose_surface(surface)
        interp = surface.implied_volatility(args.query_strike, args.query_expiry)
        output = {"diagnostics": diag.to_dict(), "interpolation": interp.to_dict()}
        if args.as_json:
            print(json.dumps(output, indent=2))
            return 0
        print(f"Surface: {surface.underlying} ({args.surface_key}) | Arbitrage-free: {diag.is_arbitrage_free} | Checks: {diag.checks_run} | Violations: {len(diag.violations)}")
        print(f"Query K={interp.strike}, T={interp.expiry_years}y -> IV={interp.implied_volatility * 100:.2f}% (w={interp.total_variance:.6f}, extrap_K={interp.extrapolated_strike}, extrap_T={interp.extrapolated_expiry})")
        for v in diag.violations[:10]:
            print(f"  - [{v.check_type}] {v.message}")
        return 0

    if args.command == "portfolio":
        val_time, positions = service.load_portfolio_fixture(args.fixture)
        rep = service.evaluate_portfolio(positions, val_time)
        dash = service.run_scenarios(positions, val_time, horizon_days=args.horizon_days)
        if args.as_json:
            print(json.dumps({"valuation": rep.to_dict(), "scenarios": dash.to_dict()}, indent=2))
            return 0
        for ccy, tot in rep.totals_by_currency.items():
            print(
                f"[{ccy}] Positions={tot.position_count} MV={tot.total_market_value:,.2f} "
                f"DeltaNotional={tot.net_delta_notional:,.2f} Vega/1%={tot.net_vega_per_1pct_cash:,.2f} "
                f"Theta/d={tot.net_theta_per_day_cash:,.2f}"
            )
            print(render_scenario_ascii(dash, ccy))
        return 0

    if args.command == "benchmark":
        suite = service.run_benchmarks(args.fixture)
        timings = run_local_timing_benchmark(iterations=args.timing_iterations)
        if args.as_json:
            print(json.dumps({"suite": suite.to_dict(), "timings": [t.to_dict() for t in timings]}, indent=2))
            return 0
        print(
            f"Benchmark Suite: {suite.cases_passed}/{suite.cases_run} passed | "
            f"QuantLib live: {suite.quantlib_live_available} | "
            f"Max price diff: {suite.max_price_diff:.2e} | Max Greek diff: {suite.max_greek_diff:.2e}"
        )
        for t in timings:
            print(
                f"  {t.workload}: {t.ops_per_second:,.0f} ops/sec "
                f"({t.iterations} runs in {t.elapsed_seconds:.3f}s on Python {t.python_version} / {t.platform_info})"
            )
        return 0 if suite.all_passed else 1

    if args.command == "serve":
        run_stdlib_server(host=args.host, port=args.port, service=service)
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
