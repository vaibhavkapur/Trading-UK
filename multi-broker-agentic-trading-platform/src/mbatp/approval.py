"""Trusted human approval service with role separation, proposal hash binding, and expiry."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from datetime import timedelta
from typing import Dict, Optional, Tuple

from mbatp.audit import AuditTrail
from mbatp.clock import Clock, format_utc, parse_utc
from mbatp.models import (
    ApprovalRecord,
    PaperOrderIntent,
    PlatformConfig,
    PolicyDecision,
    PrincipalRole,
    TradingMode,
    compute_proposal_hash,
)


class ApprovalSecurityError(PermissionError):
    """Raised when an approval violates role separation, signature, binding, or expiry rules."""


class ApprovalService:
    """Issues and verifies cryptographically signed, time-bound human approvals.

    Signing secret is held strictly out-of-band in memory (never in prompts, fixtures,
    logs, or Git).
    """

    def __init__(
        self,
        *,
        config: PlatformConfig,
        clock: Clock,
        audit: AuditTrail,
        signing_secret: Optional[bytes] = None,
    ) -> None:
        self._config = config
        self._clock = clock
        self._audit = audit
        self._secret = signing_secret if signing_secret is not None else secrets.token_bytes(32)
        self._pending: Dict[str, Tuple[PaperOrderIntent, PolicyDecision]] = {}
        self._records: Dict[str, ApprovalRecord] = {}
        self._seq = 0

    def register_for_approval(
        self, intent: PaperOrderIntent, policy_decision: PolicyDecision
    ) -> str:
        if not policy_decision.allowed:
            raise ApprovalSecurityError(
                f"Cannot register intent {intent.intent_id} for approval: policy check did not pass"
            )
        if policy_decision.proposal_hash != intent.proposal_hash():
            raise ApprovalSecurityError(
                "Policy decision proposal_hash does not match intent canonical hash"
            )
        self._pending[intent.intent_id] = (intent, policy_decision)
        self._audit.append(
            correlation_id=intent.correlation_id,
            event_type="APPROVAL_QUEUED",
            actor="approval_service",
            payload={
                "intent_id": intent.intent_id,
                "proposal_hash": intent.proposal_hash(),
                "expires_utc": intent.expires_utc,
                "broker_id": intent.broker_id,
                "account_id": intent.account_id,
                "instrument": intent.instrument,
                "side": intent.side.value,
                "quantity": str(intent.quantity),
            },
        )
        return intent.intent_id

    def list_pending(self) -> Dict[str, PaperOrderIntent]:
        return {k: v[0] for k, v in self._pending.items()}

    def get_record(self, intent_id: str) -> Optional[ApprovalRecord]:
        return self._records.get(intent_id)

    def _compute_signature(
        self,
        *,
        approval_id: str,
        intent_id: str,
        proposal_hash: str,
        correlation_id: str,
        broker_id: str,
        account_id: str,
        instrument: str,
        side: str,
        quantity: str,
        limit_price: str,
        mode: str,
        approved: bool,
        approver_id: str,
        approver_role: str,
        decided_utc: str,
        expires_utc: str,
    ) -> str:
        msg = json.dumps(
            {
                "approval_id": approval_id,
                "intent_id": intent_id,
                "proposal_hash": proposal_hash,
                "correlation_id": correlation_id,
                "broker_id": broker_id,
                "account_id": account_id,
                "instrument": instrument,
                "side": side,
                "quantity": quantity,
                "limit_price": limit_price,
                "mode": mode,
                "approved": approved,
                "approver_id": approver_id,
                "approver_role": approver_role,
                "decided_utc": decided_utc,
                "expires_utc": expires_utc,
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode("utf-8")
        return hmac.new(self._secret, msg, hashlib.sha256).hexdigest()

    def decide(
        self,
        *,
        intent_id: str,
        approved: bool,
        approver_id: str,
        approver_role: PrincipalRole,
        reason: str,
        expected_proposal_hash: Optional[str] = None,
        ttl_seconds: Optional[int] = None,
    ) -> ApprovalRecord:
        if intent_id not in self._pending:
            raise ApprovalSecurityError(f"Intent {intent_id!r} is not queued for human approval")
        intent, _policy = self._pending[intent_id]

        # 1. Role separation & no model-controlled approval
        if approver_role.value in self._config.forbidden_approver_roles:
            self._audit.append(
                correlation_id=intent.correlation_id,
                event_type="APPROVAL_BLOCKED_FORBIDDEN_ROLE",
                actor=approver_id,
                payload={"intent_id": intent_id, "approver_role": approver_role.value},
            )
            raise ApprovalSecurityError(
                f"Role {approver_role.value!r} is strictly forbidden from approving orders "
                "(no model-controlled approval)"
            )

        if approver_role.value not in self._config.allowed_approver_roles:
            raise ApprovalSecurityError(
                f"Role {approver_role.value!r} is not in allowed_approver_roles "
                f"{self._config.allowed_approver_roles}"
            )

        if self._config.require_distinct_approver and approver_id == intent.proposer_id:
            self._audit.append(
                correlation_id=intent.correlation_id,
                event_type="APPROVAL_BLOCKED_SELF_APPROVAL",
                actor=approver_id,
                payload={"intent_id": intent_id, "proposer_id": intent.proposer_id},
            )
            raise ApprovalSecurityError(
                f"Role separation violation: proposer {intent.proposer_id!r} cannot approve own intent"
            )

        # 2. Enforce paper/demo mode only
        if intent.mode == TradingMode.LIVE:
            raise ApprovalSecurityError("Cannot approve LIVE order intent")

        # 3. Proposal hash match if explicitly supplied by UI/API client
        actual_hash = compute_proposal_hash(intent)
        if expected_proposal_hash is not None and expected_proposal_hash != actual_hash:
            raise ApprovalSecurityError(
                f"Proposal hash mismatch: supplied {expected_proposal_hash!r}, actual {actual_hash!r}"
            )

        # 4. Proposal must not already be expired
        now = self._clock.now()
        if now > parse_utc(intent.expires_utc):
            raise ApprovalSecurityError(
                f"Proposal {intent_id!r} expired at {intent.expires_utc}; cannot approve"
            )

        effective_ttl = ttl_seconds if ttl_seconds is not None else self._config.approval_ttl_seconds
        approval_expiry = min(parse_utc(intent.expires_utc), now + timedelta(seconds=effective_ttl))
        decided_utc = format_utc(now)
        expires_utc = format_utc(approval_expiry)

        self._seq += 1
        approval_id = f"APR-{self._seq:05d}"
        sig = self._compute_signature(
            approval_id=approval_id,
            intent_id=intent.intent_id,
            proposal_hash=actual_hash,
            correlation_id=intent.correlation_id,
            broker_id=intent.broker_id,
            account_id=intent.account_id,
            instrument=intent.instrument,
            side=intent.side.value,
            quantity=str(intent.quantity.normalize()),
            limit_price=str(intent.limit_price),
            mode=intent.mode.value,
            approved=approved,
            approver_id=approver_id,
            approver_role=approver_role.value,
            decided_utc=decided_utc,
            expires_utc=expires_utc,
        )

        record = ApprovalRecord(
            approval_id=approval_id,
            intent_id=intent.intent_id,
            proposal_hash=actual_hash,
            correlation_id=intent.correlation_id,
            broker_id=intent.broker_id,
            account_id=intent.account_id,
            instrument=intent.instrument,
            side=intent.side,
            quantity=intent.quantity,
            limit_price=intent.limit_price,
            mode=intent.mode,
            approved=approved,
            approver_id=approver_id,
            approver_role=approver_role,
            decided_utc=decided_utc,
            expires_utc=expires_utc,
            reason=reason,
            signature=sig,
        )
        self._records[intent.intent_id] = record
        del self._pending[intent.intent_id]

        self._audit.append(
            correlation_id=intent.correlation_id,
            event_type="APPROVAL_GRANTED" if approved else "APPROVAL_REJECTED",
            actor=approver_id,
            payload=record.to_dict(),
        )
        return record

    def verify(self, intent: PaperOrderIntent, record: ApprovalRecord) -> Tuple[bool, str]:
        """Verify cryptographic signature, role separation, exact field binding, and expiry."""
        if not record.approved:
            return False, f"Approval {record.approval_id} was rejected by {record.approver_id}"

        if record.approver_role.value in self._config.forbidden_approver_roles:
            return False, f"Forbidden approver role: {record.approver_role.value}"

        if record.approver_role.value not in self._config.allowed_approver_roles:
            return False, f"Unrecognized approver role: {record.approver_role.value}"

        if self._config.require_distinct_approver and record.approver_id == intent.proposer_id:
            return False, "Self-approval detected during verification"

        if intent.mode == TradingMode.LIVE or record.mode == TradingMode.LIVE:
            return False, "LIVE mode is forbidden"

        recomputed_hash = compute_proposal_hash(intent)
        if record.proposal_hash != recomputed_hash:
            return False, (
                f"Proposal hash mismatch (tampered intent): "
                f"approved={record.proposal_hash[:12]}.. vs current={recomputed_hash[:12]}.."
            )

        # Explicit exact-field binding check (defense-in-depth beyond hash)
        if (
            record.intent_id != intent.intent_id
            or record.broker_id != intent.broker_id
            or record.account_id != intent.account_id
            or record.instrument != intent.instrument
            or record.side != intent.side
            or record.quantity != intent.quantity
            or record.limit_price != intent.limit_price
            or record.mode != intent.mode
        ):
            return False, "Exact order field binding mismatch between approval and intent"

        expected_sig = self._compute_signature(
            approval_id=record.approval_id,
            intent_id=record.intent_id,
            proposal_hash=record.proposal_hash,
            correlation_id=record.correlation_id,
            broker_id=record.broker_id,
            account_id=record.account_id,
            instrument=record.instrument,
            side=record.side.value,
            quantity=str(record.quantity.normalize()),
            limit_price=str(record.limit_price),
            mode=record.mode.value,
            approved=record.approved,
            approver_id=record.approver_id,
            approver_role=record.approver_role.value,
            decided_utc=record.decided_utc,
            expires_utc=record.expires_utc,
        )
        if not hmac.compare_digest(expected_sig, record.signature):
            return False, "Invalid approval cryptographic signature"

        now = self._clock.now()
        if now > parse_utc(record.expires_utc):
            return False, f"Approval {record.approval_id} expired at {record.expires_utc}"

        return True, "Approval verified"
