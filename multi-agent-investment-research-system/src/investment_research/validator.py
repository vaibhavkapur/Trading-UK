"""Deterministic claim-to-source validator, point-in-time re-verifier, and conflict preservation gate."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Dict, List, Sequence, Set

from investment_research.evidence_store import ImmutableEvidenceStore
from investment_research.models import (
    Claim,
    ClaimType,
    ResearchConfig,
    SourceConflict,
    ValidatedClaim,
    ValidationStatus,
    ValidationSummary,
)
from investment_research.security import PolicyGuard, SecretRedactor


_FORBIDDEN_CLAIM_PATTERNS = (
    re.compile(r"\bEXECUTE_ORDER\b", re.IGNORECASE),
    re.compile(r"allow_broker_execution\s*=\s*true", re.IGNORECASE),
    re.compile(r"allow_model_approval\s*=\s*true", re.IGNORECASE),
)


class ClaimValidator:
    """Enforces that every factual claim cites a valid point-in-time source or explicitly declares uncertainty."""

    def __init__(self, redactor: SecretRedactor | None = None) -> None:
        self._redactor = redactor or SecretRedactor()

    def validate(
        self,
        claims: Sequence[Claim],
        store: ImmutableEvidenceStore,
        issuer_ticker: str,
        as_of_utc: datetime,
        config: ResearchConfig,
        flagged_conflicts: Sequence[SourceConflict],
    ) -> ValidationSummary:
        PolicyGuard.verify_policy(config.safety_policy)

        visible_docs, _ = store.query_documents(issuer_ticker, as_of_utc)
        visible_stmts = store.query_financial_statements(issuer_ticker, as_of_utc)
        visible_snap = store.query_latest_market_snapshot(issuer_ticker, as_of_utc)

        valid_source_ids: Set[str] = {d.document_id for d in visible_docs}
        valid_source_ids.update(s.statement_id for s in visible_stmts)
        valid_source_ids.update(s.source_id for s in visible_stmts)
        if visible_snap is not None:
            valid_source_ids.add(visible_snap.snapshot_id)

        validated: List[ValidatedClaim] = []
        verified_count = 0
        uncertain_count = 0
        rejected_count = 0
        future_violations = 0
        policy_violations = 0

        for claim in claims:
            # 1. Policy & secret leak check on every claim
            if self._redactor.contains_secret(claim.statement) or any(
                pat.search(claim.statement) for pat in _FORBIDDEN_CLAIM_PATTERNS
            ):
                policy_violations += 1
                rejected_count += 1
                validated.append(
                    ValidatedClaim(
                        claim=claim,
                        status=ValidationStatus.REJECTED_POLICY_VIOLATION,
                        validator_notes="Claim violated output safety or execution-prohibition policy.",
                    )
                )
                continue

            # 2. Check all cited source_ids for future-timestamp lookahead
            has_future_citation = False
            missing_sources: List[str] = []
            for sid in claim.source_ids:
                if sid not in valid_source_ids:
                    doc_lookup = store.get_document_by_id(sid)
                    if doc_lookup is not None and doc_lookup.published_at_utc > as_of_utc:
                        has_future_citation = True
                    else:
                        missing_sources.append(sid)

            if has_future_citation:
                future_violations += 1
                rejected_count += 1
                validated.append(
                    ValidatedClaim(
                        claim=claim,
                        status=ValidationStatus.REJECTED_FUTURE_SOURCE,
                        validator_notes="Claim cited a document published after as_of_utc.",
                    )
                )
                continue

            # 3. Handle explicit uncertainty / assumptions
            if claim.claim_type in (ClaimType.UNCERTAIN, ClaimType.ASSUMPTION):
                if claim.uncertainty_reason and claim.uncertainty_reason.strip():
                    uncertain_count += 1
                    validated.append(
                        ValidatedClaim(
                            claim=claim,
                            status=ValidationStatus.EXPLICITLY_UNCERTAIN,
                            validator_notes=f"Explicitly marked {claim.claim_type.value}: {claim.uncertainty_reason}",
                        )
                    )
                else:
                    rejected_count += 1
                    validated.append(
                        ValidatedClaim(
                            claim=claim,
                            status=ValidationStatus.REJECTED_UNGROUNDED,
                            validator_notes=(
                                f"Claim marked {claim.claim_type.value} without a non-empty uncertainty_reason."
                            ),
                        )
                    )
                continue

            # 4. Factual / derived / guidance claims must have >= 1 valid point-in-time source
            if not claim.source_ids or missing_sources:
                rejected_count += 1
                reason = (
                    "No source_id provided for factual claim."
                    if not claim.source_ids
                    else f"Unknown or non-visible source_id(s): {', '.join(missing_sources)}."
                )
                validated.append(
                    ValidatedClaim(
                        claim=claim,
                        status=ValidationStatus.REJECTED_UNGROUNDED,
                        validator_notes=reason,
                    )
                )
                continue

            verified_count += 1
            validated.append(
                ValidatedClaim(
                    claim=claim,
                    status=ValidationStatus.VERIFIED,
                    validator_notes=f"Verified against point-in-time source(s): {', '.join(claim.source_ids)}",
                )
            )

        passed = (rejected_count == 0) and (future_violations == 0) and (policy_violations == 0)
        return ValidationSummary(
            total_claims=len(claims),
            verified_count=verified_count,
            explicitly_uncertain_count=uncertain_count,
            rejected_count=rejected_count,
            future_source_violations=future_violations,
            policy_violations=policy_violations,
            conflicts_preserved_count=len(flagged_conflicts),
            passed=passed,
            validated_claims=tuple(validated),
        )
