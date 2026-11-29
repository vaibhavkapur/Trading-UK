"""Standalone offline HTML scenario dashboard generator (zero external CDN dependencies)."""

from __future__ import annotations

import html
import json
from decimal import Decimal
from pathlib import Path
from typing import Optional, Union

from portfolio_agent.models import (
    RebalanceProposal,
    ScenarioSuiteReport,
    to_serializable,
)


def _fmt_pct(val: Union[Decimal, float]) -> str:
    return f"{float(val) * 100.0:.2f}%"


def _fmt_gbp(val: Optional[Decimal]) -> str:
    if val is None:
        return "N/A"
    sign = "-" if val < 0 else ""
    return f"{sign}£{abs(val):,.2f}"


def _build_allocation_svg(proposal: RebalanceProposal, suite: Optional[ScenarioSuiteReport]) -> str:
    holdings = proposal.valuation.holdings
    if not holdings or not proposal.valuation.weights:
        return "<p>No valid weights available (valuation blocked).</p>"

    width = 860
    height = 290
    pad_l, pad_r, pad_t, pad_b = 52, 20, 28, 56
    chart_w = width - pad_l - pad_r
    chart_h = height - pad_t - pad_b

    eq_map = {}
    if suite:
        for s in suite.strategies:
            if s.strategy_name == "Equal-Weight (1/N)":
                eq_map = s.weights

    max_w = 0.35
    for h in holdings:
        cw = float(proposal.valuation.weights.get(h.ticker, Decimal("0")))
        tw = float(proposal.optimization.target_weights.get(h.ticker, Decimal("0")))
        bw = float(h.benchmark_weight)
        ew = float(eq_map.get(h.ticker, Decimal("0")))
        max_w = max(max_w, cw, tw, bw, ew)
    max_w = max(0.35, min(1.0, ((int(max_w * 20) + 1) / 20.0)))

    lines = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" height="{height}" role="img" aria-label="Portfolio Allocation Comparison">',
    ]
    # Horizontal grid lines
    for step_idx in range(5):
        frac = step_idx / 4.0
        y = pad_t + chart_h * (1.0 - frac)
        lbl = f"{max_w * frac * 100:.0f}%"
        lines.append(
            f'<line x1="{pad_l}" y1="{y:.1f}" x2="{width - pad_r}" y2="{y:.1f}" stroke="#e2e8f0" stroke-width="1"/>'
        )
        lines.append(
            f'<text x="{pad_l - 8}" y="{y + 4:.1f}" text-anchor="end" font-size="11" fill="#64748b">{lbl}</text>'
        )

    group_w = chart_w / max(1, len(holdings))
    bar_w = min(16.0, (group_w - 14.0) / 4.0)
    colors = [
        ("Current", "#94a3b8"),
        ("Proposed", "#0f766e"),
        ("Benchmark", "#2563eb"),
        ("Equal-Weight", "#d97706"),
    ]

    for idx, h in enumerate(holdings):
        gx = pad_l + idx * group_w + (group_w - 4 * bar_w - 6) / 2.0
        vals = [
            float(proposal.valuation.weights.get(h.ticker, Decimal("0"))),
            float(proposal.optimization.target_weights.get(h.ticker, Decimal("0"))),
            float(h.benchmark_weight),
            float(eq_map.get(h.ticker, Decimal("0"))),
        ]
        for b_idx, val in enumerate(vals):
            bh = (val / max_w) * chart_h
            bx = gx + b_idx * (bar_w + 2)
            by = pad_t + chart_h - bh
            title = f"{h.ticker} {colors[b_idx][0]}: {val * 100:.2f}%"
            lines.append(
                f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" '
                f'rx="2" fill="{colors[b_idx][1]}"><title>{html.escape(title)}</title></rect>'
            )
        cx = pad_l + (idx + 0.5) * group_w
        lines.append(
            f'<text x="{cx:.1f}" y="{height - 26}" text-anchor="middle" font-size="11" font-weight="600" fill="#1e293b">{html.escape(h.ticker)}</text>'
        )
        lines.append(
            f'<text x="{cx:.1f}" y="{height - 12}" text-anchor="middle" font-size="10" fill="#64748b">{html.escape(h.currency)}</text>'
        )

    # Legend
    lx = pad_l
    for label, color in colors:
        lines.append(f'<rect x="{lx}" y="6" width="11" height="11" rx="2" fill="{color}"/>')
        lines.append(f'<text x="{lx + 15}" y="15" font-size="11" fill="#334155">{label}</text>')
        lx += 115

    lines.append("</svg>")
    return "\n".join(lines)


