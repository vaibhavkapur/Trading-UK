"""Offline portfolio demonstration script: prices three synthetic gilts and stresses ±25bp."""

from __future__ import annotations

import platform
import time

from gilt_analytics.dashboard.terminal import render_scenario_dashboard
from gilt_analytics.errors import UnsupportedInstrumentError
from gilt_analytics.service import GiltAnalyticsService


def main() -> None:
    t0 = time.perf_counter()
    service = GiltAnalyticsService()
    summary, outcomes, audit = service.run_portfolio_and_scenarios(correlation_id="DEMO-UK-GILT-001")
    boot_curve, _ = service.build_bootstrapped_curve(correlation_id="DEMO-UK-BOOT-001")
    benchmarks = service.run_benchmarks(include_live_quantlib=True)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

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

    # Demonstrate explicit domain control: index-linked gilt rejection
    print("\n6. DOMAIN CONTROL CHECK — INDEX-LINKED GILT REJECTION")
    print("-" * 96)
    try:
        service.price_gilt("GB00SYNIL019")
    except UnsupportedInstrumentError as exc:
        print(f"  [EXPECTED REJECTION] {exc}")

    print(
        f"\nMeasured offline demo runtime: {elapsed_ms:.2f} ms "
        f"(Python {platform.python_version()} on {platform.system()} {platform.machine()}, "
        f"3 gilts, 9 curve scenarios, 8-instrument bootstrap, {len(benchmarks)} reference benchmarks)"
    )


if __name__ == "__main__":
    main()
