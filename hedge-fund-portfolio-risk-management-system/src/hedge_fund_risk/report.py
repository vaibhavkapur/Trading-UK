"""Daily risk report serialization, Markdown rendering, and terminal summaries."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List

from .models import DailyRiskReport, LimitSeverity, ReportStatus, serialize_value


def _fmt_gbp(val: Any) -> str:
    num = float(val)
    sign = "-" if num < 0 else ""
    return f"{sign}£{abs(num):,.2f}"


def _fmt_pct(val: float) -> str:
    return f"{val * 100.0:.2f}%"


def report_to_dict(report: DailyRiskReport) -> Dict[str, Any]:
    return serialize_value(report)


def report_to_json(report: DailyRiskReport) -> str:
    return json.dumps(report_to_dict(report), indent=2) + "\n"


def render_markdown_report(report: DailyRiskReport) -> str:
    """Render an institutional daily portfolio risk report in Markdown."""
    lines: List[str] = []
    lines.append(f"# Daily Portfolio Risk Report — {report.fund_name}")
    lines.append("")
    lines.append(f"- **Status:** `{report.status.value}` — {report.status_reason}")
    lines.append(f"- **As-Of Date / Timestamp:** `{report.as_of_date}` (`{report.as_of_timestamp}`, TZ: `{report.valuation_timezone}`)")
    lines.append(f"- **Base Currency:** `{report.base_currency}`")
    lines.append(f"- **Correlation ID:** `{report.correlation_id}`")
    lines.append(f"- **Config Version / Hash:** `{report.config_version}` / `{report.config_hash}`")
    lines.append(f"- **Generated At (UTC):** `{report.generated_at}`")
    lines.append("")

    # Input hashes
    if report.input_hashes:
        lines.append("## 1. Input Provenance & Data Quality")
        lines.append("")
        lines.append("| Input Artifact | SHA-256 Prefix |")
        lines.append("|---|---|")
        for key, digest in sorted(report.input_hashes.items()):
            lines.append(f"| `{key}` | `{digest}` |")
        lines.append("")

    if report.snapshot.data_issues:
        lines.append("### Data Quality Issues")
        lines.append("")
        lines.append("| Severity | Code | Subject | Message |")
        lines.append("|---|---|---|---|")
        for issue in report.snapshot.data_issues:
            lines.append(
                f"| `{issue.severity.value}` | `{issue.code}` | `{issue.subject}` | {issue.message} |"
            )
        lines.append("")
    else:
        lines.append("All position prices and FX quotes passed completeness and staleness checks.")
        lines.append("")

    if report.status == ReportStatus.BLOCKED or report.exposure is None:
        lines.append("## Report Blocked")
        lines.append("")
        lines.append(
            "Risk analytics were halted due to blocking valuation data errors. Remediate missing "
            "prices/FX rates and re-run with a fresh correlation ID."
        )
        lines.append("")
        return "\n".join(lines)

    exp = report.exposure
    lines.append("## 2. GBP Valuation & Exposure Reconciliation")
    lines.append("")
    lines.append("| Metric | GBP Value | % of NAV |")
    lines.append("|---|---:|---:|")
    lines.append(f"| **Total GBP NAV** | **{_fmt_gbp(exp.nav_gbp)}** | **100.00%** |")
    lines.append(f"| Total Cash (GBP equiv.) | {_fmt_gbp(exp.total_cash_gbp)} | {_fmt_pct(float(exp.total_cash_gbp) / float(exp.nav_gbp))} |")
    lines.append(f"| Total Positions MV | {_fmt_gbp(exp.total_positions_mv_gbp)} | {_fmt_pct(float(exp.total_positions_mv_gbp) / float(exp.nav_gbp))} |")
    lines.append(f"| Long Exposure | {_fmt_gbp(exp.long_exposure_gbp)} | {_fmt_pct(float(exp.long_exposure_gbp) / float(exp.nav_gbp))} |")
    lines.append(f"| Short Exposure | {_fmt_gbp(exp.short_exposure_gbp)} | {_fmt_pct(float(exp.short_exposure_gbp) / float(exp.nav_gbp))} |")
    lines.append(f"| Gross Exposure (Leverage) | {_fmt_gbp(exp.gross_exposure_gbp)} | {exp.gross_leverage:.2f}x |")
    lines.append(f"| Net Exposure | {_fmt_gbp(exp.net_exposure_gbp)} | {_fmt_pct(exp.net_leverage)} |")
    lines.append(f"| Delta-Adjusted Net Exposure | {_fmt_gbp(exp.delta_adjusted_net_gbp)} | {_fmt_pct(float(exp.delta_adjusted_net_gbp) / float(exp.nav_gbp))} |")
    lines.append(f"| Non-GBP Net Currency Exposure | {_fmt_gbp(exp.non_gbp_net_exposure_gbp)} | {_fmt_pct(exp.abs_non_gbp_net_pct_nav)} |")
    lines.append(f"| Concentration HHI (Gross) | {exp.hhi_gross:.4f} | Top-5 Gross: {_fmt_pct(exp.top_5_gross_pct)} |")
    lines.append("")

    lines.append("### Exposure by Asset Class")
    lines.append("")
    lines.append("| Asset Class | Long (GBP) | Short (GBP) | Gross (GBP) | Net (GBP) | Net % NAV |")
    lines.append("|---|---:|---:|---:|---:|---:|")
    for g in exp.by_asset_class:
        lines.append(
            f"| `{g.group}` | {_fmt_gbp(g.long_gbp)} | {_fmt_gbp(g.short_gbp)} | "
            f"{_fmt_gbp(g.gross_gbp)} | {_fmt_gbp(g.net_gbp)} | {_fmt_pct(g.net_pct_nav)} |"
        )
    lines.append("")

    lines.append("### Exposure by Currency (Positions + Cash)")
    lines.append("")
    lines.append("| Currency | Long (GBP) | Short (GBP) | Gross (GBP) | Net (GBP) | Net % NAV |")
    lines.append("|---|---:|---:|---:|---:|---:|")
    for g in exp.by_currency:
        lines.append(
            f"| `{g.group}` | {_fmt_gbp(g.long_gbp)} | {_fmt_gbp(g.short_gbp)} | "
            f"{_fmt_gbp(g.gross_gbp)} | {_fmt_gbp(g.net_gbp)} | {_fmt_pct(g.net_pct_nav)} |"
        )
    lines.append("")

    lines.append("### Factor Sensitivities & Rate DV01")
    lines.append("")
    lines.append("| Factor / Rate Bucket | Sensitivity (GBP) | Definition |")
    lines.append("|---|---:|---|")
    for fname, val in exp.factor_exposures_gbp.items():
        lines.append(f"| `{fname}` | {_fmt_gbp(val)} | Beta-weighted GBP exposure |")
    for rname, val in exp.dv01_gbp.items():
        lines.append(f"| `{rname}` | {_fmt_gbp(val)} | GBP P&L per +1bp yield move (DV01) |")
    lines.append("")

    if report.var_es is not None:
        v = report.var_es
        lines.append("## 3. Value at Risk (VaR) & Expected Shortfall (ES)")
        lines.append("")
        lines.append(
            f"- **Portfolio Daily Volatility:** `{_fmt_pct(v.portfolio_daily_vol)}` "
            f"(Annualised: `{_fmt_pct(v.portfolio_annual_vol)}`)"
        )
        lines.append(
            f"- **Loss Sign Convention:** `{v.assumption_metadata.get('loss_sign_convention')}`"
        )
        lines.append("")
        lines.append("| Method | Horizon | Confidence | VaR (GBP) | VaR (% NAV) | ES (GBP) | ES (% NAV) | Sample Days |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
        for m in v.metrics:
            lines.append(
                f"| `{m.method}` | {m.horizon_days}d | {m.confidence_level * 100:.0f}% | "
                f"{_fmt_gbp(m.var_gbp)} | {_fmt_pct(m.var_pct_nav)} | "
                f"{_fmt_gbp(m.es_gbp)} | {_fmt_pct(m.es_pct_nav)} | {m.sample_size} |"
            )
        lines.append("")

        if v.nonlinear_warnings:
            lines.append("### Nonlinear Position Limitations")
            lines.append("")
            for warn in v.nonlinear_warnings:
                lines.append(f"- **Warning:** {warn}")
            lines.append("")

    if report.stress_results:
        lines.append("## 4. Stress Scenarios (Equity, GBP & Rate Shocks)")
        lines.append("")
        lines.append("| Scenario | Category | Market P&L (GBP) | Stressed Liq. Cost | Total Stressed P&L | % NAV | Worst Contributor |")
        lines.append("|---|---|---:|---:|---:|---:|---|")
        for sr in report.stress_results:
            worst = f"`{sr.top_losers[0][0]}` ({_fmt_gbp(sr.top_losers[0][1])})" if sr.top_losers else "N/A"
            lines.append(
                f"| {sr.name} | `{sr.category}` | {_fmt_gbp(sr.pnl_gbp)} | "
                f"{_fmt_gbp(-sr.liquidity_cost_gbp)} | {_fmt_gbp(sr.total_stressed_pnl_gbp)} | "
                f"{_fmt_pct(sr.total_stressed_pnl_pct_nav)} | {worst} |"
            )
        lines.append("")

    if report.liquidity is not None:
        liq = report.liquidity
        lines.append("## 5. Liquidity Profile")
        lines.append("")
        lines.append(
            f"- **Gross-Weighted Avg Days-to-Liquidate (DTL):** `{liq.weighted_avg_dtl:.2f}d` "
            f"| **Max DTL:** `{liq.max_dtl:.2f}d` "
            f"| **>5d Illiquid (% Gross):** `{_fmt_pct(liq.illiquid_over_5d_pct_gross)}` "
            f"| **Normal Exit Cost Proxy:** `{_fmt_gbp(liq.total_normal_liquidation_cost_gbp)}`"
        )
        lines.append("")

    if report.backtest is not None:
        bt = report.backtest
        lines.append("## 6. VaR Exception Backtesting")
        lines.append("")
        lines.append(
            f"- **Confidence:** `{bt.confidence_level * 100:.0f}%` | **Rolling Window:** `{bt.rolling_window_days}d` "
            f"| **Tested Days:** `{bt.observations_tested}` | **Exceptions:** `{bt.exception_count}` "
            f"(Expected: `{bt.expected_exceptions:.2f}`)"
        )
        lines.append(
            f"- **Kupiec POF LR:** `{bt.kupiec_lr_stat:.4f}` (p-value `{bt.kupiec_p_value:.4f}`, "
            f"rejected=`{bt.kupiec_rejected}`) | **Basel Zone:** `{bt.basel_zone}` "
            f"| **Max Consecutive Exceptions:** `{bt.consecutive_exceptions_max}`"
        )
        lines.append("")

    if report.limit_evaluations:
        lines.append("## 7. Risk Limits & Breach Escalation")
        lines.append("")
        lines.append("| Limit ID | Name | Observed | Soft | Hard | Util. | Status | Owner |")
        lines.append("|---|---|---:|---:|---:|---:|---|---|")
        for ev in report.limit_evaluations:
            obs_str = f"{ev.observed_value:.2f}x" if ev.unit == "x_nav" else _fmt_pct(ev.observed_value)
            soft_str = f"{ev.soft_threshold:.2f}x" if ev.unit == "x_nav" else _fmt_pct(ev.soft_threshold)
            hard_str = f"{ev.hard_threshold:.2f}x" if ev.unit == "x_nav" else _fmt_pct(ev.hard_threshold)
            lines.append(
                f"| `{ev.limit_id}` | {ev.name} | {obs_str} | {soft_str} | {hard_str} | "
                f"{ev.utilization_pct:.1f}% | `{ev.severity.value}` | {ev.escalation_owner} |"
            )
        lines.append("")

    if report.breaches:
        lines.append("### Active Escalations (Requires Separate Acknowledgement)")
        lines.append("")
        for br in report.breaches:
            ack_str = (
                f"ACKNOWLEDGED by {br.acknowledgement.acknowledged_by} at {br.acknowledgement.acknowledged_at}"
                if br.acknowledgement
                else f"OPEN (SLA: {br.sla_minutes}m -> {br.escalation_owner})"
            )
            lines.append(
                f"- `{br.breach_id}` [{br.severity.value}] `{br.limit_name}`: observed `{br.observed_value:.4f}` "
                f"vs threshold `{br.threshold:.4f}` — **{ack_str}**"
            )
        lines.append("")

    lines.append("## 8. Reconciliation, Methodology & Uncertainty Disclosures")
    lines.append("")
    lines.append("### Reconciliation Checks")
    lines.append("")
    for k, v_chk in report.reconciliation_checks.items():
        lines.append(f"- `{k}`: `{v_chk}`")
    lines.append("")

    lines.append("### Methodology Notes")
    lines.append("")
    for note in report.methodology_notes:
        lines.append(f"- {note}")
    lines.append("")

    lines.append("### Model Uncertainty & Limitations")
    lines.append("")
    for disc in report.uncertainty_disclosures:
        lines.append(f"- {disc}")
    lines.append("")

    return "\n".join(lines)


def render_terminal_summary(report: DailyRiskReport) -> str:
    """Concise terminal-friendly summary table."""
    out: List[str] = []
    bar = "=" * 78
    out.append(bar)
    out.append(f"DAILY RISK REPORT | {report.fund_name} | As-Of {report.as_of_date}")
    out.append(f"Status: {report.status.value} | Correlation ID: {report.correlation_id} | Config: {report.config_version} ({report.config_hash})")
    out.append(bar)

    if report.status == ReportStatus.BLOCKED or report.exposure is None:
        out.append(f"BLOCKED REASON: {report.status_reason}")
        for issue in report.snapshot.data_issues:
            out.append(f"  [{issue.severity.value}] {issue.code} ({issue.subject}): {issue.message}")
        out.append(bar)
        return "\n".join(out)

    exp = report.exposure
    out.append(
        f"NAV: {_fmt_gbp(exp.nav_gbp)} | Cash: {_fmt_gbp(exp.total_cash_gbp)} | "
        f"Gross: {_fmt_gbp(exp.gross_exposure_gbp)} ({exp.gross_leverage:.2f}x) | "
        f"Net: {_fmt_gbp(exp.net_exposure_gbp)} ({_fmt_pct(exp.net_leverage)})"
    )
    out.append(
        f"Non-GBP Net FX: {_fmt_gbp(exp.non_gbp_net_exposure_gbp)} ({_fmt_pct(exp.abs_non_gbp_net_pct_nav)}) | "
        f"Max Single Equity: {_fmt_pct(exp.max_single_name_equity_pct_nav)} | "
        f"Recon NAV Diff: {_fmt_gbp(exp.reconciliation_nav_diff_gbp)}"
    )

    if report.var_es is not None:
        out.append("-" * 78)
        out.append("VaR / Expected Shortfall (1-Day, positive = loss):")
        for m in report.var_es.metrics:
            out.append(
                f"  {m.method:18s} {m.confidence_level*100:2.0f}% -> "
                f"VaR: {_fmt_gbp(m.var_gbp):>14s} ({_fmt_pct(m.var_pct_nav):>6s}) | "
                f"ES: {_fmt_gbp(m.es_gbp):>14s} ({_fmt_pct(m.es_pct_nav):>6s})"
            )

    if report.stress_results:
        out.append("-" * 78)
        out.append("Stress Scenarios (Market P&L + Stressed Liquidity Cost):")
        for sr in report.stress_results:
            out.append(
                f"  {sr.scenario_id:28s} -> Stressed P&L: {_fmt_gbp(sr.total_stressed_pnl_gbp):>14s} "
                f"({_fmt_pct(sr.total_stressed_pnl_pct_nav):>7s} NAV)"
            )

    if report.backtest is not None:
        bt = report.backtest
        out.append("-" * 78)
        out.append(
            f"Backtest ({bt.confidence_level*100:.0f}%, {bt.observations_tested}d): "
            f"Exceptions={bt.exception_count} (exp {bt.expected_exceptions:.2f}) | "
            f"Kupiec p={bt.kupiec_p_value:.4f} | Basel Zone={bt.basel_zone}"
        )

    if report.limit_evaluations:
        out.append("-" * 78)
        out.append("Risk Limits:")
        for ev in report.limit_evaluations:
            tag = ev.severity.value
            obs_str = f"{ev.observed_value:.2f}x" if ev.unit == "x_nav" else _fmt_pct(ev.observed_value)
            hard_str = f"{ev.hard_threshold:.2f}x" if ev.unit == "x_nav" else _fmt_pct(ev.hard_threshold)
            out.append(
                f"  [{tag:7s}] {ev.limit_id:20s} {obs_str:>8s} / hard {hard_str:>7s} "
                f"({ev.utilization_pct:5.1f}%) -> {ev.escalation_owner}"
            )

    if report.breaches:
        out.append("-" * 78)
        out.append(f"Breach/Warning Escalations ({len(report.breaches)}):")
        for br in report.breaches:
            out.append(f"  {br.breach_id} [{br.severity.value}] status={br.status.value} owner={br.escalation_owner}")

    out.append(bar)
    return "\n".join(out)


def write_report_bundle(report: DailyRiskReport, output_dir: Path, prefix: str = "daily_risk_report") -> Dict[str, Path]:
    """Write JSON and Markdown artifacts for a daily risk report."""
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / f"{prefix}.json"
    md_path = output_dir / f"{prefix}.md"
    json_path.write_text(report_to_json(report), encoding="utf-8")
    md_path.write_text(render_markdown_report(report), encoding="utf-8")
    return {"json": json_path, "markdown": md_path}
