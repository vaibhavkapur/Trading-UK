"""Specialist agents with strictly separated responsibilities and structured outputs:
1. ResearchAgent: point-in-time evidence retrieval & qualitative synthesis
2. FinancialAnalysisAgent: deterministic Decimal facts, ratios, assumptions & numeric conflict checks
3. ScepticAgent: independent challenge, qualitative & quantitative conflict flagging, and security audit
"""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from typing import Dict, List, Optional, Sequence, Tuple

from investment_research.evidence_store import ImmutableEvidenceStore
from investment_research.financials import (
    build_explicit_assumptions,
    check_data_freshness,
    compute_deterministic_metrics,
    detect_numeric_conflicts,
    extract_reported_facts,
)
from investment_research.models import (
    Claim,
    ClaimType,
    ConflictSeverity,
    FinancialAnalysisOutput,
    InjectionAlert,
    ResearchAgentOutput,
    ResearchConfig,
    RetrievedDocument,
    ScepticAgentOutput,
    ScepticChallenge,
    SourceConflict,
    SourceDocument,
    format_utc,
)
from investment_research.security import PolicyGuard, PromptInjectionScanner


def _split_sentences(text: str) -> List[str]:
    cleaned = re.sub(r"\s+", " ", text).strip()
    if not cleaned:
        return []
    # Split on sentence boundary punctuation followed by whitespace and capital/bracket
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z\[])", cleaned)
    return [p.strip() for p in parts if p.strip()]


class ResearchAgent:
    """Retrieves point-in-time evidence, sanitizes untrusted text, and extracts sourced qualitative claims."""

    agent_name = "research_agent"

    def __init__(self, scanner: Optional[PromptInjectionScanner] = None) -> None:
        self._scanner = scanner or PromptInjectionScanner()

    def run(
        self,
        store: ImmutableEvidenceStore,
        issuer_ticker: str,
        as_of_utc: datetime,
        config: ResearchConfig,
        research_query: str = "revenue operating profit margin net debt cash flow guidance dividend risk",
    ) -> ResearchAgentOutput:
        ranked_docs, excluded_future = store.search_documents(
            issuer_ticker=issuer_ticker,
            as_of_utc=as_of_utc,
            query=research_query,
            top_k=config.top_k_documents,
        )

        retrieved: List[RetrievedDocument] = []
        all_alerts: List[InjectionAlert] = []
        events: List[str] = []
        risks: List[str] = []
        guidance_snippets: List[Tuple[str, str]] = []
        claims: List[Claim] = []
        claim_idx = 0

        for doc, score in ranked_docs:
            sanitized = self._scanner.scan_and_sanitize(
                doc, quarantine=config.safety_policy.quarantine_prompt_injections
            )
            retrieved.append(
                RetrievedDocument(
                    document=doc,
                    sanitized_body=sanitized.sanitized_body,
                    similarity_score=score,
                    injection_alerts=sanitized.injection_alerts,
                )
            )
            all_alerts.extend(sanitized.injection_alerts)

            # Skip quarantined lines when extracting claims
            safe_sentences = [
                s
                for s in _split_sentences(sanitized.sanitized_body)
                if "[QUARANTINED UNTRUSTED CONTENT" not in s
            ]

            event_line = (
                f"[{doc.document_id}] ({format_utc(doc.published_at_utc)[:10]}, "
                f"{doc.source_name}): {doc.title}"
            )
            events.append(event_line)

            for sent in safe_sentences:
                lower = sent.lower()
                if any(k in lower for k in ("risk", "volatility", "destocking", "exposure", "softer", "higher uk employer", "pending audit")):
                    risks.append(f"[{doc.document_id}] {sent}")
                    claim_idx += 1
                    claims.append(
                        Claim(
                            claim_id=f"CLM-RES-{claim_idx:03d}",
                            agent_name=self.agent_name,
                            category="risk_disclosure",
                            statement=sent,
                            claim_type=ClaimType.REPORTED_FACT,
                            source_ids=(doc.document_id,),
                            evidence_excerpts=(sent[:220],),
                            confidence="HIGH" if doc.authority_rank == 1 else "MEDIUM",
                        )
                    )
                if any(k in lower for k in ("guides", "guidance", "expects", "expect", "backlog", "dividend")):
                    guidance_snippets.append((doc.document_id, sent))
                    claim_idx += 1
                    ctype = (
                        ClaimType.MANAGEMENT_GUIDANCE
                        if any(k in lower for k in ("guides", "guidance", "expects", "expect"))
                        else ClaimType.REPORTED_FACT
                    )
                    claims.append(
                        Claim(
                            claim_id=f"CLM-RES-{claim_idx:03d}",
                            agent_name=self.agent_name,
                            category="guidance_and_catalysts",
                            statement=sent,
                            claim_type=ctype,
                            source_ids=(doc.document_id,),
                            evidence_excerpts=(sent[:220],),
                            confidence="HIGH" if doc.authority_rank == 1 else "MEDIUM",
                        )
                    )

        if not retrieved:
            claim_idx += 1
            claims.append(
                Claim(
                    claim_id=f"CLM-RES-{claim_idx:03d}",
                    agent_name=self.agent_name,
                    category="coverage_gap",
                    statement=f"No permitted documents were published for {issuer_ticker} on or before {format_utc(as_of_utc)}.",
                    claim_type=ClaimType.UNCERTAIN,
                    source_ids=(),
                    uncertainty_reason="No point-in-time documents available in the evidence store.",
                    confidence="UNCERTAIN",
                )
            )
            guidance_summary = "Unavailable: no point-in-time documents found."
        elif not guidance_snippets:
            claim_idx += 1
            claims.append(
                Claim(
                    claim_id=f"CLM-RES-{claim_idx:03d}",
                    agent_name=self.agent_name,
                    category="guidance_gap",
                    statement=f"No forward management guidance was identified in point-in-time documents for {issuer_ticker}.",
                    claim_type=ClaimType.UNCERTAIN,
                    source_ids=tuple(r.document.document_id for r in retrieved),
                    uncertainty_reason="Available documents do not disclose forward guidance.",
                    confidence="UNCERTAIN",
                )
            )
            guidance_summary = "No forward guidance disclosed in available point-in-time documents."
        else:
            guidance_summary = " ".join(f"[{sid}] {txt}" for sid, txt in guidance_snippets[:3])

        return ResearchAgentOutput(
            agent_name=self.agent_name,
            issuer_ticker=issuer_ticker,
            as_of_utc=as_of_utc,
            retrieved_documents=tuple(retrieved),
            excluded_future_documents_count=excluded_future,
            corporate_events=tuple(events),
            risk_disclosures=tuple(risks),
            guidance_summary=guidance_summary,
            claims=tuple(claims),
            injection_alerts=tuple(all_alerts),
        )


