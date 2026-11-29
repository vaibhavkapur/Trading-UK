"""Reproducible JSON, CSV, Markdown, and self-contained interactive HTML report exporters."""

from __future__ import annotations

import csv
from decimal import Decimal
import html
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..domain.models import AggregateBucket, TCARunReport


def _fmt_opt(val: Optional[Decimal], places: int = 2) -> str:
    if val is None:
        return "N/A"
    return f"{val:.{places}f}"


def _fmt_money(val: Optional[Decimal]) -> str:
    if val is None:
        return "N/A"
    return f"{val:,.2f}"


def write_json_report(report: TCARunReport, output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return output_path


def write_csv_reports(report: TCARunReport, output_dir: Path) -> Dict[str, Path]:
    """Write normalized CSV tables for parent orders, child fills, and aggregated buckets."""
    output_dir.mkdir(parents=True, exist_ok=True)
    paths: Dict[str, Path] = {}

    parent_csv = output_dir / "parent_tca.csv"
    parent_fields = [
        "parent_order_id",
        "instrument",
        "side",
        "strategy",
        "schedule_id",
        "broker",
        "currency",
        "reporting_currency",
        "fx_rate_used",
        "order_size_bucket",
        "market_regime",
        "target_qty",
        "filled_qty",
        "unfilled_qty",
        "fill_rate_pct",
        "vwap_exec_price",
        "decision_price",
        "arrival_price",
        "interval_vwap_price",
        "interval_twap_price",
        "close_price",
        "benchmark_notional_reporting",
        "delay_cost_bps",
        "execution_cost_bps",
        "explicit_fees_bps",
        "opportunity_cost_bps",
        "total_is_bps",
        "arrival_slippage_bps",
        "vwap_slippage_bps",
        "twap_slippage_bps",
        "close_slippage_bps",
        "total_is_reporting",
        "status",
        "reason_codes",
    ]
    with parent_csv.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=parent_fields)
        writer.writeheader()
        for p in report.parent_results:
            is_m = p.implementation_shortfall
            writer.writerow(
                {
                    "parent_order_id": p.parent_order_id,
                    "instrument": p.instrument,
                    "side": p.side.value,
                    "strategy": p.strategy,
                    "schedule_id": p.schedule_id,
                    "broker": p.broker,
                    "currency": p.currency,
                    "reporting_currency": p.reporting_currency,
                    "fx_rate_used": str(p.fx_rate_used) if p.fx_rate_used is not None else "",
                    "order_size_bucket": p.order_size_bucket.value,
                    "market_regime": p.benchmarks.market_regime.value,
                    "target_qty": str(p.target_qty),
                    "filled_qty": str(p.filled_qty),
                    "unfilled_qty": str(p.unfilled_qty),
                    "fill_rate_pct": str(p.fill_rate_pct),
                    "vwap_exec_price": str(p.vwap_exec_price) if p.vwap_exec_price is not None else "",
                    "decision_price": str(p.benchmarks.decision.price) if p.benchmarks.decision.price is not None else "",
                    "arrival_price": str(p.benchmarks.arrival.price) if p.benchmarks.arrival.price is not None else "",
                    "interval_vwap_price": str(p.benchmarks.interval_vwap.price)
                    if p.benchmarks.interval_vwap.price is not None
                    else "",
                    "interval_twap_price": str(p.benchmarks.interval_twap.price)
                    if p.benchmarks.interval_twap.price is not None
                    else "",
                    "close_price": str(p.benchmarks.close.price) if p.benchmarks.close.price is not None else "",
                    "benchmark_notional_reporting": str(is_m.benchmark_notional_reporting)
                    if is_m.benchmark_notional_reporting is not None
                    else "",
                    "delay_cost_bps": str(is_m.delay_cost_bps) if is_m.delay_cost_bps is not None else "",
                    "execution_cost_bps": str(is_m.execution_cost_bps) if is_m.execution_cost_bps is not None else "",
                    "explicit_fees_bps": str(is_m.explicit_fees_bps) if is_m.explicit_fees_bps is not None else "",
                    "opportunity_cost_bps": str(is_m.opportunity_cost_bps)
                    if is_m.opportunity_cost_bps is not None
                    else "",
                    "total_is_bps": str(is_m.total_is_bps) if is_m.total_is_bps is not None else "",
                    "arrival_slippage_bps": str(p.arrival_slippage_bps) if p.arrival_slippage_bps is not None else "",
                    "vwap_slippage_bps": str(p.vwap_slippage_bps) if p.vwap_slippage_bps is not None else "",
                    "twap_slippage_bps": str(p.twap_slippage_bps) if p.twap_slippage_bps is not None else "",
                    "close_slippage_bps": str(p.close_slippage_bps) if p.close_slippage_bps is not None else "",
                    "total_is_reporting": str(is_m.total_is_reporting) if is_m.total_is_reporting is not None else "",
                    "status": p.status.value,
                    "reason_codes": ";".join(p.reason_codes),
                }
            )
    paths["parent_csv"] = parent_csv

    child_csv = output_dir / "child_fills_tca.csv"
    child_fields = [
        "fill_id",
        "parent_order_id",
        "instrument",
        "side",
        "venue",
        "broker",
        "liquidity_flag",
        "exec_ts",
        "fill_qty",
        "fill_price",
        "currency",
        "reporting_notional",
        "asof_mid_price",
        "effective_half_spread_bps",
        "arrival_slippage_bps",
        "explicit_fee_bps",
        "markout_60s_bps",
        "markout_300s_bps",
        "status",
    ]
    with child_csv.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=child_fields)
        writer.writeheader()
        for p in report.parent_results:
            for c in p.child_metrics:
                writer.writerow(
                    {
                        "fill_id": c.fill_id,
                        "parent_order_id": c.parent_order_id,
                        "instrument": c.instrument,
                        "side": c.side.value,
                        "venue": c.venue,
                        "broker": c.broker,
                        "liquidity_flag": c.liquidity_flag.value,
                        "exec_ts": c.exec_ts.isoformat(),
                        "fill_qty": str(c.fill_qty),
                        "fill_price": str(c.fill_price),
                        "currency": c.currency,
                        "reporting_notional": str(c.reporting_notional) if c.reporting_notional is not None else "",
                        "asof_mid_price": str(c.asof_mid_price) if c.asof_mid_price is not None else "",
                        "effective_half_spread_bps": str(c.effective_half_spread_bps)
                        if c.effective_half_spread_bps is not None
                        else "",
                        "arrival_slippage_bps": str(c.arrival_slippage_bps)
                        if c.arrival_slippage_bps is not None
                        else "",
                        "explicit_fee_bps": str(c.explicit_fee_bps) if c.explicit_fee_bps is not None else "",
                        "markout_60s_bps": str(c.markout_bps.get("60s"))
                        if c.markout_bps.get("60s") is not None
                        else "",
                        "markout_300s_bps": str(c.markout_bps.get("300s"))
                        if c.markout_bps.get("300s") is not None
                        else "",
                        "status": c.status.value,
                    }
                )
    paths["child_csv"] = child_csv

    agg_csv = output_dir / "aggregations.csv"
    agg_fields = [
        "dimension",
        "bucket_value",
        "order_count",
        "valid_is_count",
        "insufficient_data_count",
        "quarantined_count",
        "low_sample_warning",
        "total_benchmark_notional_reporting",
        "avg_fill_rate_pct",
        "weighted_delay_bps",
        "weighted_execution_bps",
        "weighted_fees_bps",
        "weighted_opportunity_bps",
        "weighted_total_is_bps",
        "weighted_arrival_slippage_bps",
        "weighted_vwap_slippage_bps",
        "weighted_twap_slippage_bps",
        "weighted_close_slippage_bps",
        "total_is_cost_reporting",
        "status",
    ]
    with agg_csv.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=agg_fields)
        writer.writeheader()
        for dim, buckets in report.aggregations.items():
            for b in buckets:
                writer.writerow(
                    {
                        "dimension": dim,
                        "bucket_value": b.bucket_value,
                        "order_count": b.order_count,
                        "valid_is_count": b.valid_is_count,
                        "insufficient_data_count": b.insufficient_data_count,
                        "quarantined_count": b.quarantined_count,
                        "low_sample_warning": b.low_sample_warning,
                        "total_benchmark_notional_reporting": str(b.total_benchmark_notional_reporting),
                        "avg_fill_rate_pct": str(b.avg_fill_rate_pct) if b.avg_fill_rate_pct is not None else "",
                        "weighted_delay_bps": str(b.weighted_delay_bps) if b.weighted_delay_bps is not None else "",
                        "weighted_execution_bps": str(b.weighted_execution_bps)
                        if b.weighted_execution_bps is not None
                        else "",
                        "weighted_fees_bps": str(b.weighted_fees_bps) if b.weighted_fees_bps is not None else "",
                        "weighted_opportunity_bps": str(b.weighted_opportunity_bps)
                        if b.weighted_opportunity_bps is not None
                        else "",
                        "weighted_total_is_bps": str(b.weighted_total_is_bps)
                        if b.weighted_total_is_bps is not None
                        else "",
                        "weighted_arrival_slippage_bps": str(b.weighted_arrival_slippage_bps)
                        if b.weighted_arrival_slippage_bps is not None
                        else "",
                        "weighted_vwap_slippage_bps": str(b.weighted_vwap_slippage_bps)
                        if b.weighted_vwap_slippage_bps is not None
                        else "",
                        "weighted_twap_slippage_bps": str(b.weighted_twap_slippage_bps)
                        if b.weighted_twap_slippage_bps is not None
                        else "",
                        "weighted_close_slippage_bps": str(b.weighted_close_slippage_bps)
                        if b.weighted_close_slippage_bps is not None
                        else "",
                        "total_is_cost_reporting": str(b.total_is_cost_reporting)
                        if b.total_is_cost_reporting is not None
                        else "",
                        "status": b.status.value,
                    }
                )
    paths["aggregations_csv"] = agg_csv
    return paths


