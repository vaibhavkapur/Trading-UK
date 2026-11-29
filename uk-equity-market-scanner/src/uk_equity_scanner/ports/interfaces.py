"""Protocol interfaces for data ingestion, persistence, and audit logging."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Protocol, Sequence

from uk_equity_scanner.domain.models import (
    AlertEvent,
    FinancialStatement,
    Instrument,
    OHLCVBar,
    Quote,
    ScreeningResult,
)


class MarketDataRepository(Protocol):
    """Read-only market data and fundamentals provider."""

    def load_instruments(self) -> List[Instrument]: ...

    def load_quotes(self) -> List[Quote]: ...

    def load_ohlcv_bars(self) -> List[OHLCVBar]: ...

    def load_financial_statements(self) -> List[FinancialStatement]: ...


class ScannerStore(Protocol):
    """Persistence port for scheduled snapshots and duplicate-resistant alerts."""

    def save_snapshot(self, result: ScreeningResult) -> None: ...

    def get_snapshot(self, snapshot_id: str) -> Optional[Dict[str, Any]]: ...

    def list_snapshots(self, limit: int = 50) -> List[Dict[str, Any]]: ...

    def record_alert_if_new(self, alert: AlertEvent) -> bool:
        """Persist alert atomically if dedupe_key has not been emitted; return True if new."""
        ...

    def list_alerts(
        self,
        *,
        rule_id: Optional[str] = None,
        isin: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]: ...


class AuditLogger(Protocol):
    """Append-only structured audit trail for inputs, config versions, and outcomes."""

    def log_event(
        self,
        *,
        event_type: str,
        correlation_id: str,
        config_version: str,
        as_of: datetime,
        payload: Dict[str, Any],
    ) -> None: ...