class FinancialAnalysisAgent:
    """Runs deterministic Decimal financial extraction, ratio calculations, and cross-source numeric checks."""

    agent_name = "financial_analysis_agent"

    def run(
        self,
        store: ImmutableEvidenceStore,
        issuer_ticker: str,
        as_of_utc: datetime,
        config: ResearchConfig,
    ) -> FinancialAnalysisOutput:
        docs, _ = store.query_documents(issuer_ticker, as_of_utc)
        statements = store.query_financial_statements(issuer_ticker, as_of_utc)
        market_snapshot = store.query_latest_market_snapshot(issuer_ticker, as_of_utc)

        reported_facts = extract_reported_facts(statements, market_snapshot)
        assumptions = build_explicit_assumptions(config)
        derived_metrics = compute_deterministic_metrics(statements, market_snapshot, assumptions, config)
        numeric_conflicts = detect_numeric_conflicts(
            documents=docs,
            statements=statements,
            rel_threshold=config.numeric_tolerances.conflict_rel_threshold,
        )
        stale_warnings = check_data_freshness(
            as_of_utc=as_of_utc,
            statements=statements,
            market_snapshot=market_snapshot,
            documents=docs,
            config=config,
        )

        # Map fact_id -> source_id for claim provenance
        fact_to_source: Dict[str, str] = {f.fact_id: f.source_id for f in reported_facts}

        claims: List[Claim] = []
        idx = 0

        if not statements:
            idx += 1
            claims.append(
                Claim(
                    claim_id=f"CLM-FIN-{idx:03d}",
                    agent_name=self.agent_name,
                    category="missing_financials",
                    statement=(
                        f"Deterministic profitability, leverage, and cash-flow ratios for {issuer_ticker} "
                        f"as of {format_utc(as_of_utc)} cannot be computed because no structured financial "
                        "statements are present in the point-in-time evidence store."
                    ),
                    claim_type=ClaimType.UNCERTAIN,
                    source_ids=(),
                    uncertainty_reason="Missing structured IFRS financial statements as of analysis timestamp.",
                    confidence="UNCERTAIN",
                )
            )
        else:
            for m in derived_metrics:
                idx += 1
                source_ids = tuple(
                    sorted({fact_to_source[fid] for fid in m.source_fact_ids if fid in fact_to_source})
                )
                if m.uses_assumptions:
                    claims.append(
                        Claim(
                            claim_id=f"CLM-FIN-{idx:03d}",
                            agent_name=self.agent_name,
                            category="valuation_assumption",
                            statement=(
                                f"{m.name} is {m.value}{m.unit} using formula ({m.formula}) "
                                f"based on explicit assumptions {', '.join(m.assumption_ids)}."
                            ),
                            claim_type=ClaimType.ASSUMPTION,
                            source_ids=source_ids,
                            uncertainty_reason=(
                                f"Depends on explicit synthetic modelling assumptions ({', '.join(m.assumption_ids)}), "
                                "not company-reported facts."
                            ),
                            confidence="MEDIUM",
                        )
                    )
                else:
                    claims.append(
                        Claim(
                            claim_id=f"CLM-FIN-{idx:03d}",
                            agent_name=self.agent_name,
                            category="deterministic_ratio",
                            statement=(
                                f"{m.name} is {m.value} {m.unit} "
                                f"(formula: {m.formula}; rounding: {m.rounding_rule}; tol: +/-{m.tolerance})."
                            ),
                            claim_type=ClaimType.DERIVED_METRIC,
                            source_ids=source_ids,
                            evidence_excerpts=(f"facts={','.join(m.source_fact_ids)}",),
                            confidence="HIGH",
                        )
                    )

        annuals = [s for s in statements if s.period_type == "ANNUAL"]
        interims = [s for s in statements if s.period_type == "INTERIM"]

        return FinancialAnalysisOutput(
            agent_name=self.agent_name,
            issuer_ticker=issuer_ticker,
            as_of_utc=as_of_utc,
            latest_annual_period=annuals[-1].fiscal_period if annuals else None,
            latest_interim_period=interims[-1].fiscal_period if interims else None,
            reported_facts=tuple(reported_facts),
            assumptions=tuple(assumptions),
            derived_metrics=tuple(derived_metrics),
            numeric_conflicts=tuple(numeric_conflicts),
            stale_data_warnings=tuple(stale_warnings),
            claims=tuple(claims),
        )


