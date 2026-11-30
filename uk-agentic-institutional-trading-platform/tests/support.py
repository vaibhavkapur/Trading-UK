"""Shared helpers for integration, security, scenario and replay tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from uk_trading.config import Settings, load_settings
from uk_trading.domain.models import Approval, ApprovalDecision, OrderProposal, PolicyDecision
from uk_trading.platform import Platform

ACCOUNT = "ACC-DEMO-GBP-001"
PORTFOLIO = "PF-DEMO-001"
AZN_BUY = {"instrument_id": "EQ.AZN.XLON", "side": "BUY", "quantity": "1200"}


def make_platform(tmp_path: Path, name: str = "ukt", *, database_url: Optional[str] = None, **kwargs: Any) -> Platform:
    """A bootstrapped platform on the real offline profile with its own database file."""
    settings = load_settings(database_url=database_url or f"sqlite:///{tmp_path / (name + '.sqlite3')}")
    platform = Platform(settings, **kwargs)
    platform.bootstrap()
    return platform


def reopen(platform: Platform, **kwargs: Any) -> Platform:
    """Simulate a process restart: dispose the old platform, build a new one on the same database."""
    settings: Settings = platform.settings
    platform.close()
    restarted = Platform(settings, **kwargs)
    restarted.bootstrap()
    return restarted


def propose(p: Platform, trades: Optional[List[Dict[str, Any]]] = None, user: str = "demo.trader",
            ) -> Tuple[OrderProposal, PolicyDecision]:
    with p.db.transaction() as conn:
        correlation_id = p.runtime.new_id(conn, "corr")
        proposal, decision, _ = p.builder.build(
            conn, p.principal(user), account_id=ACCOUNT, portfolio_id=PORTFOLIO, trades=trades or [dict(AZN_BUY)],
            evidence_ids=[], rationale="test ticket", correlation_id=correlation_id)
    p.dispatcher.dispatch_pending()
    return proposal, decision


def approve_only(p: Platform, proposal: OrderProposal, user: str = "demo.approver") -> Approval:
    """Record an approval WITHOUT handing over to execution (so tests can interleave events)."""
    with p.db.transaction() as conn:
        return p.approvals.decide(conn, p.principal(user), proposal.proposal_id, decision=ApprovalDecision.APPROVE,
                                  proposal_hash=proposal.proposal_hash())


def execute(p: Platform, proposal: OrderProposal, approval: Approval, key: str = "k1", **kwargs: Any) -> Dict[str, Any]:
    return p.execution.execute(principal=p.execution_principal(ACCOUNT), proposal_id=proposal.proposal_id,
                               approval_id=approval.approval_id, nonce=approval.nonce, idempotency_key=key, **kwargs)


def approved(p: Platform, trades: Optional[List[Dict[str, Any]]] = None) -> Tuple[OrderProposal, Approval]:
    proposal, decision = propose(p, trades)
    assert decision.result.value == "PASS", decision.reason_codes
    return proposal, approve_only(p, proposal)


def state(p: Platform) -> Dict[str, Any]:
    from uk_trading.workflows.scenarios import counts

    return counts(p)


def orders_for(p: Platform, proposal: OrderProposal) -> list:
    with p.db.transaction() as conn:
        return p.oms.list(conn, proposal_id=proposal.proposal_id)
