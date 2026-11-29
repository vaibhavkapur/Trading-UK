"""Self-contained interactive HTML search & data-lineage dashboard generator."""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any, Dict, List

from uk_equity_scanner.domain.models import ScreeningResult, format_utc_timestamp


def render_dashboard_html(
    result: ScreeningResult,
    alerts: List[Dict[str, Any]],
) -> str:
    """Generate a zero-dependency interactive HTML search, filter, and lineage dashboard."""
    payload = {
        "snapshot": result.to_dict(),
        "alerts": alerts,
    }
    data_json = json.dumps(payload).replace("</", "<\\/")
    title = f"UK Equity Market Scanner — {html.escape(result.snapshot_id)}"
    as_of_str = html.escape(format_utc_timestamp(result.as_of))
    licence = html.escape(result.data_licence)
    dsl_esc = html.escape(result.dsl or "(All Fresh Eligible Instruments)")

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{title}</title>
<style>
  :root {{
    --bg: #0f172a; --panel: #1e293b; --border: #334155;
    --text: #e2e8f0; --muted: #94a3b8; --accent: #38bdf8;
    --good: #22c55e; --warn: #f59e0b; --bad: #ef4444;
  }}
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
    background: var(--bg); color: var(--text); margin: 0; padding: 24px; line-height: 1.45; }}
  h1, h2 {{ margin: 0 0 8px 0; }}
  .meta {{ color: var(--muted); font-size: 0.9rem; margin-bottom: 18px; }}
  .cards {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; margin-bottom: 20px; }}
  .card {{ background: var(--panel); border: 1px solid var(--border); border-radius: 8px; padding: 12px 14px; }}
  .card .label {{ font-size: 0.78rem; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; }}
  .card .val {{ font-size: 1.35rem; font-weight: 700; margin-top: 4px; color: var(--accent); }}
  .controls {{ display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 14px; align-items: center; }}
  input, select {{ background: var(--panel); color: var(--text); border: 1px solid var(--border);
    border-radius: 6px; padding: 8px 10px; font-size: 0.9rem; }}
  table {{ width: 100%; border-collapse: collapse; background: var(--panel); border-radius: 8px; overflow: hidden; font-size: 0.86rem; }}
  th, td {{ padding: 9px 10px; border-bottom: 1px solid var(--border); text-align: left; white-space: nowrap; }}
  th {{ background: #172033; color: var(--muted); font-weight: 600; cursor: pointer; }}
  tr:hover {{ background: #263449; }}
  .num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .pill {{ display: inline-block; padding: 2px 7px; border-radius: 999px; font-size: 0.74rem; font-weight: 600; }}
  .fresh {{ background: rgba(34,197,94,0.18); color: var(--good); }}
  .stale {{ background: rgba(239,68,68,0.18); color: var(--bad); }}
  .gbp {{ background: rgba(56,189,248,0.18); color: var(--accent); }}
  .gbx {{ background: rgba(245,158,11,0.18); color: var(--warn); }}
  .drawer {{ margin-top: 18px; background: var(--panel); border: 1px solid var(--border); border-radius: 8px; padding: 14px; }}
  .grid-2 {{ display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin-top: 18px; }}
  @media (max-width: 900px) {{ .grid-2 {{ grid-template-columns: 1fr; }} }}
  pre {{ background: #0b1220; padding: 10px; border-radius: 6px; overflow-x: auto; font-size: 0.8rem; color: #cbd5e1; }}
  .disclaimer {{ font-size: 0.8rem; color: var(--muted); margin-top: 18px; border-top: 1px solid var(--border); padding-top: 10px; }}
</style>
</head>
<body>
  <h1>UK Equity Market Scanner</h1>
  <div class="meta">
    Snapshot: <strong>{html.escape(result.snapshot_id)}</strong> &middot;
    As-Of (UTC): <strong>{as_of_str}</strong> &middot;
    Config: <strong>{html.escape(result.config_version)}</strong> &middot;
    Licence: <strong>{licence}</strong> &middot;
    DSL: <code>{dsl_esc}</code>
  </div>

  <div class="cards" id="kpi-cards"></div>

  <div class="controls">
    <input id="searchInput" type="text" placeholder="Search ticker, ISIN, name, sector..." size="34" />
    <select id="sectorFilter"><option value="">All Sectors</option></select>
    <select id="currencyFilter">
      <option value="">All Exchange Currencies</option>
      <option value="GBX">GBX (Pence)</option>
      <option value="GBP">GBP (Pounds)</option>
    </select>
    <label style="font-size:0.86rem;color:var(--muted);">
      Min 20d ADV (£M): <input id="minAdv" type="number" step="0.5" value="0" style="width:80px;" />
    </label>
  </div>

  <table>
    <thead>
      <tr>
        <th>Ticker</th><th>ISIN</th><th>MIC</th><th>Sector</th><th>Native Ccy</th>
        <th class="num">Native Px</th><th class="num">Norm GBP</th><th class="num">Mkt Cap (£B)</th>
        <th class="num">20d ADV (£M)</th><th class="num">20d Mom</th><th class="num">20d Vol</th>
        <th class="num">P/E</th><th class="num">Div %</th><th>Freshness</th><th>PIT Filing</th>
      </tr>
    </thead>
    <tbody id="resultsBody"></tbody>
  </table>

  <div class="drawer" id="lineageDrawer">
    <h2>Data Lineage Inspector</h2>
    <div style="color:var(--muted);font-size:0.86rem;">Click any row above to inspect full quote freshness, source, revision, licence, and point-in-time filing lineage.</div>
    <pre id="lineageJson">Select an equity row to inspect lineage...</pre>
  </div>

  <div class="grid-2">
    <div class="drawer">
      <h2>Deduplicated Alerts</h2>
      <div id="alertsList"></div>
    </div>
    <div class="drawer">
      <h2>Excluded / Stale Instruments</h2>
      <div id="excludedList"></div>
    </div>
  </div>

  <div class="disclaimer">
    Offline simulation prototype using 100% synthetic LSE fixtures ({licence}). Not live market data or investment advice.
    Digest: <code>{html.escape(result.result_digest)}</code>
  </div>

<script>
const DATA = {data_json};
const snap = DATA.snapshot;
const rows = snap.results || [];
const alerts = DATA.alerts || [];
const excluded = snap.excluded || [];

function fmtNum(v, d=2) {{ return (v === null || v === undefined || v === '') ? '—' : Number(v).toFixed(d); }}
function fmtPct(v) {{ return (v === null || v === undefined) ? '—' : (Number(v)*100).toFixed(2) + '%'; }}

const kpis = [
  ['Active Universe', snap.counts.universe_active],
  ['Fresh Eligible', snap.counts.fresh_eligible],
  ['Matched Screen', snap.counts.matched],
  ['Excluded Stale', snap.counts.excluded_stale],
  ['Future Filings Blocked', snap.counts.future_filings_blocked],
  ['Deduplicated Alerts', alerts.length],
];
document.getElementById('kpi-cards').innerHTML = kpis.map(([k,v]) =>
  `<div class="card"><div class="label">${{k}}</div><div class="val">${{v}}</div></div>`
).join('');

const sectors = [...new Set(rows.map(r => r.sector))].sort();
const secEl = document.getElementById('sectorFilter');
sectors.forEach(s => {{ const o = document.createElement('option'); o.value = s; o.textContent = s; secEl.appendChild(o); }});

function renderTable() {{
  const q = document.getElementById('searchInput').value.trim().toLowerCase();
  const sec = secEl.value;
  const ccy = document.getElementById('currencyFilter').value;
  const minAdvM = Number(document.getElementById('minAdv').value || 0) * 1e6;

  const filtered = rows.filter(r => {{
    if (sec && r.sector !== sec) return false;
    if (ccy && r.exchange_currency !== ccy) return false;
    const adv = r.metrics.adv_value_gbp_20d ? Number(r.metrics.adv_value_gbp_20d) : 0;
    if (adv < minAdvM) return false;
    if (q) {{
      const hay = `${{r.ticker}} ${{r.isin}} ${{r.name}} ${{r.sector}} ${{r.segment}}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }}
    return true;
  }});

  const tbody = document.getElementById('resultsBody');
  tbody.innerHTML = filtered.map((r, idx) => {{
    const m = r.metrics, l = r.lineage;
    const mcapB = m.market_cap_gbp ? (Number(m.market_cap_gbp)/1e9).toFixed(2) : '—';
    const advM = m.adv_value_gbp_20d ? (Number(m.adv_value_gbp_20d)/1e6).toFixed(2) : '—';
    const ccyClass = r.exchange_currency === 'GBP' ? 'gbp' : 'gbx';
    const freshBadge = l.is_quote_fresh
      ? `<span class="pill fresh">FRESH (${{Math.round(l.quote_age_seconds)}}s)</span>`
      : `<span class="pill stale">STALE</span>`;
    return `<tr data-isin="${{r.isin}}" style="cursor:pointer;">
      <td><strong>${{r.ticker}}</strong></td>
      <td>${{r.isin}}</td><td>${{r.mic}}</td><td>${{r.sector}}</td>
      <td><span class="pill ${{ccyClass}}">${{r.exchange_currency}}</span></td>
      <td class="num">${{fmtNum(m.price_native, 2)}}</td>
      <td class="num">£${{fmtNum(m.price_gbp, 4)}}</td>
      <td class="num">${{mcapB}}</td>
      <td class="num">${{advM}}</td>
      <td class="num">${{fmtPct(m.momentum_20d)}}</td>
      <td class="num">${{fmtPct(m.volatility_20d)}}</td>
      <td class="num">${{fmtNum(m.pe_ratio, 2)}}</td>
      <td class="num">${{fmtNum(m.dividend_yield_pct, 2)}}</td>
      <td>${{freshBadge}}</td>
      <td>${{l.fundamental_filing_id || l.fundamental_status}}</td>
    </tr>`;
  }}).join('');

  tbody.querySelectorAll('tr').forEach(tr => {{
    tr.addEventListener('click', () => {{
      const found = rows.find(x => x.isin === tr.dataset.isin);
      document.getElementById('lineageJson').textContent = JSON.stringify(found.lineage, null, 2);
    }});
  }});
}}

['searchInput','sectorFilter','currencyFilter','minAdv'].forEach(id =>
  document.getElementById(id).addEventListener('input', renderTable)
);
renderTable();

document.getElementById('alertsList').innerHTML = alerts.length
  ? alerts.map(a => `<div style="padding:6px 0;border-bottom:1px solid var(--border);">
      <strong>${{a.alert_id}}</strong> &middot; <span class="pill gbp">${{a.rule_id}}</span>
      &middot; <strong>${{a.ticker}}</strong> (£${{a.price_gbp}})
      <div style="color:var(--muted);font-size:0.8rem;">Window: ${{a.window_bucket}} &middot; Source: ${{a.price_source}}</div>
    </div>`).join('')
  : '<div style="color:var(--muted);">No alerts emitted.</div>';

document.getElementById('excludedList').innerHTML = excluded.length
  ? excluded.map(e => `<div style="padding:6px 0;border-bottom:1px solid var(--border);">
      <strong>${{e.ticker}}</strong> (${{e.isin}}) &middot; <span class="pill stale">${{e.reason}}</span>
      <div style="color:var(--muted);font-size:0.8rem;">${{e.details}}</div>
    </div>`).join('')
  : '<div style="color:var(--muted);">No excluded instruments.</div>';
</script>
</body>
</html>
"""


def write_dashboard_html(
    result: ScreeningResult,
    alerts: List[Dict[str, Any]],
    output_path: Path,
) -> Path:
    """Write interactive HTML dashboard to `output_path`."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(render_dashboard_html(result, alerts), encoding="utf-8")
    return output_path
