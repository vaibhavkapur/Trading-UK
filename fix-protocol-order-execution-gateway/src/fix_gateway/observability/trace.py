"""Structured FIX protocol trace logger with automatic secret redaction."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import threading
from typing import Any, Dict, List, Optional

from fix_gateway.protocol.message import FixMessage


class ProtocolTracer:
    """Records inbound/outbound FIX frames as JSONL and keeps an in-memory trace buffer."""

    def __init__(self, trace_path: Optional[Path] = None, max_memory_entries: int = 5000) -> None:
        self._trace_path = trace_path
        self._max_memory_entries = max_memory_entries
        self._entries: List[Dict[str, Any]] = []
        self._lock = threading.Lock()
        if trace_path is not None:
            trace_path.parent.mkdir(parents=True, exist_ok=True)

    def record(
        self,
        session_id: str,
        direction: str,
        message: FixMessage,
        correlation_id: Optional[str] = None,
        note: Optional[str] = None,
    ) -> Dict[str, Any]:
        entry: Dict[str, Any] = {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "session_id": session_id,
            "direction": direction,
            "msg_type": message.msg_type,
            "msg_seq_num": message.seq_num,
            "poss_dup": message.poss_dup,
            "correlation_id": correlation_id,
            "fix": message.to_human_readable(redact_sensitive=True),
        }
        if note:
            entry["note"] = note

        with self._lock:
            self._entries.append(entry)
            if len(self._entries) > self._max_memory_entries:
                self._entries.pop(0)
            if self._trace_path is not None:
                with self._trace_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(entry, sort_keys=True) + "\n")
        return entry

    def entries(self) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._entries)
