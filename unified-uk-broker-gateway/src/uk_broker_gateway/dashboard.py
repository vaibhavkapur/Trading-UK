"""Self-contained local operations dashboard (HTML) for the Unified UK Broker Gateway."""

from __future__ import annotations

import html
from typing import Any, Dict, List

from .application.gateway import UnifiedBrokerGateway


def render_dashboard_html(gateway: UnifiedBrokerGateway) -> str:
    health = gateway.health_snapshot()
    caps = gateway.list_capabilities()
    portfolio = gateway.get_portfolio()
    orders = gateway.list_orders()
    audits = gateway.store.list_audit(limit=30)

    cap_rows = []
    for c in caps:
        cb = c["circuit_breaker"]
        cred = c["credential_status"] or {}
        cb_badge = (
            f'<span class="badge ok">{html.escape(cb["state"])}</span>'
            if cb["state"] == "CLOSED"
            else f'<span class="badge warn">{html.escape(cb["state"])}</span>'
        )
        cred_badge = (
            '<span class="badge ok">VALID</span>'
            if cred.get("valid")
            else '<span class="badge err">EXPIRED</span>'
        )
        cap_rows.append(
            "<tr>"
            f"<td><strong>{html.escape(c['display_name'])}</strong><br><code>{html.escape(c['broker'])}</code></td>"
            f"<td>{html.escape(', '.join(c['product_classes']))}</td>"
            f"<td>{html.escape(', '.join(c['account_types']))}</td>"
            f"<td>{html.escape(', '.join(c['order_types']))}</td>"
            f"<td>{'Yes' if c['supports_fractional_quantity'] else 'No'} / "
            f"{'Yes' if c['supports_short_selling'] else 'No'} / "
            f"{'Yes' if c['supports_guaranteed_stop'] else 'No'}</td>"
            f"<td>{cred_badge}</td>"
            f"<td>{cb_badge}</td>"
            "</tr>"
        )

    exp_rows = []
    for pclass, metrics in portfolio["exposure_by_product_class"].items():
        exp_rows.append(
            "<tr>"
            f"<td><strong>{html.escape(pclass)}</strong></td>"
            f"<td>{metrics['position_count']}</td>"
            f"<td>£{html.escape(metrics['gross_market_value_gbp'])}</td>"
            f"<td>£{html.escape(metrics['net_market_value_gbp'])}</td>"
            f"<td>£{html.escape(metrics['margin_required_gbp'])}</td>"
            f"<td>£{html.escape(metrics['unrealized_pnl_gbp'])}</td>"
            "</tr>"
        )

    order_rows = []
    for o in reversed(orders[-25:]):
        st_cls = "ok"
        if o.state.value == "UNKNOWN":
            st_cls = "err"
        elif o.state.value in ("REJECTED", "CANCELLED"):
            st_cls = "warn"
        order_rows.append(
            "<tr>"
            f"<td><code>{html.escape(o.order_id)}</code></td>"
            f"<td>{html.escape(o.broker.value)}</td>"
            f"<td>{html.escape(o.canonical_symbol)}<br><small>{html.escape(o.product_class.value)}</small></td>"
            f"<td><code>{html.escape(o.broker_native_instrument_id)}</code></td>"
            f"<td>{html.escape(o.side.value)} {html.escape(str(o.quantity))} {html.escape(o.order_type.value)}</td>"
            f"<td><span class='badge {st_cls}'>{html.escape(o.state.value)}</span></td>"
            f"<td><code>{html.escape(o.broker_order_id or '-')}</code></td>"
            "</tr>"
        )
    if not order_rows:
        order_rows.append("<tr><td colspan='7'>No orders submitted yet.</td></tr>")

    audit_rows: List[str] = []
    for a in reversed(audits[-15:]):
        audit_rows.append(
            "<tr>"
            f"<td><small>{html.escape(a.timestamp_utc.isoformat())}</small></td>"
            f"<td><code>{html.escape(a.correlation_id)}</code></td>"
            f"<td>{html.escape(a.event_type)}</td>"
            f"<td>{html.escape(a.broker.value if a.broker else '-')}</td>"
            f"<td>{html.escape(a.outcome)}</td>"
            "</tr>"
        )
    if not audit_rows:
        audit_rows.append("<tr><td colspan='5'>No audit events recorded yet.</td></tr>")

    totals: Dict[str, Any] = portfolio["totals"]

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Unified UK Broker Gateway — Operations Dashboard</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; margin: 24px; background: #0f172a; color: #e2e8f0; }}
    h1, h2 {{ color: #f8fafc; margin-bottom: 8px; }}
    .meta {{ color: #94a3b8; margin-bottom: 20px; font-size: 0.9rem; }}
    .cards {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 14px; margin-bottom: 24px; }}
    .card {{ background: #1e293b; border: 1px solid #334155; border-radius: 8px; padding: 14px; }}
    .card .label {{ color: #94a3b8; font-size: 0.8rem; text-transform: uppercase; }}
    .card .val {{ font-size: 1.4rem; font-weight: 700; margin-top: 4px; color: #38bdf8; }}
    table {{ width: 100%; border-collapse: collapse; margin-bottom: 26px; background: #1e293b; border-radius: 8px; overflow: hidden; }}
    th, td {{ padding: 10px 12px; border-bottom: 1px solid #334155; text-align: left; font-size: 0.88rem; }}
    th {{ background: #0b1220; color: #94a3b8; text-transform: uppercase; font-size: 0.75rem; }}
    code {{ background: #0b1220; padding: 2px 5px; border-radius: 4px; color: #7dd3fc; }}
    .badge {{ padding: 2px 8px; border-radius: 12px; font-weight: 600; font-size: 0.75rem; }}
    .badge.ok {{ background: #064e3b; color: #6ee7b7; }}
    .badge.warn {{ background: #78350f; color: #fcd34d; }}
    .badge.err {{ background: #7f1d1d; color: #fca5a5; }}
    .actions {{ margin-bottom: 18px; display: flex; gap: 10px; }}
    button, a.btn {{ background: #0284c7; color: #fff; border: none; padding: 8px 14px; border-radius: 6px; cursor: pointer; text-decoration: none; font-size: 0.85rem; }}
    button:hover, a.btn:hover {{ background: #0369a1; }}
  </style>
</head>
<body>
  <h1>Unified UK Broker Gateway</h1>
  <div class="meta">
    Config: <code>{html.escape(health['config_version'])}</code> ·
    Environment: <code>{html.escape(health['environment'])}</code> ·
    Live Brokers Allowed: <code>{html.escape(str(health['allow_live_brokers']))}</code>
  </div>

  <div class="actions">
    <button onclick="fetch('/v1/reconcile', {{method:'POST', headers:{{'Content-Type':'application/json'}}, body:'{{}}'}}).then(()=>location.reload())">Run Reconciliation Worker</button>
    <a class="btn" href="/openapi.json" target="_blank">OpenAPI 3.1 Spec</a>
    <a class="btn" href="/v1/portfolio" target="_blank">Portfolio JSON</a>
    <a class="btn" href="/v1/capabilities" target="_blank">Capabilities JSON</a>
  </div>

  <div class="cards">
    <div class="card"><div class="label">Total Cash (GBP eq)</div><div class="val">£{html.escape(totals['total_cash_gbp'])}</div></div>
    <div class="card"><div class="label">Margin Used (GBP)</div><div class="val">£{html.escape(totals['total_margin_used_gbp'])}</div></div>
    <div class="card"><div class="label">Margin Available (GBP)</div><div class="val">£{html.escape(totals['total_margin_available_gbp'])}</div></div>
    <div class="card"><div class="label">Unrealized PnL (GBP)</div><div class="val">£{html.escape(totals['total_unrealized_pnl_gbp'])}</div></div>
  </div>

  <h2>Broker Capability Matrix &amp; Health</h2>
  <table>
    <thead><tr><th>Broker</th><th>Product Classes</th><th>Accounts</th><th>Order Types</th><th>Frac / Short / G-Stop</th><th>Credentials</th><th>Breaker</th></tr></thead>
    <tbody>{''.join(cap_rows)}</tbody>
  </table>

  <h2>Portfolio Exposure by Product Class (Never Conflated)</h2>
  <table>
    <thead><tr><th>Product Class</th><th>Positions</th><th>Gross MV (GBP)</th><th>Net MV (GBP)</th><th>Margin Req (GBP)</th><th>Unrealized PnL (GBP)</th></tr></thead>
    <tbody>{''.join(exp_rows)}</tbody>
  </table>

  <h2>Recent Canonical Orders</h2>
  <table>
    <thead><tr><th>Order ID</th><th>Broker</th><th>Instrument</th><th>Native ID</th><th>Instruction</th><th>State</th><th>Broker Order ID</th></tr></thead>
    <tbody>{''.join(order_rows)}</tbody>
  </table>

  <h2>Audit Log (Recent)</h2>
  <table>
    <thead><tr><th>Timestamp (UTC)</th><th>Correlation ID</th><th>Event</th><th>Broker</th><th>Outcome</th></tr></thead>
    <tbody>{''.join(audit_rows)}</tbody>
  </table>
</body>
</html>
"""
