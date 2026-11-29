"""Rich ASCII terminal dashboard for UK gilt valuation, curve risk, and ±25bp scenarios."""

from __future__ import annotations

from typing import List, Optional, Sequence

from gilt_analytics.benchmarks.quantlib_crosscheck import BenchmarkComparison
from gilt_analytics.curve.yield_curve import GBPYieldCurve
from gilt_analytics.models import PortfolioRiskSummary, ScenarioOutcome


def _ascii_bar(value: float, max_abs: float, width: int = 24) -> str:
    if max_abs <= 1e-9:
        return " " * width
    ratio = min(1.0, abs(value) / max_abs)
    n_chars = int(round(ratio * (width // 2)))
    half = width // 2
    if value >= 0.0:
        return (" " * half) + "|" + ("#" * n_chars) + (" " * (half - n_chars))
    return (" " * (half - n_chars)) + ("#" * n_chars) + "|" + (" " * half)


def render_scenario_dashboard(
    summary: PortfolioRiskSummary,
    scenarios: Sequence[ScenarioOutcome],
    curve: GBPYieldCurve,
    bootstrapped_curve: Optional[GBPYieldCurve] = None,
    benchmarks: Optional[Sequence[BenchmarkComparison]] = None,
    correlation_id: Optional[str] = None,
) -> str:
    """Render a deterministic, terminal-friendly UK Gilt Scenario & Sensitivity Dashboard."""
    lines: List[str] = []
    sep = "=" * 96
    sub = "-" * 96

    lines.append(sep)
    lines.append("  UK GOVERNMENT BOND ANALYTICS ENGINE — PORTFOLIO & CURVE SCENARIO DASHBOARD (OFFLINE DEMO)")
    lines.append(sep)
    lines.append(
        f"  Portfolio: {summary.portfolio_id}  |  Trade Date: {summary.trade_date.isoformat()}  |  "
        f"Settlement (T+1 UK): {summary.settlement_date.isoformat()}"
    )
    lines.append(
        f"  Curve: {curve.curve_id} ({curve.interpolation})  |  Currency: {summary.currency}"
        + (f"  |  Correlation ID: {correlation_id}" if correlation_id else "")
    )
    if curve.provenance is not None:
        lines.append(
            f"  Data Provenance: {curve.provenance.dataset_id} (as_of={curve.provenance.as_of_utc}, "
            f"rev={curve.provenance.revision})"
        )
    lines.append(sep)
    lines.append("")

    # Section 1: Conventional Gilt Portfolio Valuation
    lines.append("1. CONVENTIONAL UK GILT VALUATION (ACT/ACT ICMA, SEMI-ANNUAL, T+1 LONDON)")
    lines.append(sub)
    header = (
        f"{'ISIN':<14} {'Gilt':<24} {'Nominal (£)':>12} {'Clean':>9} {'Accrued':>9} "
        f"{'Dirty':>9} {'YTM %':>7} {'ModDur':>7} {'Conv':>7} {'DV01 (£)':>10}"
    )
    lines.append(header)
    lines.append(sub)
    for pv in summary.positions:
        v = pv.valuation
        ex_tag = " [XD]" if v.is_ex_dividend else ""
        name = (v.short_name + ex_tag)[:24]
        lines.append(
            f"{v.isin:<14} {name:<24} {pv.position.nominal_gbp:>12,.0f} "
            f"{v.clean_price:>9.4f} {v.accrued_interest:>9.4f} {v.dirty_price:>9.4f} "
            f"{v.yield_to_maturity * 100:>7.3f} {v.modified_duration:>7.3f} "
            f"{v.convexity:>7.2f} {pv.dv01_gbp:>10,.2f}"
        )
    lines.append(sub)
    lines.append(
        f"{'PORTFOLIO':<14} {'Weighted / Total':<24} {summary.total_nominal_gbp:>12,.0f} "
        f"{'':>9} {'':>9} {'':>9} {summary.weighted_ytm * 100:>7.3f} "
        f"{summary.weighted_modified_duration:>7.3f} {summary.weighted_convexity:>7.2f} "
        f"{summary.total_dv01_gbp:>10,.2f}"
    )
    lines.append(
        f"  Market Value (GBP): Clean £{summary.total_clean_value_gbp:,.2f}  |  "
        f"Accrued £{summary.total_accrued_value_gbp:,.2f}  |  "
        f"Dirty £{summary.total_dirty_value_gbp:,.2f}"
    )
    lines.append(
        f"  Risk Controls: "
        + ("PASS (0 limit breaches)" if not summary.limit_breaches else "BREACH: " + "; ".join(summary.limit_breaches))
    )
    lines.append("")

    # Section 2: Key-Rate DV01 Ladder
    lines.append("2. KEY-RATE DV01 PROFILE (HO TENT WEIGHTS, GBP PER +1BP PILLAR SHIFT)")
    lines.append(sub)
    kr_items = list(summary.key_rate_dv01_gbp.items())
    max_kr = max((abs(float(v)) for _, v in kr_items), default=1.0)
    kr_sum = sum(float(v) for _, v in kr_items)
    for label, val in kr_items:
        bar = "#" * int(round(abs(float(val)) / max(max_kr, 1e-9) * 32))
        pct = (float(val) / kr_sum * 100.0) if kr_sum > 0 else 0.0
        lines.append(f"  Pillar {label:<5} : £{val:>9,.2f} ({pct:>5.1f}%)  |{bar}")
    lines.append(f"  Sum KRDV01   : £{kr_sum:>9,.2f}   (Yield DV01: £{summary.total_dv01_gbp:,.2f})")
    lines.append("")

    # Section 3: Curve Scenario P&L (highlighting ±25bp)
    lines.append("3. GBP CURVE SCENARIO STRESS P&L (FULL REVALUATION AT CONSTANT Z-SPREAD)")
    lines.append(sub)
    lines.append(
        f"{'Scenario':<20} {'Stressed Value (£)':>18} {'P&L (£)':>14} {'P&L %':>8} "
        f"{'Taylor (£)':>13} {'Resid (£)':>10}  {'Visual P&L'}"
    )
    lines.append(sub)
    max_pnl = max((abs(float(o.pnl_gbp)) for o in scenarios), default=1.0)
    for o in scenarios:
        bar = _ascii_bar(float(o.pnl_gbp), max_pnl, width=18)
        lines.append(
            f"{o.scenario_name:<20} {o.stressed_dirty_value_gbp:>18,.2f} "
            f"{o.pnl_gbp:>+14,.2f} {o.pnl_pct:>+7.2f}% "
            f"{o.taylor_approx_pnl_gbp:>+13,.2f} {o.unexplained_residual_gbp:>+10,.2f}  {bar}"
        )
    lines.append("")

    # Section 4: GBP Yield Curve Snapshot (BoE Series & Bootstrapped Comparison)
    lines.append("4. GBP NOMINAL ZERO CURVE SNAPSHOT (SEMI-ANNUAL ZERO %, DISCOUNT FACTORS & PAR YIELDS)")
    lines.append(sub)
    if bootstrapped_curve is not None:
        lines.append(
            f"{'Tenor':<8} {'BoE Zero %':>11} {'BoE DF':>11} {'BoE Par %':>11} "
            f"{'Boot Zero %':>12} {'Boot DF':>11} {'Diff (bp)':>10}"
        )
        lines.append(sub)
        for p in curve.pillars:
            t = p.maturity_years
            z_boe = curve.zero_rate(t)
            df_boe = curve.discount_factor(t)
            par_boe = curve.par_yield(t)
            z_boot = bootstrapped_curve.zero_rate(t)
            df_boot = bootstrapped_curve.discount_factor(t)
            diff_bp = (z_boot - z_boe) * 1e4
            lines.append(
                f"{p.tenor_label:<8} {z_boe * 100:>11.4f} {df_boe:>11.6f} {par_boe * 100:>11.4f} "
                f"{z_boot * 100:>12.4f} {df_boot:>11.6f} {diff_bp:>+10.2f}"
            )
    else:
        lines.append(f"{'Tenor':<8} {'Zero %':>11} {'DF':>11} {'Par Yield %':>12}")
        lines.append(sub)
        for p in curve.pillars:
            t = p.maturity_years
            lines.append(
                f"{p.tenor_label:<8} {curve.zero_rate(t) * 100:>11.4f} "
                f"{curve.discount_factor(t):>11.6f} {curve.par_yield(t) * 100:>12.4f}"
            )
    lines.append("")

    # Section 5: Benchmark Cross-Check
    if benchmarks:
        lines.append("5. QUANTLIB / INDEPENDENT REFERENCE BENCHMARK VERIFICATION")
        lines.append(sub)
        lines.append(
            f"{'Case ID':<26} {'Source':<18} {'|dClean|':>11} {'|dAccr|':>11} {'|dModDur|':>11} {'Status':>8}"
        )
        lines.append(sub)
        for b in benchmarks:
            status = "PASS" if b.passed else "FAIL"
            lines.append(
                f"{b.case_id:<26} {b.source:<18} {b.clean_price_diff:>11.2e} "
                f"{b.accrued_diff:>11.2e} {b.mod_duration_diff:>11.2e} {status:>8}"
            )
        lines.append("")

    lines.append(sep)
    lines.append("  NOTE: Offline synthetic fixtures only. Index-linked gilts (RPI linkers) are explicitly")
    lines.append("  excluded and rejected by domain controls. See docs/assumptions.md for methodology.")
    lines.append(sep)
    return "\n".join(lines)
