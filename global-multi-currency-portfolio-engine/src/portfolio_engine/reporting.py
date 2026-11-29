"""Audit exports (JSONL, JSON, CSV) and self-contained HTML portfolio dashboard."""

from __future__ import annotations

import csv
import html
import json
from pathlib import Path
from typing import Any, Dict, Sequence

from portfolio_engine.engine import AttributionReport, NavSnapshot, PortfolioEngine
from portfolio_engine.money import format_utc
from portfolio_engine.reconciliation import DailyReconciliationReport


def export_audit_bundle(
    output_dir: Path,
    engine: PortfolioEngine,
    snapshots: Sequence[NavSnapshot],
    daily_attributions: Sequence[AttributionReport],
    cumulative_attribution: AttributionReport,
    reconciliation: DailyReconciliationReport,
    extra_metadata: Dict[str, Any] = None,
) -> Dict[str, Path]:
    """Export audit records, trial balance, postings, positions, reports, and HTML dashboard."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    files: Dict[str, Path] = {}

    latest_snap = snapshots[-1]

    # 1. Audit trail JSONL
    audit_path = out / "audit_records.jsonl"
    with audit_path.open("w", encoding="utf-8") as fh:
        for rec in engine.audit_records:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")
    files["audit_records"] = audit_path

    # 2. Daily NAV snapshots JSON
    snaps_path = out / "nav_snapshots.json"
    with snaps_path.open("w", encoding="utf-8") as fh:
        json.dump(
            {
                "config": engine.config.to_dict(),
                "metadata": extra_metadata or {},
                "snapshots": [s.to_dict() for s in snapshots],
            },
            fh,
            indent=2,
            sort_keys=True,
        )
    files["nav_snapshots"] = snaps_path

    # 3. P&L Attribution report JSON
    attr_path = out / "attribution_report.json"
    with attr_path.open("w", encoding="utf-8") as fh:
        json.dump(
            {
                "cumulative": cumulative_attribution.to_dict(),
                "daily": [a.to_dict() for a in daily_attributions],
            },
            fh,
            indent=2,
            sort_keys=True,
        )
    files["attribution_report"] = attr_path

    # 4. Daily Reconciliation report JSON
    recon_path = out / "reconciliation_report.json"
    with recon_path.open("w", encoding="utf-8") as fh:
        json.dump(reconciliation.to_dict(), fh, indent=2, sort_keys=True)
    files["reconciliation_report"] = recon_path

    # 5. Trial Balance CSV as of latest snapshot
    tb_path = out / "trial_balance.csv"
    proj_ledger, _, _ = engine.project_as_of(latest_snap.as_of)
    with tb_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["account", "currency", "total_debits", "total_credits", "normal_balance"])
        for line in proj_ledger.trial_balance(latest_snap.as_of):
            writer.writerow([
                line.account,
                line.currency,
                str(line.total_debits),
                str(line.total_credits),
                str(line.normal_balance),
            ])
    files["trial_balance"] = tb_path

    # 6. Positions CSV as of latest snapshot
    pos_path = out / "positions.csv"
    with pos_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow([
            "instrument_id",
            "currency",
            "quantity",
            "average_unit_cost",
            "cost_basis_local",
            "market_price",
            "market_value_local",
            "unrealised_pnl_local",
            "fx_rate_to_base",
            "market_value_base",
            "open_lot_count",
        ])
        for p in latest_snap.positions:
            writer.writerow([
                p.instrument_id,
                p.currency,
                str(p.quantity),
                str(p.average_unit_cost),
                str(p.cost_basis_local),
                str(p.market_price),
                str(p.market_value_local),
                str(p.unrealised_pnl_local),
                str(p.fx_rate_to_base),
                str(p.market_value_base),
                p.open_lot_count,
            ])
    files["positions"] = pos_path

    # 7. Ledger Postings CSV
    postings_path = out / "ledger_postings.csv"
    with postings_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow([
            "entry_id",
            "event_id",
            "correlation_id",
            "timestamp_utc",
            "is_settlement_entry",
            "account",
            "currency",
            "debit",
            "credit",
            "memo",
        ])
        for entry in engine.ledger.entries_as_of(None):
            for p in entry.postings:
                writer.writerow([
                    entry.entry_id,
                    entry.event_id,
                    entry.correlation_id,
                    format_utc(entry.timestamp),
                    str(entry.is_settlement_entry).lower(),
                    p.account,
                    p.currency,
                    str(p.debit),
                    str(p.credit),
                    p.memo,
                ])
    files["ledger_postings"] = postings_path

    # 8. Self-contained HTML Dashboard
    dash_path = out / "dashboard.html"
    dash_html = render_dashboard_html(
        snapshots=snapshots,
        daily_attributions=daily_attributions,
        cumulative_attribution=cumulative_attribution,
        reconciliation=reconciliation,
    )
    dash_path.write_text(dash_html, encoding="utf-8")
    files["dashboard"] = dash_path

    return files


def render_dashboard_html(
    snapshots: Sequence[NavSnapshot],
    daily_attributions: Sequence[AttributionReport],
    cumulative_attribution: AttributionReport,
    reconciliation: DailyReconciliationReport,
) -> str:
    """Generate a clean, offline, zero-JS-CDN HTML dashboard for portfolio inspection."""
    latest = snapshots[-1]
    base = html.escape(latest.base_currency)
    status_badge = (
        '<span class="badge pass">RECONCILED</span>'
        if reconciliation.passed
        else '<span class="badge fail">BREAK DETECTED</span>'
    )

    nav_rows = "\n".join(
        f"<tr><td>{html.escape(format_utc(s.as_of)[:10])}</td>"
        f"<td class='num'>{s.total_cash_base:,.2f}</td>"
        f"<td class='num'>{s.total_positions_base:,.2f}</td>"
        f"<td class='num'><strong>{s.nav_base:,.2f}</strong></td>"
        f"<td><code>{html.escape(s.state_digest[:14])}...</code></td></tr>"
        for s in snapshots
    )

    ccy_rows = "\n".join(
        f"<tr><td><strong>{html.escape(c.currency)}</strong></td>"
        f"<td class='num'>{c.settled_cash_local:,.2f}</td>"
        f"<td class='num'>{c.pending_settlement_local:,.2f}</td>"
        f"<td class='num'>{c.positions_market_value_local:,.2f}</td>"
        f"<td class='num'>{c.fx_rate_to_base:.6f}</td>"
        f"<td class='num'><strong>{c.net_assets_base:,.2f}</strong></td></tr>"
        for c in latest.currencies.values()
    )

    pos_rows = "\n".join(
        f"<tr><td><strong>{html.escape(p.instrument_id)}</strong></td>"
        f"<td>{html.escape(p.currency)}</td>"
        f"<td class='num'>{p.quantity}</td>"
        f"<td class='num'>{p.average_unit_cost:.4f}</td>"
        f"<td class='num'>{p.market_price:.2f}</td>"
        f"<td class='num'>{p.market_value_local:,.2f}</td>"
        f"<td class='num'>{p.unrealised_pnl_local:+,.2f}</td>"
        f"<td class='num'><strong>{p.market_value_base:,.2f}</strong></td></tr>"
        for p in latest.positions
    )

    recon_rows = "\n".join(
        f"<tr><td><code>{html.escape(c.check_name)}</code></td>"
        f"<td><span class='badge {'pass' if c.passed else 'fail'}'>{'PASS' if c.passed else 'FAIL'}</span></td>"
        f"<td>{html.escape(c.details)}</td></tr>"
        for c in reconciliation.checks
    )

    daily_attr_rows = "\n".join(
        f"<tr><td>{html.escape(format_utc(a.end_as_of)[:10])}</td>"
        f"<td class='num'>{a.nav_change_base:+,.2f}</td>"
        f"<td class='num'>{a.external_flows_base:+,.2f}</td>"
        f"<td class='num'>{a.total_local_return_base:+,.2f}</td>"
        f"<td class='num'>{a.total_fx_effect_base:+,.2f}</td>"
        f"<td class='num'>{a.residual_base:+,.2f}</td></tr>"
        for a in daily_attributions
    )

    cum = cumulative_attribution
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Global Multi-Currency Portfolio Engine — {html.escape(latest.portfolio_id)}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; margin: 24px; background: #f8fafc; color: #0f172a; }}
  h1, h2 {{ margin: 0 0 12px 0; }}
  .header {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 20px; border-bottom: 2px solid #e2e8f0; padding-bottom: 12px; }}
  .cards {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 14px; margin-bottom: 24px; }}
  .card {{ background: #fff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 16px; box-shadow: 0 1px 2px rgba(0,0,0,0.03); }}
  .card .label {{ font-size: 12px; text-transform: uppercase; color: #64748b; letter-spacing: 0.04em; }}
  .card .value {{ font-size: 24px; font-weight: 700; margin-top: 6px; }}
  .panel {{ background: #fff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 18px; margin-bottom: 20px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 14px; }}
  th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid #e2e8f0; }}
  th {{ background: #f1f5f9; font-weight: 600; color: #334155; }}
  td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .badge {{ display: inline-block; padding: 3px 10px; border-radius: 999px; font-size: 12px; font-weight: 700; }}
  .badge.pass {{ background: #dcfce7; color: #166534; }}
  .badge.fail {{ background: #fee2e2; color: #991b1b; }}
  .meta {{ font-size: 13px; color: #475569; }}
  code {{ background: #f1f5f9; padding: 2px 5px; border-radius: 4px; font-size: 12px; }}
</style>
</head>
<body>
  <div class="header">
    <div>
      <h1>Global Multi-Currency Portfolio Dashboard</h1>
      <div class="meta">Portfolio: <strong>{html.escape(latest.portfolio_id)}</strong> &middot; Base: <strong>{base}</strong> &middot; Method: <strong>{html.escape(latest.cost_basis_method)}</strong> &middot; As Of: <code>{html.escape(format_utc(latest.as_of))}</code></div>
    </div>
    <div>{status_badge}</div>
  </div>

  <div class="cards">
    <div class="card"><div class="label">Closing NAV ({base})</div><div class="value">{latest.nav_base:,.2f}</div></div>
    <div class="card"><div class="label">Net Flows ({base})</div><div class="value">{cum.external_flows_base:+,.2f}</div></div>
    <div class="card"><div class="label">Local Asset Return ({base})</div><div class="value">{cum.total_local_return_base:+,.2f}</div></div>
    <div class="card"><div class="label">FX Translation &amp; Spread ({base})</div><div class="value">{cum.total_fx_effect_base:+,.2f}</div></div>
    <div class="card"><div class="label">Reconciliation Residual ({base})</div><div class="value">{cum.residual_base:+,.2f}</div></div>
  </div>

  <div class="panel">
    <h2>Multi-Currency Exposure ({base} Base)</h2>
    <table>
      <thead><tr><th>Currency</th><th class="num">Settled Cash</th><th class="num">Pending Settle</th><th class="num">Positions MV (Local)</th><th class="num">FX to {base}</th><th class="num">Net Assets ({base})</th></tr></thead>
      <tbody>{ccy_rows}</tbody>
    </table>
  </div>

  <div class="panel">
    <h2>Open Positions</h2>
    <table>
      <thead><tr><th>Instrument</th><th>CCY</th><th class="num">Qty</th><th class="num">Avg Cost</th><th class="num">Mkt Price</th><th class="num">MV (Local)</th><th class="num">Unrealised (Local)</th><th class="num">MV ({base})</th></tr></thead>
      <tbody>{pos_rows}</tbody>
    </table>
  </div>

  <div class="panel">
    <h2>Daily NAV History &amp; Attribution Bridge ({base})</h2>
    <table>
      <thead><tr><th>Date (UTC)</th><th class="num">Cash ({base})</th><th class="num">Positions ({base})</th><th class="num">NAV ({base})</th><th>State Digest</th></tr></thead>
      <tbody>{nav_rows}</tbody>
    </table>
    <br />
    <table>
      <thead><tr><th>Period End</th><th class="num">&Delta; NAV</th><th class="num">External Flows</th><th class="num">Local Return</th><th class="num">FX Effect</th><th class="num">Residual</th></tr></thead>
      <tbody>{daily_attr_rows}</tbody>
    </table>
  </div>

  <div class="panel">
    <h2>Daily Reconciliation Controls</h2>
    <table>
      <thead><tr><th>Control</th><th>Status</th><th>Details</th></tr></thead>
      <tbody>{recon_rows}</tbody>
    </table>
  </div>
</body>
</html>
"""
