"""Protocol definitions for event ingestion, market context, persistence, and audit sinks."""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Protocol, Sequence

from surveillance_engine.domain.models import (
    CaseStatus,
    MarketSnapshot,
    ReviewerAction,
    SurveillanceCase,
)


class EventSourcePort(Protocol):
    """Provides raw order lifecycle events from fixtures, files, or streaming transports."""

    def load_events(self) -> Iterable[Dict[str, Any]]:
        ...


class MarketContextPort(Protocol):
    """Provides market context snapshots for surveillance enrichment."""

    def load_snapshots(self) -> Sequence[MarketSnapshot]:
        ...


class CaseRepositoryPort(Protocol):
    """Persists surveillance runs, cases, and human-review dispositions."""

    def save_run(self, run_record: Dict[str, Any]) -> None:
        ...

    def save_case(self, case: SurveillanceCase) -> None:
        ...

    def get_case(self, case_id: str) -> Optional[SurveillanceCase]:
        ...

    def list_cases(self, status: Optional[CaseStatus] = None) -> List[SurveillanceCase]:
        ...

    def save_reviewer_action(self, case: SurveillanceCase, action: ReviewerAction) -> None:
        ...


class AuditSinkPort(Protocol):
    """Append-only structured audit sink with correlation IDs."""

    def record(self, event_type: str, correlation_id: str, payload: Dict[str, Any]) -> None:
        ...
