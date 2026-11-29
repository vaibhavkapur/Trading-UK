"""Human-readable terminal and structured JSON/Markdown reporting."""

from __future__ import annotations

import json
from typing import Any, Dict, List

from .analytics import MetalRiskProfile, StressScenarioResult
from .engine import AlertRecord, OrderExecutionReport
from .ledger import LedgerSummary
from .types import format_utc_timestamp


def summary_to_dict(summary: LedgerSummary) -> Dict[str, Any]:
    return {
        "initial_cash_usd": str(summary.initial_cash_usd),
        "cash_balance_usd": str(summary.cash_balance_usd),
        "realized_pnl_usd": str(summary.realized_pnl_usd),
        "unrealized_pnl_usd": str(summary.unrealized_pnl_usd),
        "cumulative_carry_usd": str(summary.cumulative_carry_usd),
        "net_equity_usd": str(summary.net_equity_usd),
        "initial_margin_usd": str(summary.initial_margin_usd),
        "margin_utilization_ratio": str(summary.margin_utilization_ratio),
        "reconciliation_diff_usd": str(summary.reconciliation_diff_usd),
        "reconciled": summary.reconciled,
        "open_maturities": summary.open_maturities,
    }


def render_terminal_report(
    run_id: str,
    config_version: str,
    valuation_date: str,
    storage_backend: str,
    summary: LedgerSummary,
    reports: List[OrderExecutionReport],
    alerts: List[AlertRecord],
    risk_profiles: List[MetalRiskProfile],
    stress_results: List[StressScenarioResult],
) -> str:
    lines: List[str] = []
    lines.append("=" * 82)
    lines.append("LONDON METALS TRADING SIMULATOR (SYNTHETIC LME-INSPIRED OFFLINE DEMO)")
    lines.append("Disclaimer: Simplified synthetic model. NOT exchange-certified / NOT live trading.")
    lines.append("=" * 82)
    lines.append(
        f"Run ID: {run_id} | Config: v{config_version} | Valuation Date: {valuation_date} | Store: {storage_backend}"
    )
    lines.append("")

    lines.append("--- ORDER EXECUTION LOG ---")
    lines.append(
        f"{'Order ID':<10} {'Client ID':<22} {'Kind':<8} {'Sym':<7} {'Status':<20} {'Filled':<10} {'Note'}"
    )
    for rep in reports:
        filled_str = (
            f"{rep.filled_lots_primary}/{rep.requested_lots}"
            if rep.kind == "OUTRIGHT"
            else f"N:{rep.filled_lots_primary} F:{rep.filled_lots_secondary}/{rep.requested_lots}"
        )
        lines.append(
            f"{rep.order_id:<10} {rep.client_order_id:<22} {rep.kind:<8} {rep.symbol:<7} "
            f"{rep.status.value:<20} {filled_str:<10} {rep.reason}"
        )

    lines.append("")
    lines.append("--- ALERTS & CONTROLS ---")
    if not alerts:
        lines.append("  (none)")
    else:
        for alt in alerts:
            lines.append(
                f"  [{alt.severity.value}] {alt.alert_id} ({alt.code}) "
                f"corr={alt.correlation_id} @ {format_utc_timestamp(alt.timestamp_utc)}: {alt.message}"
            )

    lines.append("")
    lines.append("--- MATURITY & CURVE RISK EXPOSURE ---")
    for prof in risk_profiles:
        lines.append(
            f"  {prof.symbol}: net={prof.net_lots:+d} lots ({prof.net_tonnes:+.0f}t), "
            f"gross={prof.gross_lots} lots ({prof.gross_tonnes:.0f}t), "
            f"matched_spread={prof.matched_spread_lots} lots, outright_residual={prof.outright_residual_lots} lots, "
            f"Cash->3M spread={prof.cash_to_3m_spread:+.2f} USD/t, "
            f"parallel_delta={prof.parallel_delta_per_1usd:+.2f} USD/($1/t)"
        )
        for b in prof.buckets:
            lines.append(
                f"    Prompt {b.prompt_date.isoformat()} (Cash+{b.days_from_cash:>3d}d): "
                f"{b.net_lots:+4d} lots ({b.net_tonnes:+6.0f}t) | "
                f"avg={b.avg_entry_price:>8.2f} | mark={b.mark_price:>8.2f} | "
                f"uPnL={b.unrealized_pnl_usd:+10.2f} USD"
            )

    lines.append("")
    lines.append("--- LEDGER & RECONCILIATION SUMMARY ---")
    lines.append(
        f"  Initial Cash: ${summary.initial_cash_usd:,.2f} | Cash Balance: ${summary.cash_balance_usd:,.2f} | "
        f"Net Equity: ${summary.net_equity_usd:,.2f}"
    )
    lines.append(
        f"  Realized PnL: ${summary.realized_pnl_usd:+,.2f} | Unrealized PnL: ${summary.unrealized_pnl_usd:+,.2f} | "
        f"Carry Accrual: ${summary.cumulative_carry_usd:+,.2f}"
    )
    lines.append(
        f"  Initial Margin: ${summary.initial_margin_usd:,.2f} | Utilization: {summary.margin_utilization_ratio:.2%} | "
        f"Reconciled: {summary.reconciled} (diff=${summary.reconciliation_diff_usd:.2f})"
    )

    if stress_results:
        lines.append("")
        lines.append("--- SCENARIO ANALYSIS (CONTANGO / BACKWARDATION / MARGIN SHOCK) ---")
        lines.append(
            f"{'Scenario':<24} {'Regime':<14} {'CU Cash':>9} {'CU 3M':>9} {'3M-Cash':>9} "
            f"{'dPnL (USD)':>12} {'Carry (USD)':>12} {'IM (USD)':>12} {'Util':>7} {'Breach'}"
        )
        for sc in stress_results:
            lines.append(
                f"{sc.scenario_name:<24} {sc.regime:<14} {sc.cu_cash_price:>9.2f} {sc.cu_3m_price:>9.2f} "
                f"{sc.cu_cash_to_3m_spread:>+9.2f} {sc.pnl_change_vs_base_usd:>+12.2f} "
                f"{sc.horizon_carry_usd:>+12.2f} {sc.stressed_initial_margin_usd:>12.2f} "
                f"{sc.margin_utilization_ratio:>7.2%} {'YES' if sc.margin_breach else 'no'}"
            )
    lines.append("=" * 82)
    return "\n".join(lines)


