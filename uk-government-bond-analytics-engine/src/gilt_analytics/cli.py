"""Command-line entry point for the UK Government Bond Analytics Engine."""

from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import date
from decimal import Decimal
import json
import sys
from typing import List, Optional

from gilt_analytics.api.http_server import create_http_server
from gilt_analytics.dashboard.terminal import render_scenario_dashboard
from gilt_analytics.service import GiltAnalyticsService, _json_default


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gilt-analytics",
        description="UK Government Bond Analytics Engine (offline conventional gilt pricing & curve risk).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="Run the 3-gilt offline portfolio valuation and ±25bp scenario dashboard.")

    p_price = sub.add_parser("price", help="Price a single conventional UK gilt by ISIN.")
    p_price.add_argument("--isin", required=True, help="Gilt ISIN (e.g., GB00SYN00104).")
    p_price.add_argument("--trade-date", default=None, help="Trade date YYYY-MM-DD.")
    p_price.add_argument("--clean-price", default=None, help="Clean price per £100 nominal.")
    p_price.add_argument("--ytm", type=float, default=None, help="Annualised semi-annual YTM (e.g., 0.045).")

    p_curve = sub.add_parser("curve", help="Display GBP zero curve (BoE synthetic or bootstrapped).")
    p_curve.add_argument("--source", choices=["boe", "bootstrap"], default="boe")
    p_curve.add_argument(
        "--interpolation",
        choices=["cubic_spline_zero", "linear_zero", "log_linear_df"],
        default="cubic_spline_zero",
    )

    sub.add_parser("benchmark", help="Run QuantLib / offline reference benchmark verification.")

    p_serve = sub.add_parser("serve", help="Start local stdlib JSON HTTP API server.")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8000)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    service = GiltAnalyticsService()

    if args.command == "demo":
        summary, outcomes, audit = service.run_portfolio_and_scenarios()
        boot_curve, _ = service.build_bootstrapped_curve()
        benchmarks = service.run_benchmarks(include_live_quantlib=True)
        print(
            render_scenario_dashboard(
                summary=summary,
                scenarios=outcomes,
                curve=service.boe_curve,
                bootstrapped_curve=boot_curve,
                benchmarks=benchmarks,
                correlation_id=audit.correlation_id,
            )
        )
        return 0

    if args.command == "price":
        td = date.fromisoformat(args.trade_date) if args.trade_date else None
        px = Decimal(args.clean_price) if args.clean_price is not None else None
        _, audit = service.price_gilt(isin=args.isin, trade_date=td, clean_price=px, ytm=args.ytm)
        print(json.dumps(asdict(audit), indent=2, default=_json_default))
        return 0

    if args.command == "curve":
        if args.source == "bootstrap":
            curve, _ = service.build_bootstrapped_curve(interpolation=args.interpolation)
        else:
            from gilt_analytics.curve.yield_curve import GBPYieldCurve

            curve = GBPYieldCurve.from_boe_fixture(
                service.config.resolve_fixture("boe_yield_curve"),
                interpolation=args.interpolation,
            )
        rows = [
            {
                "tenor": p.tenor_label,
                "maturity_years": p.maturity_years,
                "zero_rate_pct": round(curve.zero_rate(p.maturity_years) * 100.0, 4),
                "discount_factor": round(curve.discount_factor(p.maturity_years), 6),
                "par_yield_pct": round(curve.par_yield(p.maturity_years) * 100.0, 4),
            }
            for p in curve.pillars
        ]
        print(json.dumps({"curve_id": curve.curve_id, "pillars": rows}, indent=2))
        return 0

    if args.command == "benchmark":
        results = service.run_benchmarks(include_live_quantlib=True)
        print(json.dumps([asdict(r) for r in results], indent=2, default=_json_default))
        return 0 if all(r.passed for r in results) else 1

    if args.command == "serve":
        server = create_http_server(host=args.host, port=args.port)
        print(f"Serving UK Government Bond Analytics Engine on http://{args.host}:{args.port}")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            server.server_close()
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
