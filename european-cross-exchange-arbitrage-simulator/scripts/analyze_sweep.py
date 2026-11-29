#!/usr/bin/env python3
"""Offline Python analytics for European Cross-Exchange Arbitrage Simulator.

Consumes the JSON output from `eu-arb-sim sweep --out-json ...` and prints:
- Latency break-even analysis (interpolated one-way latency where realized net PnL crosses 0)
- Capture ratio (realized net PnL / expected headline gross PnL)
- Cost attribution summary (venue/settlement fees, FX spread, leg-risk unwind cost)
- ASCII latency vs realized net PnL bar chart

Standard library only (Python 3.9+), zero external dependencies.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple


def load_sweep(path: Path) -> Dict:
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if "points" not in data or not isinstance(data["points"], list):
        raise ValueError("Invalid sweep JSON: missing 'points' array")
    return data


def compute_breakeven_latency_us(points: List[Dict]) -> Optional[float]:
    """Linearly interpolate the lowest one-way latency (us) where realized net PnL crosses 0."""
    sorted_pts = sorted(points, key=lambda p: p["one_way_latency_us"])
    for i in range(len(sorted_pts) - 1):
        x0 = float(sorted_pts[i]["one_way_latency_us"])
        y0 = float(sorted_pts[i]["report"]["realized_net_pnl_eur"])
        x1 = float(sorted_pts[i + 1]["one_way_latency_us"])
        y1 = float(sorted_pts[i + 1]["report"]["realized_net_pnl_eur"])
        if y0 > 0.0 and y1 <= 0.0 and y0 != y1:
            frac = y0 / (y0 - y1)
            return x0 + frac * (x1 - x0)
    return None


def summarize_sweep(data: Dict) -> Dict:
    points = sorted(data["points"], key=lambda p: p["one_way_latency_us"])
    rows = []
    for p in points:
        r = p["report"]
        exp_gross = float(r["expected_gross_pnl_eur"])
        real_net = float(r["realized_net_pnl_eur"])
        capture_pct = (real_net / exp_gross * 100.0) if exp_gross > 1e-9 else 0.0
        attempts = int(r["attempts_submitted"])
        hedged = int(r["attempts_hedged_complete"])
        one_leg = int(r["one_leg_events"])
        hedge_rate_pct = (hedged / attempts * 100.0) if attempts > 0 else 0.0
        one_leg_rate_pct = (one_leg / attempts * 100.0) if attempts > 0 else 0.0
        rows.append(
            {
                "one_way_latency_us": int(p["one_way_latency_us"]),
                "attempts": attempts,
                "hedged": hedged,
                "one_leg": one_leg,
                "hedge_rate_pct": round(hedge_rate_pct, 2),
                "one_leg_rate_pct": round(one_leg_rate_pct, 2),
                "expected_gross_eur": round(exp_gross, 4),
                "realized_net_eur": round(real_net, 4),
                "capture_pct": round(capture_pct, 2),
                "fees_eur": round(float(r["total_fees_eur"]), 4),
                "fx_cost_eur": round(float(r["total_fx_cost_eur"]), 4),
                "unwind_cost_eur": round(float(r["total_unwind_cost_eur"]), 4),
            }
        )

    breakeven = compute_breakeven_latency_us(points)
    return {
        "fixture": data.get("fixture", "unknown"),
        "breakeven_one_way_latency_us": round(breakeven, 1) if breakeven is not None else None,
        "rows": rows,
    }


def render_ascii_curve(rows: List[Dict], width: int = 36) -> str:
    if not rows:
        return "(no sweep data)"
    max_abs = max(max(abs(r["realized_net_eur"]) for r in rows), 1.0)
    half = width // 2
    lines = ["Latency vs Realized Net PnL (EUR):"]
    for r in rows:
        val = r["realized_net_eur"]
        bars = int(round(abs(val) / max_abs * half))
        if val >= 0:
            left = " " * half
            right = "#" * bars + " " * (half - bars)
        else:
            left = " " * (half - bars) + "-" * bars
            right = " " * half
        lines.append(
            f"  {r['one_way_latency_us']:>5} us | {left}|{right} | {val:>+8.2f} EUR "
            f"(capture {r['capture_pct']:>6.1f}%, 1-leg {r['one_leg_rate_pct']:>5.1f}%)"
        )
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Analyze latency sweep JSON output.")
    parser.add_argument("sweep_json", type=Path, help="Path to sweep JSON file")
    parser.add_argument("--out-json", type=Path, default=None, help="Optional summary JSON output path")
    args = parser.parse_args(argv)

    data = load_sweep(args.sweep_json)
    summary = summarize_sweep(data)

    print("=============================================================================")
    print("  PYTHON ANALYTICS — LATENCY & COST ATTRIBUTION SUMMARY")
    print("=============================================================================")
    print(f"  Fixture: {summary['fixture']}")
    be = summary["breakeven_one_way_latency_us"]
    if be is not None:
        print(f"  Estimated Breakeven One-Way Latency: ~{be:.1f} us (realized net PnL -> 0 EUR)")
    else:
        print("  Estimated Breakeven One-Way Latency: Not crossed within sweep range")
    print("-----------------------------------------------------------------------------")
    print(render_ascii_curve(summary["rows"]))
    print("=============================================================================")

    if args.out_json is not None:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        with args.out_json.open("w", encoding="utf-8") as fh:
            json.dump(summary, fh, indent=2)
        print(f"Wrote analytics summary to {args.out_json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