def build_json_report(
    run_id: str,
    config_version: str,
    valuation_date: str,
    storage_backend: str,
    summary: LedgerSummary,
    reports: List[OrderExecutionReport],
    alerts: List[AlertRecord],
    risk_profiles: List[MetalRiskProfile],
    stress_results: List[StressScenarioResult],
) -> str:
    payload = {
        "run_id": run_id,
        "config_version": config_version,
        "valuation_date": valuation_date,
        "storage_backend": storage_backend,
        "disclaimer": "Synthetic LME-inspired offline simulation. Not exchange-certified; illustrative only.",
        "ledger_summary": summary_to_dict(summary),
        "orders": [
            {
                "order_id": r.order_id,
                "client_order_id": r.client_order_id,
                "correlation_id": r.correlation_id,
                "timestamp_utc": format_utc_timestamp(r.timestamp_utc),
                "kind": r.kind,
                "symbol": r.symbol,
                "status": r.status.value,
                "requested_lots": r.requested_lots,
                "filled_lots_primary": r.filled_lots_primary,
                "filled_lots_secondary": r.filled_lots_secondary,
                "reason": r.reason,
            }
            for r in reports
        ],
        "alerts": [
            {
                "alert_id": a.alert_id,
                "timestamp_utc": format_utc_timestamp(a.timestamp_utc),
                "correlation_id": a.correlation_id,
                "severity": a.severity.value,
                "code": a.code,
                "message": a.message,
                "details": a.details,
            }
            for a in alerts
        ],
        "curve_risk": [
            {
                "symbol": p.symbol,
                "net_lots": p.net_lots,
                "net_tonnes": str(p.net_tonnes),
                "gross_lots": p.gross_lots,
                "gross_tonnes": str(p.gross_tonnes),
                "matched_spread_lots": p.matched_spread_lots,
                "outright_residual_lots": p.outright_residual_lots,
                "cash_to_3m_spread": str(p.cash_to_3m_spread),
                "parallel_delta_per_1usd": str(p.parallel_delta_per_1usd),
                "buckets": [
                    {
                        "prompt_date": b.prompt_date.isoformat(),
                        "days_from_cash": b.days_from_cash,
                        "net_lots": b.net_lots,
                        "net_tonnes": str(b.net_tonnes),
                        "avg_entry_price": str(b.avg_entry_price),
                        "mark_price": str(b.mark_price),
                        "unrealized_pnl_usd": str(b.unrealized_pnl_usd),
                    }
                    for b in p.buckets
                ],
            }
            for p in risk_profiles
        ],
        "stress_scenarios": [
            {
                "scenario_name": s.scenario_name,
                "regime": s.regime,
                "cu_cash_price": str(s.cu_cash_price),
                "cu_3m_price": str(s.cu_3m_price),
                "cu_cash_to_3m_spread": str(s.cu_cash_to_3m_spread),
                "unrealized_pnl_usd": str(s.unrealized_pnl_usd),
                "pnl_change_vs_base_usd": str(s.pnl_change_vs_base_usd),
                "horizon_carry_usd": str(s.horizon_carry_usd),
                "stressed_equity_usd": str(s.stressed_equity_usd),
                "stressed_initial_margin_usd": str(s.stressed_initial_margin_usd),
                "margin_utilization_ratio": str(s.margin_utilization_ratio),
                "margin_breach": s.margin_breach,
            }
            for s in stress_results
        ],
    }
    return json.dumps(payload, indent=2)
