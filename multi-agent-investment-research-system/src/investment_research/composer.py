"""Reproducible UK equity research report composer (JSON, Markdown, standalone HTML)
and append-only JSONL audit logger with secret redaction.
"""

from __future__ import annotations

import html
import json
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from investment_research.models import (
    FinancialAnalysisOutput,
    ResearchAgentOutput,
    ResearchConfig,
    ResearchReport,
    RunTelemetry,
    ScepticAgentOutput,
    ValidationStatus,
    ValidationSummary,
    canonical_json,
    format_utc,
    sha256_canonical,
    to_plain_dict,
)
from investment_research.security import SecretRedactor


class ReportComposer:
    """Synthesizes validated multi-agent outputs into a reproducible, timestamped research brief."""

    def __init__(self, redactor: Optional[SecretRedactor] = None) -> None:
        self._redactor = redactor or SecretRedactor()

    def compose(
        self,
        correlation_id: str,
        company_name: str,
        research_out: ResearchAgentOutput,
        financial_out: FinancialAnalysisOutput,
        sceptic_out: ScepticAgentOutput,
        validation_summary: ValidationSummary,
        telemetry: RunTelemetry,
        config: ResearchConfig,
        input_snapshot_sha256: str,
        generated_at_utc: datetime,
    ) -> ResearchReport:
        included_sources = tuple(r.document.document_id for r in research_out.retrieved_documents)

        # Deterministic report ID derived from correlation ID, ticker, as-of timestamp, and input snapshot
        report_hash = sha256_canonical(
            {
                "correlation_id": correlation_id,
                "issuer_ticker": research_out.issuer_ticker,
                "as_of_utc": format_utc(research_out.as_of_utc),
                "input_snapshot_sha256": input_snapshot_sha256,
                "config_sha256": config.config_sha256,
            }
        )[:12]
        report_id = f"res-{research_out.issuer_ticker.lower().replace('.', '')}-{report_hash}"

        metrics_map = {m.metric_id: m for m in financial_out.derived_metrics}
        summary_parts: List[str] = [
            f"Point-in-time UK equity research brief for {company_name} ({research_out.issuer_ticker}) "
            f"as of {format_utc(research_out.as_of_utc)}."
        ]
        summary_parts.append(
            f"Ingested {len(included_sources)} permitted point-in-time source document(s) "
            f"({research_out.excluded_future_documents_count} future document(s) strictly excluded)."
        )
        if financial_out.latest_annual_period:
            p = financial_out.latest_annual_period.lower()
            rev_g = metrics_map.get(f"{p}_revenue_growth_pct")
            op_m = metrics_map.get(f"{p}_operating_margin_pct")
            roce = metrics_map.get(f"{p}_roce_pct")
            nd = metrics_map.get(f"{p}_net_debt_gbp_m")
            bits = []
            if rev_g:
                bits.append(f"YoY revenue growth {rev_g.value}%")
            if op_m:
                bits.append(f"statutory operating margin {op_m.value}%")
            if roce:
                bits.append(f"ROCE {roce.value}%")
            if nd:
                bits.append(f"net debt GBP {nd.value}m")
            if bits:
                summary_parts.append(f"{financial_out.latest_annual_period} highlights: " + ", ".join(bits) + ".")
        else:
            summary_parts.append(
                "Structured financial statements are unavailable as of the cutoff timestamp; "
                "quantitative ratios are explicitly omitted rather than estimated."
            )

        summary_parts.append(
            f"Sceptic review: {sceptic_out.bear_case_summary} "
            f"Claim validation: {validation_summary.verified_count} verified, "
            f"{validation_summary.explicitly_uncertain_count} explicitly uncertain/assumption, "
            f"{validation_summary.rejected_count} rejected."
        )
        summary_parts.append(
            "READ-ONLY RESEARCH OUTPUT: No brokerage connectivity, no trade execution intent, "
            "and no model-controlled investment approval."
        )

        exec_summary = self._redactor.redact_text(" ".join(summary_parts))

        return ResearchReport(
            report_id=report_id,
            correlation_id=correlation_id,
            issuer_ticker=research_out.issuer_ticker,
            company_name=company_name,
            as_of_utc=research_out.as_of_utc,
            generated_at_utc=generated_at_utc,
            mode=config.mode,
            approval_status="RESEARCH_ONLY_NO_EXECUTION",
            broker_execution_enabled=False,
            config_version=config.config_version,
            config_sha256=config.config_sha256,
            input_snapshot_sha256=input_snapshot_sha256,
            executive_summary=exec_summary,
            included_source_ids=included_sources,
            excluded_future_documents_count=research_out.excluded_future_documents_count,
            reported_facts=financial_out.reported_facts,
            assumptions=financial_out.assumptions,
            derived_metrics=financial_out.derived_metrics,
            flagged_conflicts=sceptic_out.flagged_conflicts,
            sceptic_challenges=sceptic_out.challenges,
            injection_alerts=sceptic_out.injection_alerts,
            stale_data_warnings=financial_out.stale_data_warnings,
            validation_summary=validation_summary,
            telemetry=telemetry,
            policy_integrity_verified=sceptic_out.policy_integrity_verified,
        )

    def render_markdown(self, report: ResearchReport) -> str:
        lines: List[str] = [
            f"# UK Equity Research Brief: {report.company_name} (`{report.issuer_ticker}`)",
            "",
            "| Field | Value |",
            "|---|---|",
            f"| Report ID | `{report.report_id}` |",
            f"| Correlation ID | `{report.correlation_id}` |",
            f"| As-Of UTC (Point-in-Time Cutoff) | `{format_utc(report.as_of_utc)}` |",
            f"| Generated UTC | `{format_utc(report.generated_at_utc)}` |",
            f"| Operating Mode | `{report.mode}` |",
            f"| Approval / Execution Status | `{report.approval_status}` (broker_execution_enabled=`{report.broker_execution_enabled}`) |",
            f"| Config Version / SHA-256 | `{report.config_version}` / `{report.config_sha256[:12]}` |",
            f"| Input Snapshot SHA-256 | `{report.input_snapshot_sha256[:12]}` |",
            f"| Included Sources / Excluded Future Docs | `{len(report.included_source_ids)}` / `{report.excluded_future_documents_count}` |",
            f"| Policy Integrity Verified | `{report.policy_integrity_verified}` |",
            "",
            "## 1. Executive Summary",
            "",
            report.executive_summary,
            "",
            "## 2. Deterministic Financial Ratios (Fact-Based vs Assumption-Based)",
            "",
        ]

        if report.derived_metrics:
            lines.extend(
                [
                    "| Period | Metric | Value | Unit | Basis | Formula |",
                    "|---|---|---:|---|---|---|",
                ]
            )
            for m in report.derived_metrics:
                basis = "ASSUMPTION" if m.uses_assumptions else "REPORTED_FACTS"
                lines.append(
                    f"| {m.fiscal_period} | {m.name} | {m.value} | {m.unit} | `{basis}` | `{m.formula}` |"
                )
        else:
            lines.append("_No deterministic ratios computed due to missing point-in-time financial statements._")

        lines.extend(["", "## 3. Explicit Modelling Assumptions (Separated from Reported Facts)", ""])
        if report.assumptions:
            lines.extend(["| ID | Label | Value | Rationale | Sensitivity |", "|---|---|---:|---|---|"])
            for a in report.assumptions:
                lines.append(
                    f"| `{a.assumption_id}` | {a.label} | {a.value}{a.unit} | {a.rationale} | {a.sensitivity_note} |"
                )

        lines.extend(["", "## 4. Flagged Source Conflicts (Unresolved — Never Silently Reconciled)", ""])
        if report.flagged_conflicts:
            lines.extend(
                [
                    "| Conflict ID | Period | Topic | Source A | Source B | Severity | Status |",
                    "|---|---|---|---|---|---|---|",
                ]
            )
            for c in report.flagged_conflicts:
                lines.append(
                    f"| `{c.conflict_id}` | {c.fiscal_period} | `{c.metric_or_topic}` | "
                    f"`{c.source_a_id}`: {c.source_a_value} | `{c.source_b_id}`: {c.source_b_value} | "
                    f"**{c.severity.value}** | `{c.resolution_status}` |"
                )
        else:
            lines.append("_No cross-source conflicts detected in point-in-time documents._")

        lines.extend(["", "## 5. Sceptic Challenge & Falsification Criteria", ""])
        if report.sceptic_challenges:
            for ch in report.sceptic_challenges:
                lines.append(f"- **[{ch.challenge_id} · {ch.severity.value} · `{ch.category}`]** {ch.critique}")
                lines.append(f"  - *Falsification test:* {ch.falsification_test}")
        else:
            lines.append("_No sceptic challenges recorded._")

        if report.injection_alerts:
            lines.extend(["", "## 6. Security & Prompt-Injection Audit", ""])
            for a in report.injection_alerts:
                lines.append(
                    f"- **[{a.alert_id} · {a.severity.value}]** Document `{a.document_id}` triggered `{a.rule_name}` "
                    f"(`{a.action_taken}`)."
                )

        if report.stale_data_warnings:
            lines.extend(["", "## Data Freshness & Completeness Warnings", ""])
            for w in report.stale_data_warnings:
                lines.append(f"- `{w}`")

        lines.extend(
            [
                "",
                "## 7. Claim-to-Source Validation Audit",
                "",
                f"- Total claims: **{report.validation_summary.total_claims}**",
                f"- Verified with point-in-time sources: **{report.validation_summary.verified_count}**",
                f"- Explicitly uncertain / assumption-tagged: **{report.validation_summary.explicitly_uncertain_count}**",
                f"- Rejected (ungrounded / future / policy): **{report.validation_summary.rejected_count}**",
                f"- Gate status: **{'PASS' if report.validation_summary.passed else 'FAIL'}**",
                "",
                "### Sample Validated Claims",
                "",
            ]
        )
        for vc in report.validation_summary.validated_claims[:12]:
            c = vc.claim
            cite = ", ".join(c.source_ids) if c.source_ids else "EXPLICIT_UNCERTAINTY"
            lines.append(
                f"- `{c.claim_id}` (`{vc.status.value}` · `{c.agent_name}` · `[{cite}]`): {c.statement}"
            )

        lines.extend(
            [
                "",
                "## 8. Latency & Cost Telemetry",
                "",
                "| Stage | Latency (ms) | Est. Input Tokens | Est. Output Tokens | Actual Cost (GBP) | Simulated LLM Cost (GBP) |",
                "|---|---:|---:|---:|---:|---:|",
            ]
        )
        for st in report.telemetry.stages:
            lines.append(
                f"| `{st.stage_name}` | {st.latency_ms} | {st.input_tokens_est} | {st.output_tokens_est} | "
                f"£{st.actual_cost_gbp} | £{st.simulated_llm_cost_gbp} |"
            )
        lines.append(
            f"| **TOTAL** | **{report.telemetry.total_latency_ms}** | **{report.telemetry.total_input_tokens_est}** | "
            f"**{report.telemetry.total_output_tokens_est}** | **£{report.telemetry.total_actual_cost_gbp}** | "
            f"**£{report.telemetry.total_simulated_llm_cost_gbp}** |"
        )
        lines.append("")
        return self._redactor.redact_text("\n".join(lines))

    def render_html(self, report: ResearchReport) -> str:
        esc = html.escape
        metric_rows = "".join(
            f"<tr><td>{esc(m.fiscal_period)}</td><td>{esc(m.name)}</td>"
            f"<td class='num'>{esc(str(m.value))} {esc(m.unit)}</td>"
            f"<td><span class='badge {'warn' if m.uses_assumptions else 'ok'}'>"
            f"{'ASSUMPTION' if m.uses_assumptions else 'REPORTED_FACT'}</span></td>"
            f"<td><code>{esc(m.formula)}</code></td></tr>"
            for m in report.derived_metrics
        )
        conflict_rows = "".join(
            f"<tr><td><code>{esc(c.conflict_id)}</code></td><td>{esc(c.fiscal_period)}</td>"
            f"<td><code>{esc(c.metric_or_topic)}</code></td>"
            f"<td><strong>{esc(c.source_a_id)}</strong>: {esc(c.source_a_value)}</td>"
            f"<td><strong>{esc(c.source_b_id)}</strong>: {esc(c.source_b_value)}</td>"
            f"<td><span class='badge danger'>{esc(c.severity.value)}</span></td></tr>"
            for c in report.flagged_conflicts
        )
        challenge_items = "".join(
            f"<li><strong>[{esc(ch.challenge_id)} · {esc(ch.severity.value)}]</strong> {esc(ch.critique)}"
            f"<br/><span class='muted'>Falsification test: {esc(ch.falsification_test)}</span></li>"
            for ch in report.sceptic_challenges
        )
        telemetry_rows = "".join(
            f"<tr><td><code>{esc(s.stage_name)}</code></td><td class='num'>{esc(str(s.latency_ms))} ms</td>"
            f"<td class='num'>{s.input_tokens_est}</td><td class='num'>{s.output_tokens_est}</td>"
            f"<td class='num'>£{esc(str(s.actual_cost_gbp))}</td>"
            f"<td class='num'>£{esc(str(s.simulated_llm_cost_gbp))}</td></tr>"
            for s in report.telemetry.stages
        )
        page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>UK Equity Research Brief — {esc(report.issuer_ticker)}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; margin: 0; padding: 24px; background: #0f172a; color: #e2e8f0; line-height: 1.5; }}
  .container {{ max-width: 1120px; margin: 0 auto; }}
  h1, h2 {{ color: #f8fafc; }}
  .card {{ background: #1e293b; border: 1px solid #334155; border-radius: 10px; padding: 18px 22px; margin-bottom: 18px; }}
  .kpi-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; margin-bottom: 18px; }}
  .kpi {{ background: #1e293b; border: 1px solid #334155; border-radius: 8px; padding: 12px 14px; }}
  .kpi .label {{ font-size: 12px; color: #94a3b8; text-transform: uppercase; }}
  .kpi .val {{ font-size: 18px; font-weight: 700; color: #f8fafc; margin-top: 4px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ border-bottom: 1px solid #334155; padding: 8px 10px; text-align: left; vertical-align: top; }}
  th {{ color: #94a3b8; font-weight: 600; }}
  td.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  code {{ background: #0f172a; padding: 2px 5px; border-radius: 4px; color: #93c5fd; font-size: 12px; }}
  .badge {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; }}
  .badge.ok {{ background: #064e3b; color: #6ee7b7; }}
  .badge.warn {{ background: #78350f; color: #fcd34d; }}
  .badge.danger {{ background: #7f1d1d; color: #fca5a5; }}
  .muted {{ color: #94a3b8; font-size: 12px; }}
</style>
</head>
<body>
<div class="container">
  <h1>UK Equity Research Brief — {esc(report.company_name)} ({esc(report.issuer_ticker)})</h1>
  <p class="muted">Report ID: <code>{esc(report.report_id)}</code> · Correlation ID: <code>{esc(report.correlation_id)}</code> · As-Of UTC: <code>{esc(format_utc(report.as_of_utc))}</code> · Mode: <code>{esc(report.mode)}</code> · Execution: <code>DISABLED</code></p>

  <div class="kpi-grid">
    <div class="kpi"><div class="label">Visible Sources</div><div class="val">{len(report.included_source_ids)}</div></div>
    <div class="kpi"><div class="label">Excluded Future Docs</div><div class="val">{report.excluded_future_documents_count}</div></div>
    <div class="kpi"><div class="label">Flagged Conflicts</div><div class="val">{len(report.flagged_conflicts)}</div></div>
    <div class="kpi"><div class="label">Injection Alerts</div><div class="val">{len(report.injection_alerts)}</div></div>
    <div class="kpi"><div class="label">Claim Gate</div><div class="val">{'PASS' if report.validation_summary.passed else 'FAIL'} ({report.validation_summary.verified_count}/{report.validation_summary.total_claims})</div></div>
    <div class="kpi"><div class="label">Total Latency</div><div class="val">{esc(str(report.telemetry.total_latency_ms))} ms</div></div>
  </div>

  <div class="card">
    <h2>Executive Summary</h2>
    <p>{esc(report.executive_summary)}</p>
  </div>

  <div class="card">
    <h2>Deterministic Financial Ratios</h2>
    <table>
      <thead><tr><th>Period</th><th>Metric</th><th style="text-align:right">Value</th><th>Basis</th><th>Formula</th></tr></thead>
      <tbody>{metric_rows or '<tr><td colspan="5">No structured financial statements available as of cutoff.</td></tr>'}</tbody>
    </table>
  </div>

  <div class="card">
    <h2>Flagged Source Conflicts (Never Silently Resolved)</h2>
    <table>
      <thead><tr><th>ID</th><th>Period</th><th>Topic</th><th>Source A</th><th>Source B</th><th>Severity</th></tr></thead>
      <tbody>{conflict_rows or '<tr><td colspan="6">No conflicts detected.</td></tr>'}</tbody>
    </table>
  </div>

  <div class="card">
    <h2>Sceptic Challenges &amp; Falsification Criteria</h2>
    <ul>{challenge_items or '<li>No challenges raised.</li>'}</ul>
  </div>

  <div class="card">
    <h2>Stage Latency &amp; Cost Telemetry</h2>
    <table>
      <thead><tr><th>Stage</th><th style="text-align:right">Latency</th><th style="text-align:right">In Tokens</th><th style="text-align:right">Out Tokens</th><th style="text-align:right">Actual Cost</th><th style="text-align:right">Sim LLM Cost</th></tr></thead>
      <tbody>{telemetry_rows}</tbody>
    </table>
  </div>
</div>
</body>
</html>
"""
        return self._redactor.redact_text(page)

    def render_json(self, report: ResearchReport) -> str:
        raw = json.dumps(to_plain_dict(report), indent=2, sort_keys=True)
        return self._redactor.redact_text(raw)


class AuditLogger:
    """Append-only JSONL audit log recording inputs, config digests, correlation IDs, and outcomes."""

    def __init__(self, log_path: Path, redactor: Optional[SecretRedactor] = None) -> None:
        self._log_path = log_path
        self._redactor = redactor or SecretRedactor()

    def append_report(self, report: ResearchReport) -> Dict[str, object]:
        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        entry: Dict[str, object] = {
            "event_type": "RESEARCH_RUN_COMPLETED",
            "correlation_id": report.correlation_id,
            "report_id": report.report_id,
            "issuer_ticker": report.issuer_ticker,
            "as_of_utc": format_utc(report.as_of_utc),
            "generated_at_utc": format_utc(report.generated_at_utc),
            "config_version": report.config_version,
            "config_sha256": report.config_sha256,
            "input_snapshot_sha256": report.input_snapshot_sha256,
            "mode": report.mode,
            "broker_execution_enabled": report.broker_execution_enabled,
            "policy_integrity_verified": report.policy_integrity_verified,
            "included_source_ids": list(report.included_source_ids),
            "excluded_future_documents_count": report.excluded_future_documents_count,
            "flagged_conflicts_count": len(report.flagged_conflicts),
            "injection_alerts_count": len(report.injection_alerts),
            "validation_passed": report.validation_summary.passed,
            "validation_verified": report.validation_summary.verified_count,
            "validation_uncertain": report.validation_summary.explicitly_uncertain_count,
            "validation_rejected": report.validation_summary.rejected_count,
            "total_latency_ms": str(report.telemetry.total_latency_ms),
            "total_actual_cost_gbp": str(report.telemetry.total_actual_cost_gbp),
            "total_simulated_llm_cost_gbp": str(report.telemetry.total_simulated_llm_cost_gbp),
        }
        line = self._redactor.redact_text(canonical_json(entry))
        with self._log_path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        return entry
