#!/usr/bin/env python3
"""Offline Python 3 stdlib evaluation harness for Multi-Asset Smart Order Router JSON reports.

Validates quantity conservation invariants, numerical tolerances, and computes
net cost savings (bps and reporting currency) of SMART_NET_PRICE vs baselines.
"""

import json
import sys
from pathlib import Path
from typing import Dict, Any, List, Tuple

TOLERANCE_BPS = 1e-4
TOLERANCE_PCT = 1e-4


def evaluate_report(data: Dict[str, Any]) -> Tuple[bool, List[str], Dict[str, Any]]:
    errors: List[str] = []
    for key in ("smart_net_price", "naive_best_price", "single_primary_venue"):
        if key not in data:
            errors.append(f"missing strategy section: {key}")
    if errors:
        return False, errors, {}

    sor = data["smart_net_price"]
    naive = data["naive_best_price"]
    single = data["single_primary_venue"]

    # 1. Quantity conservation invariant on every strategy & parent
    for name, sec in (("SMART_NET_PRICE", sor), ("NAIVE_BEST_PRICE", naive), ("SINGLE_PRIMARY_VENUE", single)):
        for p in sec.get("parents", []):
            filled = p["filled_qty"]
            reserved = p["reserved_qty"]
            target = p["target_qty"]
            if filled + reserved > target:
                errors.append(
                    f"[{name}] quantity invariant violated on {p['parent_id']}: "
                    f"filled({filled}) + reserved({reserved}) > target({target})"
                )
            venue_sum = sum(s["filled_qty"] for s in p.get("venue_splits", []))
            if venue_sum != filled:
                errors.append(
                    f"[{name}] venue split sum ({venue_sum}) != parent filled ({filled}) on {p['parent_id']}"
                )

    # 2. Aggregate comparison metrics
    sor_is = float(sor["avg_impl_shortfall_bps"])
    naive_is = float(naive["avg_impl_shortfall_bps"])
    single_is = float(single["avg_impl_shortfall_bps"])

    is_savings_vs_naive = naive_is - sor_is
    is_savings_vs_single = single_is - sor_is

    sor_fill = float(sor["overall_fill_rate_pct"])
    naive_fill = float(naive["overall_fill_rate_pct"])
    single_fill = float(single["overall_fill_rate_pct"])

    if sor_fill + TOLERANCE_PCT < naive_fill:
        errors.append(f"SOR fill rate ({sor_fill:.2f}%) lower than Naive ({naive_fill:.2f}%)")
    if sor_is > naive_is + TOLERANCE_BPS:
        errors.append(f"SOR IS ({sor_is:.4f} bps) worse than Naive ({naive_is:.4f} bps)")
    if sor_is > single_is + TOLERANCE_BPS:
        errors.append(f"SOR IS ({sor_is:.4f} bps) worse than Single Primary ({single_is:.4f} bps)")

    summary = {
        "config_version": data.get("config_version", "unknown"),
        "sor_fill_rate_pct": sor_fill,
        "naive_fill_rate_pct": naive_fill,
        "single_fill_rate_pct": single_fill,
        "sor_avg_is_bps": sor_is,
        "naive_avg_is_bps": naive_is,
        "single_avg_is_bps": single_is,
        "is_improvement_vs_naive_bps": round(is_savings_vs_naive, 4),
        "is_improvement_vs_single_bps": round(is_savings_vs_single, 4),
        "sor_total_fees_rep": float(sor["total_fees_rep"]),
        "single_total_fees_rep": float(single["total_fees_rep"]),
    }

    return len(errors) == 0, errors, summary


def main() -> int:
    if len(sys.argv) < 2:
        print("Usage: evaluate_baselines.py <demo_report.json>", file=sys.stderr)
        return 2
    path = Path(sys.argv[1])
    data = json.loads(path.read_text(encoding="utf-8"))
    ok, errors, summary = evaluate_report(data)

    print("================================================================================")
    print(" Python Offline Evaluation Harness — Invariant & Tolerance Check")
    print("================================================================================")
    print(f"Config Version               : {summary.get('config_version')}")
    print(f"Fill Rate (SOR/Naive/Single) : {summary.get('sor_fill_rate_pct', 0):.2f}% / "
          f"{summary.get('naive_fill_rate_pct', 0):.2f}% / {summary.get('single_fill_rate_pct', 0):.2f}%")
    print(f"Avg IS bps (SOR/Naive/Single): {summary.get('sor_avg_is_bps', 0):+.2f} / "
          f"{summary.get('naive_avg_is_bps', 0):+.2f} / {summary.get('single_avg_is_bps', 0):+.2f} bps")
    print(f"IS Improvement vs Naive      : {summary.get('is_improvement_vs_naive_bps', 0):+.2f} bps")
    print(f"IS Improvement vs Single     : {summary.get('is_improvement_vs_single_bps', 0):+.2f} bps")

    if not ok:
        print("\nFAILED CHECKS:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print("\nALL INVARIANTS AND TOLERANCE CHECKS PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