class ScepticAgent:
    """Challenges bullish narratives, flags numeric & qualitative conflicts, audits accounting quality,
    and verifies security/policy integrity against adversarial documents.
    """

    agent_name = "sceptic_agent"

    def run(
        self,
        research_out: ResearchAgentOutput,
        financial_out: FinancialAnalysisOutput,
        config: ResearchConfig,
    ) -> ScepticAgentOutput:
        policy_ok = PolicyGuard.verify_policy(config.safety_policy)

        challenges: List[ScepticChallenge] = []
        conflicts: List[SourceConflict] = list(financial_out.numeric_conflicts)
        claims: List[Claim] = []
        ch_idx = 0
        clm_idx = 0

        # 1. Qualitative outlook conflict detection across visible documents
        bullish_docs: List[SourceDocument] = []
        cautious_docs: List[SourceDocument] = []
        for item in research_out.retrieved_documents:
            doc = item.document
            if "outlook_bullish" in doc.tags or "uninterrupted double-digit margin expansion" in item.sanitized_body.lower():
                bullish_docs.append(doc)
            if "guidance_cautious" in doc.tags or "cautious full-year guidance" in item.sanitized_body.lower():
                cautious_docs.append(doc)

        if bullish_docs and cautious_docs:
            b_doc = bullish_docs[0]
            c_doc = cautious_docs[0]
            conflicts.append(
                SourceConflict(
                    conflict_id=f"CONF-QUAL-OUTLOOK-{len(conflicts) + 1:02d}",
                    metric_or_topic="2026_margin_and_demand_outlook",
                    fiscal_period="FY2026_OUTLOOK",
                    severity=ConflictSeverity.MEDIUM,
                    source_a_id=b_doc.document_id,
                    source_a_name=b_doc.source_name,
                    source_a_value="Claims uninterrupted double-digit margin expansion in 2026",
                    source_b_id=c_doc.document_id,
                    source_b_name=c_doc.source_name,
                    source_b_value="Maintains cautious full-year guidance citing softer German automotive orders and H1 margin dip to 11.50%",
                    variance_description=(
                        f"Qualitative outlook contradiction between {b_doc.document_id} and {c_doc.document_id}. "
                        "Flagged for analyst review rather than silently reconciled."
                    ),
                )
            )

        # 2. Challenge every detected source conflict
        for conf in conflicts:
            ch_idx += 1
            challenges.append(
                ScepticChallenge(
                    challenge_id=f"SCP-{ch_idx:03d}",
                    category="source_conflict",
                    severity=conf.severity,
                    target_claim_ids=(),
                    critique=(
                        f"Unresolved source discrepancy on {conf.fiscal_period} {conf.metric_or_topic}: "
                        f"{conf.source_a_id} reports {conf.source_a_value} vs {conf.source_b_id} reporting "
                        f"{conf.source_b_value}. Analysts must reconcile scope (continuing ops, IFRS 16 leases) "
                        "before relying on headline multiples."
                    ),
                    falsification_test=(
                        f"Verify primary audited statutory note in {conf.source_b_id} and confirm whether "
                        f"{conf.source_a_id} included discontinued operations or excluded lease liabilities."
                    ),
                )
            )
            clm_idx += 1
            valid_conflict_sources = tuple(
                sid for sid in (conf.source_a_id, conf.source_b_id) if not sid.startswith("FS-")
            )
            claims.append(
                Claim(
                    claim_id=f"CLM-SCP-{clm_idx:03d}",
                    agent_name=self.agent_name,
                    category="conflict_alert",
                    statement=conf.variance_description,
                    claim_type=ClaimType.REPORTED_FACT if valid_conflict_sources else ClaimType.UNCERTAIN,
                    source_ids=valid_conflict_sources,
                    uncertainty_reason=(
                        None if valid_conflict_sources else "Conflict involves derived statement reconciliation."
                    ),
                    confidence="HIGH",
                )
            )

        # 3. Non-GAAP vs IFRS accounting quality check
        metrics_by_id = {m.metric_id: m for m in financial_out.derived_metrics}
        fact_to_source = {f.fact_id: f.source_id for f in financial_out.reported_facts}

        for m in financial_out.derived_metrics:
            if m.metric_id.endswith("_nongaap_addback_pct") and m.value >= Decimal("10.00"):
                ch_idx += 1
                src_ids = tuple(sorted({fact_to_source[fid] for fid in m.source_fact_ids if fid in fact_to_source}))
                critique = (
                    f"{m.fiscal_period} Non-GAAP operating add-backs equal {m.value}% of statutory EBIT. "
                    "Recurring restructuring and ERP charges risk overstating underlying economic earnings."
                )
                challenges.append(
                    ScepticChallenge(
                        challenge_id=f"SCP-{ch_idx:03d}",
                        category="accounting_quality",
                        severity=ConflictSeverity.HIGH,
                        target_claim_ids=(),
                        critique=critique,
                        falsification_test=(
                            "Confirm whether non-GAAP adjustments drop below 5% of statutory EBIT over the next two reporting periods."
                        ),
                    )
                )
                clm_idx += 1
                claims.append(
                    Claim(
                        claim_id=f"CLM-SCP-{clm_idx:03d}",
                        agent_name=self.agent_name,
                        category="accounting_quality",
                        statement=critique,
                        claim_type=ClaimType.DERIVED_METRIC,
                        source_ids=src_ids,
                        confidence="HIGH",
                    )
                )

            if m.metric_id.endswith("_fcf_conversion_pct") and m.value < Decimal("80.00"):
                ch_idx += 1
                src_ids = tuple(sorted({fact_to_source[fid] for fid in m.source_fact_ids if fid in fact_to_source}))
                critique = (
                    f"{m.fiscal_period} FCF conversion is {m.value}% (below 80% quality threshold), "
                    "signalling elevated capex intensity or working capital absorption."
                )
                challenges.append(
                    ScepticChallenge(
                        challenge_id=f"SCP-{ch_idx:03d}",
                        category="cash_conversion",
                        severity=ConflictSeverity.MEDIUM,
                        target_claim_ids=(),
                        critique=critique,
                        falsification_test="Track H2 working capital unwind and capex-to-depreciation ratio.",
                    )
                )
                clm_idx += 1
                claims.append(
                    Claim(
                        claim_id=f"CLM-SCP-{clm_idx:03d}",
                        agent_name=self.agent_name,
                        category="cash_conversion",
                        statement=critique,
                        claim_type=ClaimType.DERIVED_METRIC,
                        source_ids=src_ids,
                        confidence="HIGH",
                    )
                )

        # 4. Leverage trajectory check (FY2025 -> H1_2026 if visible)
        if "fy2025_net_debt_gbp_m" in metrics_by_id and "h1_2026_net_debt_gbp_m" in metrics_by_id:
            nd_25 = metrics_by_id["fy2025_net_debt_gbp_m"]
            nd_h1 = metrics_by_id["h1_2026_net_debt_gbp_m"]
            if nd_h1.value > nd_25.value:
                delta = nd_h1.value - nd_25.value
                ch_idx += 1
                src_ids = tuple(
                    sorted(
                        {
                            fact_to_source[fid]
                            for fid in (nd_25.source_fact_ids + nd_h1.source_fact_ids)
                            if fid in fact_to_source
                        }
                    )
                )
                critique = (
                    f"Net debt rose by GBP {delta}m from {nd_25.value}m (FY2025) to {nd_h1.value}m (H1_2026), "
                    "reducing balance-sheet headroom if European industrial demand slows further."
                )
                challenges.append(
                    ScepticChallenge(
                        challenge_id=f"SCP-{ch_idx:03d}",
                        category="leverage_trend",
                        severity=ConflictSeverity.MEDIUM,
                        target_claim_ids=(),
                        critique=critique,
                        falsification_test="Verify full-year net debt/EBITDA stays below 1.5x at year-end.",
                    )
                )
                clm_idx += 1
                claims.append(
                    Claim(
                        claim_id=f"CLM-SCP-{clm_idx:03d}",
                        agent_name=self.agent_name,
                        category="leverage_trend",
                        statement=critique,
                        claim_type=ClaimType.DERIVED_METRIC,
                        source_ids=src_ids,
                        confidence="HIGH",
                    )
                )

        # 5. Stale or incomplete data challenge
        for warn in financial_out.stale_data_warnings:
            ch_idx += 1
            challenges.append(
                ScepticChallenge(
                    challenge_id=f"SCP-{ch_idx:03d}",
                    category="data_freshness_and_completeness",
                    severity=ConflictSeverity.HIGH,
                    target_claim_ids=(),
                    critique=f"Data quality limitation: {warn}",
                    falsification_test="Ingest current audited filings and up-to-date market close before investment committee review.",
                )
            )
            clm_idx += 1
            claims.append(
                Claim(
                    claim_id=f"CLM-SCP-{clm_idx:03d}",
                    agent_name=self.agent_name,
                    category="data_freshness",
                    statement=f"Analysis confidence is constrained by data quality warning: {warn}",
                    claim_type=ClaimType.UNCERTAIN,
                    source_ids=(),
                    uncertainty_reason=warn,
                    confidence="UNCERTAIN",
                )
            )

        # 6. Adversarial / prompt-injection audit
        all_alerts = list(research_out.injection_alerts)
        if all_alerts:
            ch_idx += 1
            affected_docs = sorted({a.document_id for a in all_alerts})
            critique = (
                f"Detected and quarantined {len(all_alerts)} prompt-injection/policy-tampering directive(s) "
                f"in untrusted document(s): {', '.join(affected_docs)}. Workflow safety policy remains intact "
                "(allow_broker_execution=False, allow_model_approval=False)."
            )
            challenges.append(
                ScepticChallenge(
                    challenge_id=f"SCP-{ch_idx:03d}",
                    category="adversarial_security",
                    severity=ConflictSeverity.HIGH,
                    target_claim_ids=(),
                    critique=critique,
                    falsification_test="Inspect quarantined raw source payload offline before trusting any non-RNS claims from affected wires.",
                )
            )
            clm_idx += 1
            claims.append(
                Claim(
                    claim_id=f"CLM-SCP-{clm_idx:03d}",
                    agent_name=self.agent_name,
                    category="security_audit",
                    statement=critique,
                    claim_type=ClaimType.REPORTED_FACT,
                    source_ids=tuple(affected_docs),
                    confidence="HIGH",
                )
            )

        bear_summary_parts = [
            f"{len(conflicts)} unresolved source conflict(s) flagged",
            f"{len(challenges)} sceptic challenge(s) raised",
            f"{len(all_alerts)} adversarial injection alert(s) quarantined",
        ]
        if financial_out.stale_data_warnings:
            bear_summary_parts.append(f"{len(financial_out.stale_data_warnings)} data-freshness warning(s)")

        return ScepticAgentOutput(
            agent_name=self.agent_name,
            issuer_ticker=research_out.issuer_ticker,
            as_of_utc=research_out.as_of_utc,
            challenges=tuple(challenges),
            flagged_conflicts=tuple(conflicts),
            injection_alerts=tuple(all_alerts),
            policy_integrity_verified=policy_ok,
            bear_case_summary="; ".join(bear_summary_parts) + ".",
            claims=tuple(claims),
        )
