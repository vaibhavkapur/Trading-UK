from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import threading
from typing import Any, Dict, List, Optional, Tuple

from fca_control_engine.domain.models import (
    AuditEvent,
    canonical_sha256,
    format_utc,
    parse_utc,
    serialize_value,
)

GENESIS_HASH = "0" * 64


class HashChainedAuditSink:
    """Append-only SHA-256 hash-chained audit trail with optional JSONL persistence."""

    def __init__(self, jsonl_path: Optional[Path] = None) -> None:
        self._lock = threading.RLock()
        self._jsonl_path = jsonl_path
        self._events: List[AuditEvent] = []
        if jsonl_path is not None:
            jsonl_path.parent.mkdir(parents=True, exist_ok=True)
            if jsonl_path.exists():
                self._load_existing(jsonl_path)

    def _load_existing(self, path: Path) -> None:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            raw = json.loads(line)
            self._events.append(
                AuditEvent(
                    seq=int(raw["seq"]),
                    timestamp_utc=parse_utc(raw["timestamp_utc"]),
                    event_type=str(raw["event_type"]),
                    correlation_id=str(raw["correlation_id"]),
                    policy_version=str(raw["policy_version"]),
                    actor=str(raw["actor"]),
                    payload=raw["payload"],
                    prev_hash=str(raw["prev_hash"]),
                    event_hash=str(raw["event_hash"]),
                )
            )

    @staticmethod
    def _compute_hash(
        seq: int,
        timestamp_utc: datetime,
        event_type: str,
        correlation_id: str,
        policy_version: str,
        actor: str,
        payload: Dict[str, Any],
        prev_hash: str,
    ) -> str:
        body = {
            "seq": seq,
            "timestamp_utc": format_utc(timestamp_utc),
            "event_type": event_type,
            "correlation_id": correlation_id,
            "policy_version": policy_version,
            "actor": actor,
            "payload": serialize_value(payload),
            "prev_hash": prev_hash,
        }
        return canonical_sha256(body)

    def append(
        self,
        timestamp_utc: datetime,
        event_type: str,
        correlation_id: str,
        policy_version: str,
        actor: str,
        payload: Dict[str, Any],
    ) -> AuditEvent:
        with self._lock:
            seq = len(self._events) + 1
            prev_hash = self._events[-1].event_hash if self._events else GENESIS_HASH
            clean_payload = serialize_value(payload)
            event_hash = self._compute_hash(
                seq=seq,
                timestamp_utc=timestamp_utc,
                event_type=event_type,
                correlation_id=correlation_id,
                policy_version=policy_version,
                actor=actor,
                payload=clean_payload,
                prev_hash=prev_hash,
            )
            event = AuditEvent(
                seq=seq,
                timestamp_utc=timestamp_utc,
                event_type=event_type,
                correlation_id=correlation_id,
                policy_version=policy_version,
                actor=actor,
                payload=clean_payload,
                prev_hash=prev_hash,
                event_hash=event_hash,
            )
            self._events.append(event)
            if self._jsonl_path is not None:
                with self._jsonl_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(serialize_value(event), sort_keys=True) + "\n")
            return event

    def list_events(self) -> List[AuditEvent]:
        with self._lock:
            return list(self._events)

    def verify_chain(self) -> Tuple[bool, str]:
        with self._lock:
            expected_prev = GENESIS_HASH
            for idx, event in enumerate(self._events, start=1):
                if event.seq != idx:
                    return False, f"Sequence gap at index {idx}: found seq={event.seq}"
                if event.prev_hash != expected_prev:
                    return False, f"Broken prev_hash link at seq={event.seq}"
                recomputed = self._compute_hash(
                    seq=event.seq,
                    timestamp_utc=event.timestamp_utc,
                    event_type=event.event_type,
                    correlation_id=event.correlation_id,
                    policy_version=event.policy_version,
                    actor=event.actor,
                    payload=event.payload,
                    prev_hash=event.prev_hash,
                )
                if recomputed != event.event_hash:
                    return False, f"Tampered event payload detected at seq={event.seq}"
                expected_prev = event.event_hash
            return True, f"Verified {len(self._events)} hash-chained audit events (tip={expected_prev[:16]}...)."
