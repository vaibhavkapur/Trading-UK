"""Correlation-ID audit logger with deterministic IDs and secret redaction."""

from __future__ import annotations

from datetime import date
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List

from .models import AuditEvent

REDACTED_TOKENS = ("api_key", "secret", "password", "token", "authorization")


def make_correlation_id(prefix: str, trade_date: date, pair_id: str, seq: int) -> str:
    """Generate a deterministic, human-readable correlation ID for reproducible replays."""
    raw = f"{prefix}:{trade_date.isoformat()}:{pair_id}:{seq}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:10]
    return f"{prefix}-{trade_date.strftime('%Y%m%d')}-{seq:04d}-{digest}"


def _sanitize(obj: Any) -> Any:
    if isinstance(obj, dict):
        cleaned: Dict[str, Any] = {}
        for k, v in obj.items():
            if any(tok in str(k).lower() for tok in REDACTED_TOKENS):
                cleaned[k] = "[REDACTED]"
            else:
                cleaned[k] = _sanitize(v)
        return cleaned
    if isinstance(obj, (list, tuple)):
        return [_sanitize(item) for item in obj]
    return str(obj) if not isinstance(obj, (str, int, float, bool, type(None))) else obj


class AuditLogger:
    """In-memory structured audit log with optional JSONL export."""

    def __init__(self, config_version: str) -> None:
        self._config_version = config_version
        self._events: List[AuditEvent] = []
        self._seq: int = 0

    def next_correlation_id(self, prefix: str, trade_date: date, pair_id: str) -> str:
        self._seq += 1
        return make_correlation_id(prefix, trade_date, pair_id, self._seq)

    def record(
        self,
        trade_date: date,
        correlation_id: str,
        event_type: str,
        severity: str,
        pair_id: str,
        message: str,
        details: Dict[str, Any] | None = None,
    ) -> AuditEvent:
        event = AuditEvent(
            timestamp=f"{trade_date.isoformat()}T16:30:00+00:00",
            trade_date=trade_date.isoformat(),
            correlation_id=correlation_id,
            config_version=self._config_version,
            event_type=event_type,
            severity=severity,
            pair_id=pair_id,
            message=message,
            details=_sanitize(details or {}),
        )
        self._events.append(event)
        return event

    @property
    def events(self) -> List[AuditEvent]:
        return list(self._events)

    def count_by_type(self, event_type: str) -> int:
        return sum(1 for e in self._events if e.event_type == event_type)

    def export_jsonl(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as fh:
            for event in self._events:
                fh.write(json.dumps(event.to_dict(), sort_keys=True) + "\n")