def write_markdown_report(report: TCARunReport, output_path: Path) -> Path:
    """Generate a reproducible institutional Markdown TCA report with cost decomposition and caveats."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    ccy = report.reporting_currency
    lines: List[str] = [
        "# Institutional Transaction Cost Analysis Report",
        "",
        f"- **Run ID:** `{report.run_id}`",
        f"- **Correlation ID:** `{report.correlation_id}`",
        f"- **Generated (UTC):** `{report.created_at_utc.isoformat()}`",
        f"- **Config Version / Hash:** `{report.config_version}` (`{report.config_fingerprint}`)",
        f"- **Input Fingerprint (SHA-256):** `{report.input_fingerprint}`",
        f"- **Reporting Currency:** `{ccy}`",
        f"- **Order Counts:** total={report.summary_counts.get('total_orders', 0)}, "
        f"valid={report.summary_counts.get('valid_orders', 0)}, "
        f"degraded={report.summary_counts.get('degraded_orders', 0)}, "
        f"insufficient_data={report.summary_counts.get('insufficient_data_orders', 0)}, "
        f"quarantined={report.summary_counts.get('quarantined_orders', 0)}",
        "",
        "> **Sign Convention:** Positive basis points (`+bps`) represent adverse cost / shortfall; "
        "negative basis points (`-bps`) represent price improvement / savings.",
        "",
    ]

    if report.schedule_comparison:
        sc = report.schedule_comparison
        sa, sb = sc.schedule_a, sc.schedule_b
        lines.extend(
            [
                "## 1. Execution Schedule Comparison (Basis Points Decomposition)",
                "",
                f"Comparing **`{sa.bucket_value}`** vs **`{sb.bucket_value}`** "
                f"(lower total IS: **`{sc.lower_cost_schedule}`**).",
                "",
                "| Component | " + sa.bucket_value + " | " + sb.bucket_value + " | Delta (B - A) |",
                "|---|---:|---:|---:|",
                f"| Valid IS Orders | {sa.valid_is_count} / {sa.order_count} | {sb.valid_is_count} / {sb.order_count} | — |",
                f"| Benchmark Notional ({ccy}) | {_fmt_money(sa.total_benchmark_notional_reporting)} | {_fmt_money(sb.total_benchmark_notional_reporting)} | — |",
                f"| Avg Fill Rate (%) | {_fmt_opt(sa.avg_fill_rate_pct)} | {_fmt_opt(sb.avg_fill_rate_pct)} | — |",
                f"| Delay Cost (bps) | {_fmt_opt(sa.weighted_delay_bps)} | {_fmt_opt(sb.weighted_delay_bps)} | {_fmt_opt(sc.delta_delay_bps)} |",
                f"| Execution / Market Impact (bps) | {_fmt_opt(sa.weighted_execution_bps)} | {_fmt_opt(sb.weighted_execution_bps)} | {_fmt_opt(sc.delta_execution_bps)} |",
                f"| Explicit Fees & Taxes (bps) | {_fmt_opt(sa.weighted_fees_bps)} | {_fmt_opt(sb.weighted_fees_bps)} | {_fmt_opt(sc.delta_fees_bps)} |",
                f"| Opportunity Cost (bps) | {_fmt_opt(sa.weighted_opportunity_bps)} | {_fmt_opt(sb.weighted_opportunity_bps)} | {_fmt_opt(sc.delta_opportunity_bps)} |",
                f"| **Total Implementation Shortfall (bps)** | **{_fmt_opt(sa.weighted_total_is_bps)}** | **{_fmt_opt(sb.weighted_total_is_bps)}** | **{_fmt_opt(sc.delta_total_is_bps)}** |",
                f"| Interval VWAP Slippage (bps) | {_fmt_opt(sa.weighted_vwap_slippage_bps)} | {_fmt_opt(sb.weighted_vwap_slippage_bps)} | {_fmt_opt(sc.delta_vwap_slippage_bps)} |",
                f"| Interval TWAP Slippage (bps) | {_fmt_opt(sa.weighted_twap_slippage_bps)} | {_fmt_opt(sb.weighted_twap_slippage_bps)} | — |",
                f"| Total IS Cost ({ccy}) | {_fmt_money(sa.total_is_cost_reporting)} | {_fmt_money(sb.total_is_cost_reporting)} | {_fmt_money(sc.delta_total_cost_reporting)} |",
                "",
            ]
        )
        for note in sc.caveat_notes:
            lines.append(f"- *Caveat:* {note}")
        lines.append("")

    def _render_agg_section(title: str, buckets: tuple[AggregateBucket, ...]) -> None:
        if not buckets:
            return
        lines.extend(
            [
                f"## {title}",
                "",
                "| Bucket | Orders (Valid) | Fill Rate (%) | Delay (bps) | Exec (bps) | Fees (bps) | Opp (bps) | Total IS (bps) | VWAP Slip (bps) | Status |",
                "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|",
            ]
        )
        for b in buckets:
            flag = " [LOW_N]" if b.low_sample_warning else ""
            lines.append(
                f"| {b.bucket_value} | {b.order_count} ({b.valid_is_count}) | {_fmt_opt(b.avg_fill_rate_pct)} | "
                f"{_fmt_opt(b.weighted_delay_bps)} | {_fmt_opt(b.weighted_execution_bps)} | "
                f"{_fmt_opt(b.weighted_fees_bps)} | {_fmt_opt(b.weighted_opportunity_bps)} | "
                f"{_fmt_opt(b.weighted_total_is_bps)} | {_fmt_opt(b.weighted_vwap_slippage_bps)} | "
                f"{b.status.value}{flag} |"
            )
        lines.append("")

    _render_agg_section("2. Breakdown by Strategy", report.aggregations.get("strategy", ()))
    _render_agg_section("3. Breakdown by Order Size (% ADV)", report.aggregations.get("order_size", ()))
    _render_agg_section("4. Breakdown by Market Condition", report.aggregations.get("market_condition", ()))

    if report.venue_attribution:
        lines.extend(
            [
                "## 5. Venue Execution Quality Attribution (Child Fills)",
                "",
                f"| Venue | Fills | Notional ({ccy}) | Passive Share (%) | Eff. Half-Spread (bps) | Arrival Slip (bps) | Explicit Fee (bps) | Markout +60s (bps) | Markout +300s (bps) |",
                "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for v in report.venue_attribution:
            lines.append(
                f"| {v.venue} | {v.fill_count} | {_fmt_money(v.total_notional_reporting)} | "
                f"{_fmt_opt(v.passive_share_pct)} | {_fmt_opt(v.weighted_effective_half_spread_bps)} | "
                f"{_fmt_opt(v.weighted_arrival_slippage_bps)} | {_fmt_opt(v.weighted_explicit_fee_bps)} | "
                f"{_fmt_opt(v.weighted_markout_60s_bps)} | {_fmt_opt(v.weighted_markout_300s_bps)} |"
            )
        lines.append("")

    lines.extend(
        [
            "## 6. Sample-Selection & Causal Inference Limitations",
            "",
            "- **Adverse Selection & Endogeneity:** Passive limit orders fill disproportionately when market prices move against the trader's limit; comparing passive vs aggressive fill prices without conditioning on unfilled opportunity cost understates passive cost.",
            "- **Alpha-Driven Urgency Bias:** In live trading, aggressive IS schedules are often selected for orders with stronger short-term alpha decay, creating selection bias if schedules are compared outside a randomized A/B experiment.",
            "- **Benchmark Sensitivity:** Opportunity cost depends on closing-auction prices, which carry unhedgeable end-of-day variance unrelated to intraday routing quality.",
            "- **Synthetic Simulation Scope:** Results in offline mode reflect simulated synthetic market microstructure and illustrative UK SDRT/fee schedules, not live venue fills.",
            "",
        ]
    )

    output_path.write_text("\n".join(lines), encoding="utf-8")
    return output_path


def _svg_schedule_bar_chart(report: TCARunReport) -> str:
    """Render an inline SVG horizontal grouped bar chart of bps cost decomposition by schedule."""
    schedules = report.aggregations.get("schedule", ())
    if not schedules:
        return "<p>No schedule buckets available for chart.</p>"

    components = [
        ("Delay", "weighted_delay_bps", "#3b82f6"),
        ("Execution", "weighted_execution_bps", "#ef4444"),
        ("Fees", "weighted_fees_bps", "#f59e0b"),
        ("Opportunity", "weighted_opportunity_bps", "#8b5cf6"),
        ("Total IS", "weighted_total_is_bps", "#0f172a"),
    ]
    vals = [
        abs(float(getattr(b, attr)))
        for b in schedules
        for _, attr, _ in components
        if getattr(b, attr) is not None
    ]
    max_abs = max(vals) if vals else 10.0
    max_abs = max(max_abs, 1.0)

    width = 760
    row_h = 26
    block_h = len(components) * row_h + 38
    height = 50 + len(schedules) * block_h
    zero_x = 290.0
    bar_span = 360.0

    svg_parts = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" style="max-width:{width}px;font-family:system-ui,sans-serif;background:#ffffff;border:1px solid #e2e8f0;border-radius:8px;">',
        f'<line x1="{zero_x}" y1="30" x2="{zero_x}" y2="{height - 15}" stroke="#94a3b8" stroke-dasharray="4,3"/>',
        f'<text x="{zero_x}" y="20" text-anchor="middle" font-size="11" fill="#475569">0 bps</text>',
        f'<text x="{zero_x + bar_span * 0.5}" y="20" text-anchor="middle" font-size="11" fill="#b91c1c">+bps (Cost)</text>',
        f'<text x="{zero_x - 70}" y="20" text-anchor="middle" font-size="11" fill="#15803d">-bps (Savings)</text>',
    ]

    y = 42
    for sched in schedules:
        svg_parts.append(
            f'<text x="16" y="{y}" font-size="13" font-weight="700" fill="#0f172a">{html.escape(sched.bucket_value)}</text>'
        )
        y += 14
        for label, attr, color in components:
            raw_v = getattr(sched, attr)
            svg_parts.append(
                f'<text x="28" y="{y + 13}" font-size="11" fill="#334155">{label}</text>'
            )
            if raw_v is not None:
                fv = float(raw_v)
                px_len = (abs(fv) / max_abs) * (bar_span * 0.88)
                bx = zero_x if fv >= 0 else zero_x - px_len
                svg_parts.append(
                    f'<rect x="{bx:.1f}" y="{y + 2}" width="{max(px_len, 2.0):.1f}" height="15" rx="3" fill="{color}"/>'
                )
                tx = bx + px_len + 6 if fv >= 0 else bx - 6
                anchor = "start" if fv >= 0 else "end"
                svg_parts.append(
                    f'<text x="{tx:.1f}" y="{y + 13}" text-anchor="{anchor}" font-size="11" font-weight="600" fill="#0f172a">{fv:+.2f} bps</text>'
                )
            else:
                svg_parts.append(
                    f'<text x="{zero_x + 6}" y="{y + 13}" font-size="11" fill="#94a3b8">N/A (Insufficient Data)</text>'
                )
            y += row_h
        y += 24

    svg_parts.append("</svg>")
    return "\n".join(svg_parts)


def write_html_dashboard(report: TCARunReport, output_path: Path) -> Path:
    """Export a completely offline, self-contained interactive HTML TCA dashboard."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    ccy = html.escape(report.reporting_currency)
    chart_svg = _svg_schedule_bar_chart(report)

    schedule_cards = []
    for b in report.aggregations.get("schedule", ()):
        schedule_cards.append(
            f"""
            <div class="card">
              <div class="card-title">{html.escape(b.bucket_value)}</div>
              <div class="metric">{_fmt_opt(b.weighted_total_is_bps)} <span>bps Total IS</span></div>
              <div class="sub">
                Delay: {_fmt_opt(b.weighted_delay_bps)} | Exec: {_fmt_opt(b.weighted_execution_bps)} |
                Fees: {_fmt_opt(b.weighted_fees_bps)} | Opp: {_fmt_opt(b.weighted_opportunity_bps)}
              </div>
              <div class="sub">
                Fill Rate: {_fmt_opt(b.avg_fill_rate_pct)}% | Notional: {ccy} {_fmt_money(b.total_benchmark_notional_reporting)} |
                Valid Orders: {b.valid_is_count}/{b.order_count}
              </div>
            </div>
            """
        )

    order_rows = []
    for p in report.parent_results:
        is_m = p.implementation_shortfall
        status_cls = f"status-{p.status.value.lower()}"
        order_rows.append(
            f"""
            <tr data-schedule="{html.escape(p.schedule_id)}" data-status="{html.escape(p.status.value)}">
              <td><code>{html.escape(p.parent_order_id)}</code></td>
              <td>{html.escape(p.schedule_id)}</td>
              <td>{html.escape(p.instrument)}</td>
              <td>{html.escape(p.side.value)}</td>
              <td>{html.escape(p.currency)}</td>
              <td>{html.escape(p.order_size_bucket.value)}</td>
              <td>{html.escape(p.benchmarks.market_regime.value)}</td>
              <td class="num">{_fmt_opt(p.fill_rate_pct)}%</td>
              <td class="num">{_fmt_opt(is_m.delay_cost_bps)}</td>
              <td class="num">{_fmt_opt(is_m.execution_cost_bps)}</td>
              <td class="num">{_fmt_opt(is_m.explicit_fees_bps)}</td>
              <td class="num">{_fmt_opt(is_m.opportunity_cost_bps)}</td>
              <td class="num"><strong>{_fmt_opt(is_m.total_is_bps)}</strong></td>
              <td class="num">{_fmt_opt(p.vwap_slippage_bps)}</td>
              <td><span class="badge {status_cls}">{html.escape(p.status.value)}</span></td>
            </tr>
            """
        )

    venue_rows = []
    for v in report.venue_attribution:
        venue_rows.append(
            f"""
            <tr>
              <td><strong>{html.escape(v.venue)}</strong></td>
              <td class="num">{v.fill_count}</td>
              <td class="num">{ccy} {_fmt_money(v.total_notional_reporting)}</td>
              <td class="num">{_fmt_opt(v.passive_share_pct)}%</td>
              <td class="num">{_fmt_opt(v.weighted_effective_half_spread_bps)}</td>
              <td class="num">{_fmt_opt(v.weighted_arrival_slippage_bps)}</td>
              <td class="num">{_fmt_opt(v.weighted_explicit_fee_bps)}</td>
              <td class="num">{_fmt_opt(v.weighted_markout_60s_bps)}</td>
              <td class="num">{_fmt_opt(v.weighted_markout_300s_bps)}</td>
            </tr>
            """
        )

    schedule_options = "".join(
        f'<option value="{html.escape(b.bucket_value)}">{html.escape(b.bucket_value)}</option>'
        for b in report.aggregations.get("schedule", ())
    )

    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<title>Institutional TCA Dashboard — {html.escape(report.run_id)}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; margin: 0; background: #f8fafc; color: #0f172a; }}
  header {{ background: #0f172a; color: #f8fafc; padding: 20px 32px; }}
  header h1 {{ margin: 0 0 6px 0; font-size: 20px; }}
  header .meta {{ font-size: 12px; color: #cbd5e1; }}
  main {{ max-width: 1280px; margin: 24px auto; padding: 0 24px 48px 24px; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 16px; margin-bottom: 24px; }}
  .card {{ background: #ffffff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 16px 20px; }}
  .card-title {{ font-size: 13px; font-weight: 700; color: #475569; text-transform: uppercase; letter-spacing: 0.04em; }}
  .metric {{ font-size: 28px; font-weight: 800; margin: 8px 0; color: #0f172a; }}
  .metric span {{ font-size: 13px; font-weight: 500; color: #64748b; }}
  .sub {{ font-size: 12px; color: #475569; margin-top: 4px; }}
  section {{ background: #ffffff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 18px 20px; margin-bottom: 24px; }}
  h2 {{ margin: 0 0 12px 0; font-size: 16px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 12px; }}
  th, td {{ padding: 8px 10px; border-bottom: 1px solid #e2e8f0; text-align: left; }}
  th {{ background: #f1f5f9; font-weight: 600; color: #334155; }}
  td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .badge {{ display: inline-block; padding: 2px 8px; border-radius: 12px; font-size: 11px; font-weight: 600; }}
  .status-valid {{ background: #dcfce7; color: #166534; }}
  .status-degraded {{ background: #fef9c3; color: #854d0e; }}
  .status-insufficient_data {{ background: #fee2e2; color: #991b1b; }}
  .status-quarantined {{ background: #fecaca; color: #7f1d1d; }}
  .controls {{ margin-bottom: 12px; display: flex; gap: 12px; align-items: center; font-size: 13px; }}
  select {{ padding: 5px 8px; border: 1px solid #cbd5e1; border-radius: 6px; }}
  .note {{ font-size: 12px; color: #475569; background: #f1f5f9; padding: 10px 14px; border-radius: 6px; }}
</style>
</head>
<body>
<header>
  <h1>Institutional Transaction Cost Analysis Platform</h1>
  <div class="meta">
    Run: <code>{html.escape(report.run_id)}</code> &middot;
    Correlation: <code>{html.escape(report.correlation_id)}</code> &middot;
    Config: <code>{html.escape(report.config_version)}</code> ({html.escape(report.config_fingerprint)}) &middot;
    Input Hash: <code>{html.escape(report.input_fingerprint)}</code> &middot;
    Reporting CCY: <strong>{ccy}</strong>
  </div>
</header>
<main>
  <div class="grid">
    {''.join(schedule_cards)}
  </div>
  <section>
    <h2>Cost Decomposition by Execution Schedule (bps)</h2>
    {chart_svg}
  </section>
  <section>
    <h2>Venue Execution Quality Attribution</h2>
    <table>
      <thead>
        <tr>
          <th>Venue</th><th class="num">Fills</th><th class="num">Notional ({ccy})</th>
          <th class="num">Passive %</th><th class="num">Eff Half-Spread (bps)</th>
          <th class="num">Arrival Slip (bps)</th><th class="num">Explicit Fee (bps)</th>
          <th class="num">Markout +60s</th><th class="num">Markout +300s</th>
        </tr>
      </thead>
      <tbody>{''.join(venue_rows)}</tbody>
    </table>
  </section>
  <section>
    <h2>Parent Order TCA Breakdown</h2>
    <div class="controls">
      <label>Schedule:
        <select id="schedFilter" onchange="filterRows()">
          <option value="ALL">All Schedules</option>
          {schedule_options}
        </select>
      </label>
      <label>Status:
        <select id="statusFilter" onchange="filterRows()">
          <option value="ALL">All Statuses</option>
          <option value="VALID">VALID</option>
          <option value="DEGRADED">DEGRADED</option>
          <option value="INSUFFICIENT_DATA">INSUFFICIENT_DATA</option>
          <option value="QUARANTINED">QUARANTINED</option>
        </select>
      </label>
    </div>
    <table id="ordersTable">
      <thead>
        <tr>
          <th>Order ID</th><th>Schedule</th><th>Instrument</th><th>Side</th><th>CCY</th>
          <th>Size Bucket</th><th>Regime</th><th class="num">Fill %</th>
          <th class="num">Delay</th><th class="num">Exec</th><th class="num">Fees</th>
          <th class="num">Opp</th><th class="num">Total IS</th><th class="num">VWAP Slip</th><th>Status</th>
        </tr>
      </thead>
      <tbody>{''.join(order_rows)}</tbody>
    </table>
  </section>
  <div class="note">
    <strong>Methodology &amp; Causal Caveats:</strong> Positive bps indicates cost; negative bps indicates savings.
    As-of quotes strictly disallow future lookahead. Observational schedule comparisons remain subject to adverse selection,
    alpha-decay endogeneity, and closing-price variance on unfilled shares.
  </div>
</main>
<script>
function filterRows() {{
  const sched = document.getElementById('schedFilter').value;
  const status = document.getElementById('statusFilter').value;
  document.querySelectorAll('#ordersTable tbody tr').forEach(tr => {{
    const okS = sched === 'ALL' || tr.dataset.schedule === sched;
    const okQ = status === 'ALL' || tr.dataset.status === status;
    tr.style.display = (okS && okQ) ? '' : 'none';
  }});
}}
</script>
</body>
</html>
"""
    output_path.write_text(page, encoding="utf-8")
    return output_path
