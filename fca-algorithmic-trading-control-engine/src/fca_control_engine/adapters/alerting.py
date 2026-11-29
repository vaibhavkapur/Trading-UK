from __future__ import annotations

import json
from pathlib import Path
import threading
from typing import List, Optional

from fca_control_engine.domain.models import AlertEvent, serialize_value


class InMemoryAlertDispatcher:
    """Thread-safe structured alert dispatcher with optional JSONL persistence."""

    def __init__(self, jsonl_path: Optional[Path] = None) -> None:
        self._lock = threading.RLock()
        self._alerts: List[AlertEvent] = []
        self._jsonl_path = jsonl_path
        if jsonl_path is not None:
            jsonl_path.parent.mkdir(parents=True, exist_ok=True)

    def emit(self, alert: AlertEvent) -> None:
        with self._lock:
            self._alerts.append(alert)
            if self._jsonl_path is not None:
                with self._jsonl_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(serialize_value(alert), sort_keys=True) + "\n")

    def list_alerts(self) -> List[AlertEvent]:
        with self._lock:
            return list(self._alerts)
