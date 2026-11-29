"""Structured audit trail with correlation IDs and secret redaction."""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from saxo_engine.domain.models import AuditEvent
from saxo_engine.domain.money import Clock, utc_now

SENSITIVE_KEY_TOKENS = (
    "token",
    "secret",
    "password",
    "authorization",
    "api_key",
    "client_secret",
    "bearer",
)

BEARER_PATTERN = re.compile(r"Bearer\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)


def new_correlation_id(prefix: str = "saxo") -> str:
    """Create a deterministic-format unique correlation ID."""
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def redact_secrets(value: Any) -> Any:
    """Recursively redact sensitive credential keys and bearer tokens."""
    if isinstance(value, dict):
        redacted: Dict[str, Any] = {}
        for key, item in value.items():
            lower_key = str(key).lower()
            if any(tok in lower_key for tok in SENSITIVE_KEY_TOKENS):
                redacted[key] = "[REDACTED]"
            else:
                redacted[key] = redact_secrets(item)
        return redacted
    if isinstance(value, list):
        return [redact_secrets(v) for v in value]
    if isinstance(value, tuple):
        return [redact_secrets(v) for v in value]
    if isinstance(value, str):
        return BEARER_PATTERN.sub("Bearer [REDACTED]", value)
    return value


class AuditRecorder:
    """Records inputs, config version, correlation IDs, and outcomes safely."""

    def __init__(
        self,
        *,
        config_version: str,
        clock: Clock = utc_now,
        jsonl_path: Optional[Path] = None,
    ) -> None:
        self._config_version = config_version
        self._clock = clock
        self._jsonl_path = jsonl_path
        self._events: List[AuditEvent] = []
        if self._jsonl_path is not None:
            self._jsonl_path.parent.mkdir(parents=True, exist_ok=True)

    @property
    def events(self) -> Tuple[AuditEvent, ...]:
        return tuple(self._events)

    def record(
        self,
        *,
        correlation_id: str,
        event_type: str,
        outcome: str,
        payload: Dict[str, Any],
    ) -> AuditEvent:
        safe_payload = redact_secrets(payload)
        event = AuditEvent(
            timestamp_utc=self._clock(),
            correlation_id=correlation_id,
            config_version=self._config_version,
            event_type=event_type,
            outcome=outcome,
            payload=safe_payload,
        )
        self._events.append(event)
        if self._jsonl_path is not None:
            with self._jsonl_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(event.to_dict(), sort_keys=True) + "\n")
        return event

    def write_jsonl(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as fh:
            for event in self._events:
                fh.write(json.dumps(event.to_dict(), sort_keys=True) + "\n")
