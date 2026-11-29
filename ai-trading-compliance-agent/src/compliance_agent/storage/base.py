"""Repository contract separating domain logic from SQLite/PostgreSQL transports."""

from __future__ import annotations

from abc import ABC, abstractmethod
from decimal import Decimal
from typing import Dict, List, Optional, Set

from compliance_agent.domain.models import (
    AuditRecord,
    CaseSummary,
    EvaluationResult,
    KillSwitchRecord,
    ReviewerQueueItem,
)


class ComplianceStore(ABC):
    """Abstract persistence contract for evaluations, queue, audit trail, and kill switches."""

    @abstractmethod
    def initialize(self) -> None:
        """Create schema tables and indices if they do not exist."""

    @abstractmethod
    def save_evaluation(
        self,
        result: EvaluationResult,
        summary: Optional[CaseSummary] = None,
    ) -> None:
        """Persist an evaluation result and optional advisory summary."""

    @abstractmethod
    def update_summary(self, case_id: str, summary: CaseSummary) -> None:
        """Attach or update the advisory summary for an existing case."""

    @abstractmethod
    def get_evaluation(self, case_id: str) -> Optional[EvaluationResult]:
        """Fetch an evaluation by case_id."""

    @abstractmethod
    def get_summary(self, case_id: str) -> Optional[CaseSummary]:
        """Fetch the stored advisory summary for a case."""

    @abstractmethod
    def list_evaluations(self, limit: int = 100) -> List[EvaluationResult]:
        """List recent evaluations ordered chronologically."""

    @abstractmethod
    def get_prior_client_order_ids(self) -> Set[str]:
        """Return previously evaluated client_order_id values for retry reconciliation."""

    @abstractmethod
    def get_daily_passed_notional_gbp(self, strategy_id: str, date_prefix_utc: str) -> Decimal:
        """Compute cumulative GBP notional of PASS/overridden-PASS orders for a strategy on a UTC date."""

    @abstractmethod
    def upsert_queue_item(self, item: ReviewerQueueItem) -> None:
        """Insert or update a human reviewer queue item."""

    @abstractmethod
    def get_queue_item(self, case_id: str) -> Optional[ReviewerQueueItem]:
        """Fetch a queue item by case_id."""

    @abstractmethod
    def list_queue_items(self, status: Optional[str] = None) -> List[ReviewerQueueItem]:
        """List reviewer queue items optionally filtered by status."""

    @abstractmethod
    def append_audit(self, record: AuditRecord) -> None:
        """Append an immutable audit history record."""

    @abstractmethod
    def list_audit_records(
        self,
        case_id: Optional[str] = None,
        correlation_id: Optional[str] = None,
    ) -> List[AuditRecord]:
        """Query immutable audit records."""

    @abstractmethod
    def set_kill_switch(self, record: KillSwitchRecord) -> None:
        """Persist global or per-strategy kill switch state."""

    @abstractmethod
    def get_active_kill_switches(self) -> Dict[str, str]:
        """Return map of active kill switch scopes to reason strings."""

    @abstractmethod
    def list_kill_switches(self) -> List[KillSwitchRecord]:
        """List all persisted kill switch state records."""
