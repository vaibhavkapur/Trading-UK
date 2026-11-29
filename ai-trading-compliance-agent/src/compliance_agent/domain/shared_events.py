"""Optional Project 27 compatible shared control event schema and parser."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List

from compliance_agent.domain.models import parse_utc_timestamp


ALLOWED_SHARED_EVENT_TYPES = {
    "GLOBAL_HALT_ACTIVATED",
    "GLOBAL_HALT_CLEARED",
    "STRATEGY_HALT_ACTIVATED",
    "STRATEGY_HALT_CLEARED",
}


@dataclass(frozen=True)
class SharedControlEvent:
    """Shared control event contract interoperable with Project 27."""

    event_id: str
    correlation_id: str
    event_type: str
    scope: str
    triggered_by: str
    reason: str
    policy_version: str
    timestamp_utc: str

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SharedControlEvent":
        event_type = str(data.get("event_type", "")).upper()
        if event_type not in ALLOWED_SHARED_EVENT_TYPES:
            raise ValueError(f"Unsupported shared control event_type: {event_type!r}")
        ts = str(data.get("timestamp_utc", ""))
        if parse_utc_timestamp(ts) is None:
            raise ValueError(f"Invalid UTC timestamp on shared control event: {ts!r}")
        return cls(
            event_id=str(data["event_id"]),
            correlation_id=str(data["correlation_id"]),
            event_type=event_type,
            scope=str(data["scope"]),
            triggered_by=str(data["triggered_by"]),
            reason=str(data["reason"]),
            policy_version=str(data.get("policy_version", "")),
            timestamp_utc=ts,
        )


def load_shared_control_events(path: Path) -> List[SharedControlEvent]:
    """Load shared control events from a local fixture JSON file."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    return [SharedControlEvent.from_dict(item) for item in raw.get("events", [])]
