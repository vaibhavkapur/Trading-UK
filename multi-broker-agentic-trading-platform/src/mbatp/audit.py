"""Append-only hash-chained audit trail with automatic credential redaction."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from mbatp.clock import Clock

GENESIS_HASH = "0" * 64

_SENSITIVE_KEY_PATTERN = re.compile(
    r"(api[_-]?key|secret|token|password|passwd|authorization|bearer|private[_-]?key|cookie)",
    re.IGNORECASE,
)
_SENSITIVE_VALUE_PATTERNS = (
    re.compile(r"Bearer\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE),
    re.compile(r"(?:sk|pk|api|tok)_[A-Za-z0-9]{12,}", re.IGNORECASE),
)


def redact_sensitive(obj: Any) -> Any:
    """Recursively redact credential-like keys or secret token values before logging."""
    if isinstance(obj, dict):
        cleaned: Dict[str, Any] = {}
        for k, v in obj.items():
            if _SENSITIVE_KEY_PATTERN.search(str(k)):
                cleaned[k] = "[REDACTED]"
            else:
                cleaned[k] = redact_sensitive(v)
        return cleaned
    if isinstance(obj, (list, tuple)):
        return [redact_sensitive(item) for item in obj]
    if isinstance(obj, str):
        text = obj
        for pat in _SENSITIVE_VALUE_PATTERNS:
            text = pat.sub("[REDACTED]", text)
        return text
    return obj


@dataclass(frozen=True)
class AuditEntry:
    seq: int
    timestamp_utc: str
    correlation_id: str
    config_version: str
    event_type: str
    actor: str
    payload: Dict[str, Any]
    prev_hash: str
    entry_hash: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "seq": self.seq,
            "timestamp_utc": self.timestamp_utc,
            "correlation_id": self.correlation_id,
            "config_version": self.config_version,
            "event_type": self.event_type,
            "actor": self.actor,
            "payload": self.payload,
            "prev_hash": self.prev_hash,
            "entry_hash": self.entry_hash,
        }


def _compute_entry_hash(
    seq: int,
    timestamp_utc: str,
    correlation_id: str,
    config_version: str,
    event_type: str,
    actor: str,
    payload: Dict[str, Any],
    prev_hash: str,
) -> str:
    canonical = json.dumps(
        {
            "seq": seq,
            "timestamp_utc": timestamp_utc,
            "correlation_id": correlation_id,
            "config_version": config_version,
            "event_type": event_type,
            "actor": actor,
            "payload": payload,
            "prev_hash": prev_hash,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


class AuditTrail:
    """Append-only SHA-256 hash-chained audit log (in-memory + optional JSONL file)."""

    def __init__(
        self,
        clock: Clock,
        config_version: str,
        jsonl_path: Optional[Path] = None,
    ) -> None:
        self._clock = clock
        self._config_version = config_version
        self._jsonl_path = jsonl_path
        self._entries: List[AuditEntry] = []
        if self._jsonl_path is not None:
            self._jsonl_path.parent.mkdir(parents=True, exist_ok=True)
            if self._jsonl_path.exists():
                self._load_existing()

    def _load_existing(self) -> None:
        assert self._jsonl_path is not None
        for line in self._jsonl_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            raw = json.loads(line)
            self._entries.append(
                AuditEntry(
                    seq=int(raw["seq"]),
                    timestamp_utc=raw["timestamp_utc"],
                    correlation_id=raw["correlation_id"],
                    config_version=raw["config_version"],
                    event_type=raw["event_type"],
                    actor=raw["actor"],
                    payload=raw["payload"],
                    prev_hash=raw["prev_hash"],
                    entry_hash=raw["entry_hash"],
                )
            )

    @property
    def entries(self) -> Tuple[AuditEntry, ...]:
        return tuple(self._entries)

    def append(
        self,
        *,
        correlation_id: str,
        event_type: str,
        actor: str,
        payload: Dict[str, Any],
    ) -> AuditEntry:
        sanitized = redact_sensitive(payload)
        seq = len(self._entries) + 1
        prev_hash = self._entries[-1].entry_hash if self._entries else GENESIS_HASH
        ts = self._clock.now_iso()
        entry_hash = _compute_entry_hash(
            seq=seq,
            timestamp_utc=ts,
            correlation_id=correlation_id,
            config_version=self._config_version,
            event_type=event_type,
            actor=actor,
            payload=sanitized,
            prev_hash=prev_hash,
        )
        entry = AuditEntry(
            seq=seq,
            timestamp_utc=ts,
            correlation_id=correlation_id,
            config_version=self._config_version,
            event_type=event_type,
            actor=actor,
            payload=sanitized,
            prev_hash=prev_hash,
            entry_hash=entry_hash,
        )
        self._entries.append(entry)
        if self._jsonl_path is not None:
            with self._jsonl_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry.to_dict(), sort_keys=True) + "\n")
        return entry

    def verify_chain(self) -> Tuple[bool, Optional[str]]:
        """Verify append-only integrity across all entries."""
        expected_prev = GENESIS_HASH
        for idx, entry in enumerate(self._entries, start=1):
            if entry.seq != idx:
                return False, f"Sequence gap at index {idx}: got seq={entry.seq}"
            if entry.prev_hash != expected_prev:
                return False, f"Broken prev_hash link at seq={entry.seq}"
            recomputed = _compute_entry_hash(
                seq=entry.seq,
                timestamp_utc=entry.timestamp_utc,
                correlation_id=entry.correlation_id,
                config_version=entry.config_version,
                event_type=entry.event_type,
                actor=entry.actor,
                payload=entry.payload,
                prev_hash=entry.prev_hash,
            )
            if recomputed != entry.entry_hash:
                return False, f"Tampered entry_hash at seq={entry.seq}"
            expected_prev = entry.entry_hash
        return True, None

    def for_correlation(self, correlation_id: str) -> List[AuditEntry]:
        return [e for e in self._entries if e.correlation_id == correlation_id]

    def export_jsonl(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = [json.dumps(e.to_dict(), sort_keys=True) for e in self._entries]
        path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        return path
