"""Immutable proposals and independent, hash-bound, one-use human approvals."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy.engine import Connection

from uk_trading.config import Settings
from uk_trading.domain.errors import ApprovalExpired, ApprovalInvalid, Conflict, Forbidden, NotFound
from uk_trading.domain.hashing import canonical_json, utc_iso
from uk_trading.domain.models import Approval, ApprovalDecision, OrderProposal, Role
from uk_trading.persistence.db import execute, fetch_all, fetch_one
from uk_trading.persistence.store import Runtime, append_audit, append_event, parse_ts
from uk_trading.services.security import PROPOSAL_APPROVE, Principal

PROPOSAL_POLICY_REJECTED = "POLICY_REJECTED"
PROPOSAL_AWAITING_APPROVAL = "AWAITING_APPROVAL"
PROPOSAL_APPROVED = "APPROVED"
PROPOSAL_HUMAN_REJECTED = "HUMAN_REJECTED"
PROPOSAL_EXPIRED = "EXPIRED"
PROPOSAL_EXECUTION_ACCEPTED = "EXECUTION_ACCEPTED"
PROPOSAL_EXECUTION_DENIED = "EXECUTION_DENIED"


class ProposalRepository:
    def __init__(self, runtime: Runtime) -> None:
        self.runtime = runtime

    def save(self, conn: Connection, proposal: OrderProposal, *, workflow_id: Optional[str], status: str) -> str:
        """Persist an immutable proposal. The body is never updated afterwards."""
        proposal_hash = proposal.proposal_hash()
        execute(
            conn,
            "INSERT INTO proposals (proposal_id, proposal_hash, account_id, portfolio_id, proposer_id, workflow_id,"
            " status, correlation_id, created_at, expires_at, body) VALUES (:id, :h, :a, :p, :u, :w, :s, :c, :t, :e, :b)",
            {
                "id": proposal.proposal_id,
                "h": proposal_hash,
                "a": proposal.account_id,
                "p": proposal.portfolio_id,
                "u": proposal.proposer_id,
                "w": workflow_id,
                "s": status,
                "c": proposal.correlation_id,
                "t": utc_iso(proposal.created_at),
                "e": utc_iso(proposal.expires_at),
                "b": canonical_json(proposal),
            },
        )
        append_event(
            conn, self.runtime, event_type="ProposalCreated", aggregate_id=proposal.proposal_id,
            payload={"proposal_hash": proposal_hash, "status": status, "legs": len(proposal.legs)},
            correlation_id=proposal.correlation_id,
        )
        return proposal_hash

    def row(self, conn: Connection, proposal_id: str) -> Dict[str, Any]:
        row = fetch_one(conn, "SELECT * FROM proposals WHERE proposal_id = :id", {"id": proposal_id})
        if row is None:
            raise NotFound(f"proposal {proposal_id!r} not found")
        return row

    def load(self, conn: Connection, proposal_id: str) -> OrderProposal:
        """Load and re-verify the stored terms against the stored hash."""
        row = self.row(conn, proposal_id)
        proposal = OrderProposal.model_validate(json.loads(row["body"]))
        if proposal.proposal_hash() != row["proposal_hash"]:
            raise ApprovalInvalid(
                "stored proposal terms no longer match the recorded proposal hash",
                details={"proposal_id": proposal_id, "reason_code": "PROPOSAL_TERMS_CHANGED"},
            )
        return proposal

    def set_status(self, conn: Connection, proposal_id: str, status: str) -> None:
        execute(conn, "UPDATE proposals SET status = :s WHERE proposal_id = :id", {"s": status, "id": proposal_id})

    def list(self, conn: Connection, *, account_ids: List[str], status: Optional[str] = None) -> List[Dict[str, Any]]:
        if not account_ids:
            return []
        rows = fetch_all(conn, "SELECT * FROM proposals ORDER BY created_at, proposal_id")
        out = []
        for row in rows:
            if row["account_id"] not in account_ids:
                continue
            if status is not None and row["status"] != status:
                continue
            out.append(row)
        return out


class ApprovalService:
    def __init__(self, settings: Settings, runtime: Runtime, proposals: ProposalRepository) -> None:
        self.settings = settings
        self.runtime = runtime
        self.proposals = proposals

    def decide(
        self,
        conn: Connection,
        principal: Principal,
        proposal_id: str,
        *,
        decision: ApprovalDecision,
        proposal_hash: str,
        note: Optional[str] = None,
    ) -> Approval:
        """Record an independent human decision bound to the exact proposal hash."""
        principal.require(PROPOSAL_APPROVE)
        if not principal.is_human or principal.role != Role.APPROVER:
            raise Forbidden("only an authenticated human approver can decide a proposal")
        row = self.proposals.row(conn, proposal_id)
        principal.require_account(row["account_id"])
        correlation_id = row["correlation_id"]
        if row["proposer_id"] == principal.user_id:
            self._audit(conn, principal, proposal_id, correlation_id, "DENIED_SELF_APPROVAL", {})
            raise Forbidden("a proposer cannot approve their own proposal",
                            details={"reason_code": "SELF_APPROVAL_FORBIDDEN"})
        if row["status"] != PROPOSAL_AWAITING_APPROVAL:
            raise Conflict(f"proposal is {row['status']}, not awaiting approval",
                           details={"status": row["status"]})
        now = self.runtime.now(conn)
        if now >= parse_ts(row["expires_at"]):
            self.proposals.set_status(conn, proposal_id, PROPOSAL_EXPIRED)
            self._audit(conn, principal, proposal_id, correlation_id, "EXPIRED", {})
            raise ApprovalExpired("proposal expired before a decision was recorded",
                                  details={"proposal_id": proposal_id})
        proposal = self.proposals.load(conn, proposal_id)
        actual_hash = proposal.proposal_hash()
        if proposal_hash != actual_hash:
            self._audit(conn, principal, proposal_id, correlation_id, "DENIED_HASH_MISMATCH",
                        {"supplied_hash": proposal_hash, "actual_hash": actual_hash})
            raise ApprovalInvalid(
                "the approved terms do not match the proposal on record",
                details={"reason_code": "PROPOSAL_HASH_MISMATCH", "actual_hash": actual_hash},
            )
        approval = Approval(
            approval_id=self.runtime.new_id(conn, "apr"),
            proposal_id=proposal_id,
            proposal_hash=actual_hash,
            approver_id=principal.user_id,
            approver_role=principal.role,
            decision=decision,
            nonce=self.runtime.new_id(conn, "nonce"),
            decided_at=now,
            expires_at=min(now + timedelta(seconds=self.settings.approval_ttl_seconds), proposal.expires_at),
            note=note,
        )
        execute(
            conn,
            "INSERT INTO approvals (approval_id, proposal_id, proposal_hash, approver_id, decision, nonce,"
            " decided_at, expires_at, body) VALUES (:id, :p, :h, :u, :d, :n, :t, :e, :b)",
            {
                "id": approval.approval_id,
                "p": proposal_id,
                "h": actual_hash,
                "u": principal.user_id,
                "d": decision.value,
                "n": approval.nonce,
                "t": utc_iso(approval.decided_at),
                "e": utc_iso(approval.expires_at),
                "b": canonical_json(approval),
            },
        )
        approved = decision == ApprovalDecision.APPROVE
        self.proposals.set_status(conn, proposal_id, PROPOSAL_APPROVED if approved else PROPOSAL_HUMAN_REJECTED)
        append_event(
            conn, self.runtime, event_type="ProposalApproved" if approved else "ProposalRejectedByApprover",
            aggregate_id=proposal_id,
            payload={"approval_id": approval.approval_id, "approver_id": principal.user_id,
                     "proposal_hash": actual_hash},
            correlation_id=correlation_id,
        )
        self._audit(conn, principal, proposal_id, correlation_id, decision.value,
                    {"approval_id": approval.approval_id, "proposal_hash": actual_hash, "note": note,
                     "expires_at": utc_iso(approval.expires_at)})
        return approval

    def _audit(self, conn: Connection, principal: Principal, proposal_id: str, correlation_id: str,
               outcome: str, payload: Dict[str, Any]) -> None:
        append_audit(
            conn, self.runtime, actor=principal.user_id, actor_role=principal.role.value,
            action="proposal.approval", object_type="proposal", object_id=proposal_id, outcome=outcome,
            correlation_id=correlation_id, payload=payload,
        )

    def get(self, conn: Connection, approval_id: str) -> Dict[str, Any]:
        row = fetch_one(conn, "SELECT * FROM approvals WHERE approval_id = :id", {"id": approval_id})
        if row is None:
            raise NotFound(f"approval {approval_id!r} not found")
        return row

    def for_proposal(self, conn: Connection, proposal_id: str) -> Optional[Dict[str, Any]]:
        return fetch_one(conn, "SELECT * FROM approvals WHERE proposal_id = :id", {"id": proposal_id})

    def verify_and_consume(
        self,
        conn: Connection,
        proposal: OrderProposal,
        *,
        approval_id: str,
        nonce: str,
        command_id: str,
    ) -> Approval:
        """Final approval check at the execution boundary; consumes the nonce.

        Raises unless the approval is an APPROVE for exactly these terms, is
        unexpired, carries the supplied one-use nonce and has not been consumed.
        """
        row = self.get(conn, approval_id)
        approval = Approval.model_validate(json.loads(row["body"]))
        if row["proposal_id"] != proposal.proposal_id:
            raise ApprovalInvalid("approval belongs to a different proposal",
                                  details={"reason_code": "APPROVAL_PROPOSAL_MISMATCH"})
        if approval.decision != ApprovalDecision.APPROVE:
            raise ApprovalInvalid("proposal was not approved", details={"reason_code": "NOT_APPROVED"})
        if approval.proposal_hash != proposal.proposal_hash() or row["proposal_hash"] != approval.proposal_hash:
            raise ApprovalInvalid("approval does not cover the current proposal terms",
                                  details={"reason_code": "PROPOSAL_HASH_MISMATCH"})
        if approval.approver_id == proposal.proposer_id:
            raise ApprovalInvalid("approval is not independent of the proposer",
                                  details={"reason_code": "SELF_APPROVAL_FORBIDDEN"})
        if nonce != approval.nonce:
            raise ApprovalInvalid("approval nonce does not match", details={"reason_code": "NONCE_MISMATCH"})
        if self.runtime.now(conn) >= approval.expires_at:
            raise ApprovalExpired("approval has expired; a fresh approval is required",
                                  details={"approval_id": approval_id})
        consumed = execute(
            conn,
            "UPDATE approvals SET consumed_at = :t, consumed_by_command = :c"
            " WHERE approval_id = :id AND consumed_at IS NULL",
            {"t": utc_iso(self.runtime.now(conn)), "c": command_id, "id": approval_id},
        )
        if consumed != 1:
            raise ApprovalInvalid("approval nonce has already been used",
                                  details={"reason_code": "APPROVAL_REPLAYED",
                                           "consumed_by_command": row["consumed_by_command"]})
        return approval
