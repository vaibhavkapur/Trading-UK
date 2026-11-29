"""Structured correlation-ID audit logger with automatic credential redaction."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any, Dict, List, Optional
import uuid

_SECRET_PATTERNS = (
    re.compile(r"(Bearer\s+)[A-Za-z0-9._\-+/=]+", re.IGNORECASE),
    re.compile(
        r"((?:token|secret|password|api[_-]?key|authorization|cookie)\s*[:=]\s*['\"]?)([^\s'\",;}]+)",
        re.IGNORECASE,
    ),
)


def redact_secrets(text: str, extra_secrets: Optional[List[str]] = None) -> str:
    """Scrub tokens, headers, and explicit secret values before logging or returning errors."""
    redacted = text
    if extra_secrets:
        for secret in extra_secrets:
            if secret and len(secret) >= 4:
                redacted = redacted.replace(secret, "[REDACTED]")
    for pattern in _SECRET_PATTERNS:
        redacted = pattern.sub(r"\1[REDACTED]", redacted)
    return redacted


def sanitize_for_log(obj: Any, extra_secrets: Optional[List[str]] = None) -> Any:
    if isinstance(obj, str):
        return redact_secrets(obj, extra_secrets)
    if isinstance(obj, dict):
        sanitized: Dict[str, Any] = {}
        for k, v in obj.items():
            key_lower = str(k).lower()
            if any(s in key_lower for s in ("token", "secret", "password", "authorization", "api_key", "cookie")):
                sanitized[str(k)] = "[REDACTED]"
            else:
                sanitized[str(k)] = sanitize_for_log(v, extra_secrets)
        return sanitized
    if isinstance(obj, (list, tuple)):
        return [sanitize_for_log(item, extra_secrets) for item in obj]
    return obj


@dataclass(frozen=True)
class AuditEvent:
    timestamp_utc: str
    correlation_id: str
    config_version: str
    event_type: str
    outcome: str
    details: Dict[str, Any]


@dataclass
class AuditRecorder:
    """In-memory and optional JSONL audit trail with secret redaction."""

    config_version: str
    correlation_id: str = field(default_factory=lambda: f"corr-{uuid.uuid4().hex[:12]}")
    output_path: Optional[Path] = None
    _events: List[AuditEvent] = field(default_factory=list)
    _registered_secrets: List[str] = field(default_factory=list)

    def register_secret(self, secret: Optional[str]) -> None:
        if secret and secret not in self._registered_secrets:
            self._registered_secrets.append(secret)

    def record(
        self,
        event_type: str,
        outcome: str,
        details: Optional[Dict[str, Any]] = None,
        timestamp_utc: Optional[str] = None,
    ) -> AuditEvent:
        ts = timestamp_utc or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        safe_details = sanitize_for_log(details or {}, self._registered_secrets)
        event = AuditEvent(
            timestamp_utc=ts,
            correlation_id=self.correlation_id,
            config_version=self.config_version,
            event_type=event_type,
            outcome=outcome,
            details=safe_details,
        )
        self._events.append(event)
        if self.output_path is not None:
            self.output_path.parent.mkdir(parents=True, exist_ok=True)
            with self.output_path.open("a", encoding="utf-8") as fh:
                fh.write(
                    json.dumps(
                        {
                            "timestamp_utc": event.timestamp_utc,
                            "correlation_id": event.correlation_id,
                            "config_version": event.config_version,
                            "event_type": event.event_type,
                            "outcome": event.outcome,
                            "details": event.details,
                        },
                        sort_keys=True,
                    )
                    + "\n"
                )
        return event

    @property
    def events(self) -> List[AuditEvent]:
        return list(self._events)