def render_html_dashboard(
    proposal: RebalanceProposal,
    suite: Optional[ScenarioSuiteReport] = None,
) -> str:
    """Render a complete standalone interactive HTML dashboard string."""
    opt = proposal.optimization
    val = proposal.valuation
    nar = proposal.narrative

    status_colors = {
        "PROPOSED": ("#0f766e", "#ccfbf1"),
        "NO_TRADE": ("#1d4ed8", "#dbeafe"),
        "BLOCKED": ("#b91c1c", "#fee2e2"),
    }
    fg, bg = status_colors.get(proposal.status, ("#334155", "#e2e8f0"))

    te_before = _fmt_pct(opt.current_risk.tracking_error) if opt.current_risk else "N/A"
    te_after = _fmt_pct(opt.target_risk.tracking_error) if opt.target_risk else "N/A"
    vol_before = _fmt_pct(opt.current_risk.volatility) if opt.current_risk else "N/A"
    vol_after = _fmt_pct(opt.target_risk.volatility) if opt.target_risk else "N/A"
    viol_before = len(opt.current_constraints.violations) if opt.current_constraints else "N/A"
    viol_after = len(opt.target_constraints.violations) if opt.target_constraints else "N/A"

    trade_rows = []
    for tr in opt.trades:
        side_cls = "buy" if tr.side == "BUY" else "sell"
        trade_rows.append(
            f"<tr>"
            f"<td><strong>{html.escape(tr.ticker)}</strong></td>"
            f"<td><span class='pill {side_cls}'>{tr.side}</span></td>"
            f"<td class='num'>{_fmt_pct(tr.current_weight)}</td>"
            f"<td class='num'>{_fmt_pct(tr.target_weight)}</td>"
            f"<td class='num'>{float(tr.weight_delta) * 100:+.2f}%</td>"
            f"<td class='num'>{_fmt_gbp(tr.trade_gbp)}</td>"
            f"<td class='num'>{tr.estimated_quantity_delta:+.4f}</td>"
            f"<td class='num'>{_fmt_gbp(tr.stamp_duty_gbp)}</td>"
            f"<td class='num'>{_fmt_gbp(tr.total_cost_gbp)}</td>"
            f"</tr>"
        )
    if not trade_rows:
        trade_rows.append("<tr><td colspan='9' class='muted'>No trades proposed.</td></tr>")

    baseline_rows = []
    if suite:
        for st in suite.strategies:
            ok_badge = "<span class='pill buy'>PASS</span>" if st.constraints_passed else f"<span class='pill sell'>FAIL ({st.violation_count})</span>"
            baseline_rows.append(
                f"<tr>"
                f"<td><strong>{html.escape(st.strategy_name)}</strong></td>"
                f"<td class='num'>{_fmt_pct(st.expected_return)}</td>"
                f"<td class='num'>{_fmt_pct(st.volatility)}</td>"
                f"<td class='num'>{_fmt_pct(st.tracking_error)}</td>"
                f"<td class='num'>{_fmt_pct(st.one_way_turnover)}</td>"
                f"<td class='num'>{_fmt_gbp(st.estimated_cost_gbp)} ({st.estimated_cost_bps:.1f} bps)</td>"
                f"<td class='num'>{_fmt_pct(st.max_single_weight)}</td>"
                f"<td class='num'>{_fmt_pct(st.cash_weight)}</td>"
                f"<td>{ok_badge}</td>"
                f"</tr>"
            )

    suite_json = json.dumps(to_serializable(suite)) if suite else "null"
    drivers_html = "".join(f"<li>{html.escape(d)}</li>" for d in nar.key_drivers)
    risks_html = "".join(f"<li>{html.escape(r)}</li>" for r in nar.risk_and_uncertainty)
    unavail_html = (
        "".join(f"<li>{html.escape(u)}</li>" for u in nar.unavailable_inputs)
        if nar.unavailable_inputs
        else "<li class='muted'>None — all required prices and FX rates passed freshness checks.</li>"
    )
    claims_html = "".join(
        f"<tr><td><code>{html.escape(c.claim_id)}</code></td>"
        f"<td>{html.escape(c.statement)}</td>"
        f"<td><code>{html.escape(c.evidence_key)} = {html.escape(c.evidence_value)}</code></td></tr>"
        for c in nar.evidence_claims
    )

    svg_alloc = _build_allocation_svg(proposal, suite)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>AI Portfolio Management Agent — {html.escape(val.portfolio_id)}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; margin: 0; background: #f8fafc; color: #0f172a; line-height: 1.45; }}
  .wrap {{ max-width: 1120px; margin: 0 auto; padding: 24px 20px 48px; }}
  header {{ display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-start; gap: 12px; border-bottom: 1px solid #e2e8f0; padding-bottom: 16px; margin-bottom: 20px; }}
  h1 {{ margin: 0 0 4px; font-size: 22px; }}
  h2 {{ margin: 0 0 12px; font-size: 16px; color: #1e293b; }}
  .meta {{ font-size: 12px; color: #64748b; }}
  .status-pill {{ display: inline-block; padding: 6px 12px; border-radius: 999px; font-weight: 700; font-size: 12px; color: {fg}; background: {bg}; }}
  .gov-banner {{ background: #eff6ff; border: 1px solid #bfdbfe; color: #1e40af; padding: 10px 14px; border-radius: 8px; font-size: 13px; margin-bottom: 20px; }}
  .kpis {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(175px, 1fr)); gap: 12px; margin-bottom: 20px; }}
  .kpi {{ background: #fff; border: 1px solid #e2e8f0; border-radius: 10px; padding: 14px; }}
  .kpi .label {{ font-size: 11px; text-transform: uppercase; letter-spacing: 0.04em; color: #64748b; }}
  .kpi .val {{ font-size: 20px; font-weight: 700; margin-top: 4px; }}
  .kpi .sub {{ font-size: 12px; color: #475569; margin-top: 2px; }}
  .card {{ background: #fff; border: 1px solid #e2e8f0; border-radius: 10px; padding: 18px; margin-bottom: 18px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid #f1f5f9; }}
  th {{ font-size: 11px; text-transform: uppercase; color: #64748b; background: #f8fafc; }}
  td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .pill {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 700; }}
  .pill.buy {{ background: #dcfce7; color: #166534; }}
  .pill.sell {{ background: #fee2e2; color: #991b1b; }}
  .muted {{ color: #64748b; }}
  .tabs {{ display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }}
  .tab-btn {{ border: 1px solid #cbd5e1; background: #fff; border-radius: 6px; padding: 6px 12px; cursor: pointer; font-size: 12px; font-weight: 600; color: #334155; }}
  .tab-btn.active {{ background: #0f766e; border-color: #0f766e; color: #fff; }}
  .grid2 {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 16px; }}
  ul {{ margin: 0; padding-left: 18px; font-size: 13px; }}
  li {{ margin-bottom: 6px; }}
  code {{ background: #f1f5f9; padding: 1px 5px; border-radius: 4px; font-size: 12px; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>{html.escape(val.portfolio_name)}</h1>
      <div class="meta">
        Portfolio: <code>{html.escape(val.portfolio_id)}</code> &middot;
        As of: <code>{html.escape(val.as_of_utc)}</code> &middot;
        Policy: <code>{html.escape(proposal.policy_name)} v{html.escape(proposal.config_version)}</code> &middot;
        Correlation ID: <code>{html.escape(proposal.correlation_id)}</code>
      </div>
    </div>
    <div>
      <span class="status-pill">{html.escape(proposal.status)}</span>
    </div>
  </header>

  <div class="gov-banner">{html.escape(nar.governance_notice)}</div>

  <div class="kpis">
    <div class="kpi"><div class="label">GBP NAV</div><div class="val">{_fmt_gbp(val.nav_gbp)}</div><div class="sub">Base currency: {html.escape(val.base_currency)}</div></div>
    <div class="kpi"><div class="label">One-Way Turnover</div><div class="val">{_fmt_pct(opt.one_way_turnover)}</div><div class="sub">Est. Cost: {_fmt_gbp(opt.estimated_total_cost_gbp)} ({opt.estimated_cost_bps:.1f} bps)</div></div>
    <div class="kpi"><div class="label">Tracking Error</div><div class="val">{te_before} &rarr; {te_after}</div><div class="sub">Ex-ante annualized vs benchmark</div></div>
    <div class="kpi"><div class="label">Portfolio Volatility</div><div class="val">{vol_before} &rarr; {vol_after}</div><div class="sub">Policy violations: {viol_before} &rarr; {viol_after}</div></div>
  </div>

  <div class="card">
    <h2>Explainable Proposal Summary</h2>
    <p><strong>{html.escape(nar.headline)}</strong></p>
    <p>{html.escape(nar.summary)}</p>
    <div class="grid2">
      <div>
        <h2>Key Drivers</h2>
        <ul>{drivers_html}</ul>
      </div>
      <div>
        <h2>Risk, Uncertainty &amp; Unavailable Inputs</h2>
        <ul>{risks_html}</ul>
        <h2 style="margin-top:12px;">Data Quality / Unavailable Inputs</h2>
        <ul>{unavail_html}</ul>
      </div>
    </div>
  </div>

  <div class="card">
    <h2>Allocation Comparison (Current vs Constrained Rebalance vs Benchmark vs Equal-Weight)</h2>
    {svg_alloc}
  </div>

  <div class="card">
    <h2>Proposed Constrained Trade Blotter (Advisory / Paper-Demo Only)</h2>
    <table>
      <thead>
        <tr>
          <th>Ticker</th><th>Side</th><th class="num">Current Wt</th><th class="num">Target Wt</th>
          <th class="num">Delta</th><th class="num">Trade GBP</th><th class="num">Est. Qty Delta</th>
          <th class="num">UK SDRT</th><th class="num">Total Cost</th>
        </tr>
      </thead>
      <tbody>{"".join(trade_rows)}</tbody>
    </table>
  </div>

  <div class="card">
    <h2>Baseline Strategy Comparison</h2>
    <table>
      <thead>
        <tr>
          <th>Strategy</th><th class="num">Exp. Return</th><th class="num">Volatility</th>
          <th class="num">Tracking Error</th><th class="num">1-Way Turnover</th>
          <th class="num">Est. Cost</th><th class="num">Max Single</th>
          <th class="num">Cash Wt</th><th>Policy</th>
        </tr>
      </thead>
      <tbody>{"".join(baseline_rows) if baseline_rows else "<tr><td colspan='9' class='muted'>Scenario suite unavailable.</td></tr>"}</tbody>
    </table>
  </div>

  <div class="card" id="scenario-section">
    <h2>Interactive Stress Scenario Comparison</h2>
    <div class="tabs" id="scenario-tabs"></div>
    <p id="scenario-desc" class="muted"></p>
    <table>
      <thead>
        <tr>
          <th>Strategy</th><th class="num">Shock Return</th><th class="num">GBP P&amp;L</th>
          <th class="num">Post-Shock NAV</th><th>Worst Contributor</th><th class="num">Worst Contrib. GBP</th>
        </tr>
      </thead>
      <tbody id="scenario-tbody"></tbody>
    </table>
  </div>

  <div class="card">
    <h2>Deterministic Evidence Claims &amp; Audit Metadata</h2>
    <table>
      <thead><tr><th>ID</th><th>Claim</th><th>Deterministic Evidence</th></tr></thead>
      <tbody>{claims_html}</tbody>
    </table>
    <p class="meta" style="margin-top:10px;">
      Proposal ID: <code>{html.escape(proposal.proposal_id)}</code> &middot;
      Input SHA-256: <code>{html.escape(proposal.input_digest_sha256[:24])}...</code> &middot;
      Narrator: <code>{html.escape(nar.provider)}</code> (validated={str(nar.validated).lower()}, fallback={str(nar.fallback_used).lower()})
    </p>
  </div>
</div>

<script>
const SUITE = {suite_json};
(function initScenarios() {{
  if (!SUITE || !SUITE.scenarios || SUITE.scenarios.length === 0) {{
    document.getElementById('scenario-tbody').innerHTML = '<tr><td colspan="6" class="muted">No scenarios available.</td></tr>';
    return;
  }}
  const tabsEl = document.getElementById('scenario-tabs');
  const descEl = document.getElementById('scenario-desc');
  const tbodyEl = document.getElementById('scenario-tbody');

  function fmtGbp(v) {{
    const num = Number(v);
    const sign = num < 0 ? '-' : (num > 0 ? '+' : '');
    return sign + '£' + Math.abs(num).toLocaleString('en-GB', {{minimumFractionDigits: 2, maximumFractionDigits: 2}});
  }}
  function renderScenario(scId) {{
    const sc = SUITE.scenarios.find(s => s.scenario_id === scId) || SUITE.scenarios[0];
    descEl.textContent = sc.description;
    Array.from(tabsEl.children).forEach(btn => btn.classList.toggle('active', btn.dataset.id === sc.scenario_id));
    const rows = SUITE.scenario_results.filter(r => r.scenario_id === sc.scenario_id);
    tbodyEl.innerHTML = rows.map(r => {{
      const pct = (Number(r.return_pct) * 100).toFixed(2) + '%';
      const pnlColor = Number(r.pnl_gbp) < 0 ? '#b91c1c' : '#166534';
      return '<tr>' +
        '<td><strong>' + r.strategy_name + '</strong></td>' +
        '<td class="num" style="color:' + pnlColor + ';font-weight:600">' + pct + '</td>' +
        '<td class="num" style="color:' + pnlColor + ';font-weight:600">' + fmtGbp(r.pnl_gbp) + '</td>' +
        '<td class="num">£' + Number(r.post_shock_nav_gbp).toLocaleString('en-GB', {{minimumFractionDigits: 2, maximumFractionDigits: 2}}) + '</td>' +
        '<td><code>' + r.worst_contributor_ticker + '</code></td>' +
        '<td class="num">' + fmtGbp(r.worst_contributor_gbp) + '</td>' +
      '</tr>';
    }}).join('');
  }}

  SUITE.scenarios.forEach((sc, idx) => {{
    const btn = document.createElement('button');
    btn.className = 'tab-btn' + (idx === 0 ? ' active' : '');
    btn.textContent = sc.name;
    btn.dataset.id = sc.scenario_id;
    btn.addEventListener('click', () => renderScenario(sc.scenario_id));
    tabsEl.appendChild(btn);
  }});
  renderScenario(SUITE.scenarios[0].scenario_id);
}})();
</script>
</body>
</html>
"""


def write_html_dashboard(
    proposal: RebalanceProposal,
    output_path: Path,
    suite: Optional[ScenarioSuiteReport] = None,
) -> Path:
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_html_dashboard(proposal, suite), encoding="utf-8")
    return out
