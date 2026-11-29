"""Deterministic evidence retrieval for compliance case summarization and reviewer triage."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Tuple

from compliance_agent.domain.models import AuditRecord, EvaluationResult, FcaTheme, PolicyRule, RuleOutcome
from compliance_agent.domain.policy_dsl import PolicyCatalogue
from compliance_agent.storage.base import ComplianceStore


@dataclass(frozen=True)
class RetrievedEvidenceBundle:
    """Read-only evidence bundle assembled for case summarization and human review."""

    case_id: str
    correlation_id: str
    matched_rules: Tuple[PolicyRule, ...]
    mapped_themes: Tuple[FcaTheme, ...]
    missing_evidence_items: Tuple[str, ...]
    related_audit_records: Tuple[AuditRecord, ...]
    evidence_snapshot: Dict[str, Any]


class EvidenceRetriever:
    """Retrieves versioned policy definitions, FCA theme references, and related audit context."""

    def __init__(self, catalogue: PolicyCatalogue, store: ComplianceStore) -> None:
        self._catalogue = catalogue
        self._store = store

    def retrieve_for_evaluation(self, result: EvaluationResult) -> RetrievedEvidenceBundle:
        triggered_rule_ids = [
            r.rule_id for r in result.rule_results if r.outcome != RuleOutcome.PASS
        ]
        matched_rules: List[PolicyRule] = []
        for rule_id in triggered_rule_ids:
            try:
                matched_rules.append(self._catalogue.get_rule(rule_id))
            except KeyError:
                continue

        mapped_themes: List[FcaTheme] = []
        seen_themes = set()
        for theme_id in result.fca_themes:
            if theme_id in seen_themes:
                continue
            theme = self._catalogue.get_theme(theme_id)
            if theme is not None:
                seen_themes.add(theme_id)
                mapped_themes.append(theme)

        missing_items: List[str] = []
        for r in result.rule_results:
            if r.outcome == RuleOutcome.PASS:
                continue
            if r.rule_id == "RULE-EVID-001":
                missing_fields = r.evidence.get("missing_fields", [])
                if missing_fields:
                    missing_items.append(f"Missing order fields: {', '.join(missing_fields)}")
                for issue in r.evidence.get("issues", []):
                    if "unavailable" in issue.lower() or "missing" in issue.lower():
                        missing_items.append(issue)
            elif r.rule_id == "RULE-GOV-001":
                if r.evidence.get("registered") is False:
                    missing_items.append("Strategy missing from approved governance registry")
                if not r.evidence.get("test_signoff_ref") and r.outcome == RuleOutcome.REVIEW:
                    missing_items.append("Missing strategy QA test sign-off reference")
                if r.evidence.get("approval_status") == "PENDING_EVIDENCE":
                    missing_items.append("Strategy approval status is PENDING_EVIDENCE")
            elif r.rule_id == "RULE-DATA-001":
                if r.evidence.get("quote_present") is False:
                    missing_items.append("Missing reference market data quote")
                elif "age_seconds" in r.evidence:
                    missing_items.append(
                        f"Fresh market quote required (current age {r.evidence['age_seconds']}s exceeds limit)"
                    )
            elif r.rule_id == "RULE-REC-001":
                missing_items.append("Reconciliation token required before retrying duplicate client_order_id")

        related_audit = tuple(
            self._store.list_audit_records(case_id=result.case_id)
        )

        return RetrievedEvidenceBundle(
            case_id=result.case_id,
            correlation_id=result.correlation_id,
            matched_rules=tuple(matched_rules),
            mapped_themes=tuple(mapped_themes),
            missing_evidence_items=tuple(dict.fromkeys(missing_items)),
            related_audit_records=related_audit,
            evidence_snapshot=dict(result.evidence_snapshot),
        )
