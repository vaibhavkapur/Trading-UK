"""Port protocols decoupling domain & application layers from storage and presentation adapters."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Protocol

from ..domain.models import TCARunReport


class TCARepositoryPort(Protocol):
    """Persistence contract for TCA runs, order results, and structured audit trails."""

    def save_run(self, report: TCARunReport) -> None:
        ...

    def record_audit_event(
        self,
        *,
        run_id: str,
        correlation_id: str,
        event_type: str,
        severity: str,
        details: Dict[str, Any],
    ) -> None:
        ...

    def list_runs(self) -> List[Dict[str, Any]]:
        ...

    def get_run_summary(self, run_id: str) -> Optional[Dict[str, Any]]:
        ...
