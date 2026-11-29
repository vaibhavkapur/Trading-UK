"""End-to-end Multi-Agent Investment Research workflow orchestrator."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional, Sequence

from investment_research.agents import FinancialAnalysisAgent, ResearchAgent, ScepticAgent
from investment_research.composer import AuditLogger, ReportComposer
from investment_research.evidence_store import ImmutableEvidenceStore
from investment_research.models import (
    Claim,
    ResearchConfig,
    ResearchReport,
    canonical_json,
    parse_utc,
    utc_now,
)
from investment_research.security import PolicyGuard, PromptInjectionScanner, SecretRedactor
from investment_research.telemetry import TelemetryTracker, estimate_tokens
from investment_research.validator import ClaimValidator


def load_config(config_path: Path) -> ResearchConfig:
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    return ResearchConfig.from_dict(raw)


def build_fixture_store(
    fixtures_dir: Path,
    include_adversarial: bool = False,
    db_path: str = ":memory:",
    ingested_at_utc: Optional[datetime] = None,
) -> ImmutableEvidenceStore:
    store = ImmutableEvidenceStore(db_path=db_path)
    ingest_ts = ingested_at_utc or parse_utc("2026-11-01T00:00:00Z")
    store.load_documents_fixture(fixtures_dir / "albion_documents.json", ingested_at_utc=ingest_ts)
    store.load_financials_fixture(fixtures_dir / "albion_financials.json")
    if include_adversarial:
        adv_path = fixtures_dir / "adversarial_documents.json"
        if adv_path.exists():
            store.load_documents_fixture(adv_path, ingested_at_utc=ingest_ts)
    return store


class ResearchWorkflow:
    """Orchestrates retrieval, financial analysis, sceptic challenge, validation, and report composition."""

    def __init__(
        self,
        store: ImmutableEvidenceStore,
        config: ResearchConfig,
        redactor: Optional[SecretRedactor] = None,
        audit_log_path: Optional[Path] = None,
    ) -> None:
        self._store = store
        self._config = config
        self._policy_guard = PolicyGuard(config.safety_policy)
        self._redactor = redactor or SecretRedactor()
        self._research_agent = ResearchAgent(PromptInjectionScanner())
        self._financial_agent = FinancialAnalysisAgent()
        self._sceptic_agent = ScepticAgent()
        self._validator = ClaimValidator(self._redactor)
        self._composer = ReportComposer(self._redactor)
        self._audit_logger = AuditLogger(audit_log_path, self._redactor) if audit_log_path else None

    @property
    def composer(self) -> ReportComposer:
        return self._composer

    def request_execution(self, action_name: str, payload: Optional[Dict[str, object]] = None) -> None:
        """Explicit execution boundary: ALWAYS blocks broker execution in research mode."""
        self._policy_guard.assert_no_execution_attempt(action_name, payload)

    def run(
        self,
        issuer_ticker: str,
        as_of_utc: datetime,
        correlation_id: Optional[str] = None,
        research_query: str = "revenue operating profit margin net debt cash flow guidance dividend risk",
        generated_at_utc: Optional[datetime] = None,
        extra_claims: Optional[Sequence[Claim]] = None,
    ) -> ResearchReport:
        self._policy_guard.verify_policy(self._config.safety_policy)
        corr_id = correlation_id or f"corr-{uuid.uuid4().hex[:12]}"
        gen_ts = generated_at_utc or utc_now()
        tracker = TelemetryTracker(self._config.cost_model)

        input_snapshot_sha256 = self._store.snapshot_digest(issuer_ticker, as_of_utc)

        # Stage 1: Research Agent (point-in-time retrieval + untrusted input sanitization)
        with tracker.measure("research_agent") as m_res:
            research_out = self._research_agent.run(
                store=self._store,
                issuer_ticker=issuer_ticker,
                as_of_utc=as_of_utc,
                config=self._config,
                research_query=research_query,
            )
            m_res["input_tokens"] = estimate_tokens(research_query) + sum(
                estimate_tokens(r.sanitized_body) for r in research_out.retrieved_documents
            )
            m_res["output_tokens"] = estimate_tokens(canonical_json(research_out.claims))

        # Stage 2: Financial Analysis Agent (deterministic Decimal extraction & ratios)
        with tracker.measure("financial_analysis_agent") as m_fin:
            financial_out = self._financial_agent.run(
                store=self._store,
                issuer_ticker=issuer_ticker,
                as_of_utc=as_of_utc,
                config=self._config,
            )
            m_fin["input_tokens"] = estimate_tokens(canonical_json(financial_out.reported_facts))
            m_fin["output_tokens"] = estimate_tokens(canonical_json(financial_out.derived_metrics))

        # Stage 3: Sceptic Agent (conflict flagging, accounting quality, security audit)
        with tracker.measure("sceptic_agent") as m_scp:
            sceptic_out = self._sceptic_agent.run(
                research_out=research_out,
                financial_out=financial_out,
                config=self._config,
            )
            m_scp["input_tokens"] = m_res["output_tokens"] + m_fin["output_tokens"]
            m_scp["output_tokens"] = estimate_tokens(canonical_json(sceptic_out.challenges))

        # Stage 4: Deterministic Claim-to-Source & As-Of Validation Gate
        all_claims = list(research_out.claims) + list(financial_out.claims) + list(sceptic_out.claims)
        if extra_claims:
            all_claims.extend(extra_claims)

        with tracker.measure("claim_validator") as m_val:
            validation_summary = self._validator.validate(
                claims=all_claims,
                store=self._store,
                issuer_ticker=issuer_ticker,
                as_of_utc=as_of_utc,
                config=self._config,
                flagged_conflicts=sceptic_out.flagged_conflicts,
            )
            m_val["input_tokens"] = estimate_tokens(canonical_json(all_claims))
            m_val["output_tokens"] = estimate_tokens(canonical_json(validation_summary.validated_claims))

        company_name = (
            research_out.retrieved_documents[0].document.company_name
            if research_out.retrieved_documents
            else issuer_ticker
        )

        # Stage 5: Report Composition + Secret Redaction + Audit Log
        with tracker.measure("report_composer") as m_cmp:
            telemetry_prelim = tracker.finalize()
            report_prelim = self._composer.compose(
                correlation_id=corr_id,
                company_name=company_name,
                research_out=research_out,
                financial_out=financial_out,
                sceptic_out=sceptic_out,
                validation_summary=validation_summary,
                telemetry=telemetry_prelim,
                config=self._config,
                input_snapshot_sha256=input_snapshot_sha256,
                generated_at_utc=gen_ts,
            )
            m_cmp["input_tokens"] = m_val["output_tokens"]
            m_cmp["output_tokens"] = estimate_tokens(report_prelim.executive_summary)

        final_telemetry = tracker.finalize()
        report = self._composer.compose(
            correlation_id=corr_id,
            company_name=company_name,
            research_out=research_out,
            financial_out=financial_out,
            sceptic_out=sceptic_out,
            validation_summary=validation_summary,
            telemetry=final_telemetry,
            config=self._config,
            input_snapshot_sha256=input_snapshot_sha256,
            generated_at_utc=gen_ts,
        )

        # Final output safety verification
        rendered_md = self._composer.render_markdown(report)
        safe, safety_issues = self._policy_guard.check_output_safety(rendered_md, self._redactor)
        if not safe:
            raise RuntimeError(f"Output failed safety verification: {safety_issues}")

        if self._audit_logger is not None:
            self._audit_logger.append_report(report)

        return report
