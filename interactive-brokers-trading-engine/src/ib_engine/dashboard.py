"""Audit dashboard HTTP server (zero-dependency stdlib + optional FastAPI wrapper)."""

from __future__ import annotations

import html
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from ib_engine.engine import TradingEngine


def render_dashboard_html(engine: TradingEngine) -> str:
    """Render a self-contained HTML audit dashboard for orders, fills, portfolio, and journal."""
    health = engine.health_snapshot()
    portfolio = engine.portfolio_snapshot()
    orders = [o.to_dict() for o in engine.oms.all_orders()]
    executions = engine.journal.list_executions()
    reconcile = engine.journal.latest_reconciliation()
    events = engine.journal.list_events(limit=50)

    def _esc(val: Any) -> str:
        return html.escape(str(val) if val is not None else "-")

    order_rows = "".join(
        f"<tr><td>{_esc(o['order_id'])}</td><td>{_esc(o['intent_id'])}</td>"
        f"<td>{_esc(o['symbol'])}</td><td>{_esc(o['side'])} {_esc(o['order_type'])}</td>"
        f"<td>{_esc(o['quantity'])}</td><td>{_esc(o['filled_qty'])}</td>"
        f"<td>{_esc(o['remaining_qty'])}</td><td>{_esc(o['cancelled_qty'])}</td>"
        f"<td>{_esc(o['limit_price'])}</td><td><strong>{_esc(o['status'])}</strong></td>"
        f"<td>{_esc(o['correlation_id'])}</td></tr>"
        for o in orders
    ) or "<tr><td colspan='11'>No orders recorded.</td></tr>"

    exec_rows = "".join(
        f"<tr><td>{_esc(e['exec_id'])}</td><td>{_esc(e['order_id'])}</td>"
        f"<td>{_esc(e['symbol'])}</td><td>{_esc(e['side'])}</td>"
        f"<td>{_esc(e['shares'])}</td><td>{_esc(e['price_quote'])} {_esc(e['quote_currency'])}</td>"
        f"<td>{_esc(e['price_settlement'])} {_esc(e['settlement_currency'])}</td>"
        f"<td>{_esc(e['commission'])}</td><td>{_esc(e['tax'])}</td>"
        f"<td>{_esc(e['timestamp'])}</td></tr>"
        for e in executions
    ) or "<tr><td colspan='10'>No executions recorded.</td></tr>"

    pos_rows = "".join(
        f"<tr><td>{_esc(p['symbol'])}</td><td>{_esc(p['con_id'])}</td>"
        f"<td>{_esc(p['quantity'])}</td><td>{_esc(p['avg_cost_settlement'])} {_esc(p['settlement_currency'])}</td>"
        f"<td>{_esc(p['mark_price_settlement'])}</td><td>{_esc(p['unrealized_pnl'])}</td>"
        f"<td>{_esc(p['commissions_paid'])}</td><td>{_esc(p['taxes_paid'])}</td></tr>"
        for p in portfolio["positions"]
    ) or "<tr><td colspan='8'>No open positions.</td></tr>"

    cash_pills = " ".join(
        f"<span class='pill'>{_esc(ccy)}: <strong>{_esc(bal)}</strong></span>"
        for ccy, bal in portfolio["cash"].items()
    )

    reconcile_badge = "N/A"
    if reconcile is not None:
        reconcile_badge = (
            "<span class='ok'>MATCHED</span>"
            if reconcile.get("matched")
            else f"<span class='err'>MISMATCH ({reconcile.get('discrepancy_count')})</span>"
        )

    event_rows = "".join(
        f"<tr><td>{_esc(ev['id'])}</td><td>{_esc(ev['timestamp'])}</td>"
        f"<td>{_esc(ev['event_type'])}</td><td>{_esc(ev['correlation_id'])}</td>"
        f"<td><code>{_esc(json.dumps(ev['payload'])[:140])}</code></td></tr>"
        for ev in reversed(events)
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>IBKR Trading Engine — Audit Dashboard</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; margin: 24px; background: #0f172a; color: #e2e8f0; }}
  h1, h2 {{ color: #f8fafc; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; margin-bottom: 20px; }}
  .card {{ background: #1e293b; border: 1px solid #334155; border-radius: 8px; padding: 14px; }}
  .label {{ font-size: 12px; color: #94a3b8; text-transform: uppercase; }}
  .val {{ font-size: 20px; font-weight: 600; margin-top: 4px; }}
  .pill {{ display: inline-block; background: #334155; padding: 4px 10px; border-radius: 999px; margin-right: 8px; }}
  .ok {{ color: #4ade80; font-weight: 700; }}
  .err {{ color: #f87171; font-weight: 700; }}
  table {{ width: 100%; border-collapse: collapse; margin-bottom: 24px; font-size: 13px; background: #1e293b; }}
  th, td {{ border: 1px solid #334155; padding: 8px 10px; text-align: left; }}
  th {{ background: #0f172a; color: #cbd5e1; }}
  code {{ font-size: 12px; color: #93c5fd; }}
</style>
</head>
<body>
  <h1>Interactive Brokers Trading Engine — Audit Dashboard</h1>
  <p>Mode: <strong>{_esc(health['config']['mode'])}</strong> |
     Config Version: <code>{_esc(health['config']['config_version'])}</code> |
     Session: <strong>{_esc(health['session']['state'])}</strong> (gen {_esc(health['session']['generation'])}) |
     Reconciliation: {reconcile_badge}</p>

  <div class="grid">
    <div class="card"><div class="label">Orders</div><div class="val">{_esc(health['oms']['total_orders'])} (open: {_esc(health['oms']['open_orders'])})</div></div>
    <div class="card"><div class="label">Executions</div><div class="val">{_esc(health['oms']['executions'])}</div></div>
    <div class="card"><div class="label">Duplicate Execs Blocked</div><div class="val">{_esc(health['oms']['duplicate_executions_suppressed'])}</div></div>
    <div class="card"><div class="label">Reconnects</div><div class="val">{_esc(health['reconnect_count'])}</div></div>
  </div>

  <h2>Paper Portfolio Cash</h2>
  <p>{cash_pills}</p>

  <h2>Positions</h2>
  <table>
    <thead><tr><th>Symbol</th><th>conId</th><th>Qty</th><th>Avg Cost</th><th>Mark</th><th>Unrealized PnL</th><th>Commissions</th><th>Stamp Duty / Tax</th></tr></thead>
    <tbody>{pos_rows}</tbody>
  </table>

  <h2>Orders</h2>
  <table>
    <thead><tr><th>Order ID</th><th>Intent ID</th><th>Symbol</th><th>Side/Type</th><th>Qty</th><th>Filled</th><th>Remaining</th><th>Cancelled</th><th>Limit</th><th>Status</th><th>Correlation ID</th></tr></thead>
    <tbody>{order_rows}</tbody>
  </table>

  <h2>Deduplicated Executions</h2>
  <table>
    <thead><tr><th>Exec ID</th><th>Order ID</th><th>Symbol</th><th>Side</th><th>Shares</th><th>Quote Price</th><th>Settlement Price</th><th>Commission</th><th>Tax</th><th>Timestamp</th></tr></thead>
    <tbody>{exec_rows}</tbody>
  </table>

  <h2>Recent Audit Journal (Latest 50)</h2>
  <table>
    <thead><tr><th>#</th><th>Timestamp</th><th>Event Type</th><th>Correlation ID</th><th>Payload</th></tr></thead>
    <tbody>{event_rows}</tbody>
  </table>
</body>
</html>"""


def dispatch_api_request(engine: TradingEngine, path: str, query_string: str = "") -> Tuple[int, str, bytes]:
    """Pure request router used by stdlib HTTP server and tests."""
    params = parse_qs(query_string)
    if path == "/" or path == "/dashboard":
        body = render_dashboard_html(engine).encode("utf-8")
        return HTTPStatus.OK, "text/html; charset=utf-8", body
    if path == "/health":
        return HTTPStatus.OK, "application/json", json.dumps(engine.health_snapshot(), indent=2).encode("utf-8")
    if path == "/api/orders":
        data = [o.to_dict() for o in engine.oms.all_orders()]
        return HTTPStatus.OK, "application/json", json.dumps(data, indent=2).encode("utf-8")
    if path == "/api/executions":
        data = engine.journal.list_executions()
        return HTTPStatus.OK, "application/json", json.dumps(data, indent=2).encode("utf-8")
    if path == "/api/portfolio":
        return HTTPStatus.OK, "application/json", json.dumps(engine.portfolio_snapshot(), indent=2).encode("utf-8")
    if path == "/api/reconciliation":
        data = engine.journal.latest_reconciliation() or {"matched": None, "detail": "No reconciliation run yet"}
        return HTTPStatus.OK, "application/json", json.dumps(data, indent=2).encode("utf-8")
    if path == "/api/journal":
        corr = params.get("correlation_id", [None])[0]
        ev_type = params.get("event_type", [None])[0]
        limit = int(params.get("limit", ["200"])[0])
        data = engine.journal.list_events(correlation_id=corr, event_type=ev_type, limit=limit)
        return HTTPStatus.OK, "application/json", json.dumps(data, indent=2).encode("utf-8")
    return HTTPStatus.NOT_FOUND, "application/json", json.dumps({"error": f"Unknown route {path}"}).encode("utf-8")


def create_audit_server(
    engine: TradingEngine,
    *,
    host: str = "127.0.0.1",
    port: int = 8080,
) -> ThreadingHTTPServer:
    """Create a zero-dependency ThreadingHTTPServer serving the audit dashboard."""

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            status, content_type, body = dispatch_api_request(engine, parsed.path, parsed.query)
            self.send_response(int(status))
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    return ThreadingHTTPServer((host, port), _Handler)


def create_fastapi_app(engine: TradingEngine):
    """Optional FastAPI wrapper when `fastapi` extra is installed."""
    from fastapi import FastAPI  # type: ignore
    from fastapi.responses import HTMLResponse  # type: ignore

    app = FastAPI(title="IBKR Trading Engine Audit API", version="0.1.0")

    @app.get("/", response_class=HTMLResponse)
    def dashboard() -> str:
        return render_dashboard_html(engine)

    @app.get("/health")
    def health() -> Dict[str, Any]:
        return engine.health_snapshot()

    @app.get("/api/orders")
    def orders() -> Any:
        return [o.to_dict() for o in engine.oms.all_orders()]

    @app.get("/api/executions")
    def executions() -> Any:
        return engine.journal.list_executions()

    @app.get("/api/portfolio")
    def portfolio() -> Dict[str, Any]:
        return engine.portfolio_snapshot()

    @app.get("/api/reconciliation")
    def reconciliation() -> Dict[str, Any]:
        return engine.journal.latest_reconciliation() or {"matched": None}

    @app.get("/api/journal")
    def journal(correlation_id: Optional[str] = None, event_type: Optional[str] = None, limit: int = 200) -> Any:
        return engine.journal.list_events(correlation_id=correlation_id, event_type=event_type, limit=limit)

    return app
