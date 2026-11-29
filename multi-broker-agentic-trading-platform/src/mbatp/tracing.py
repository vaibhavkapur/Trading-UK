"""OpenTelemetry-compatible lightweight span tracer for deterministic workflows."""

from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from mbatp.audit import redact_sensitive
from mbatp.clock import Clock

try:
    from opentelemetry import trace as _otel_trace  # type: ignore
except ImportError:  # pragma: no cover - optional dependency
    _otel_trace = None


@dataclass
class SpanRecord:
    trace_id: str
    span_id: str
    parent_span_id: Optional[str]
    name: str
    correlation_id: str
    start_utc: str
    end_utc: Optional[str] = None
    status: str = "OK"
    error: Optional[str] = None
    attributes: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "span_id": self.span_id,
            "parent_span_id": self.parent_span_id,
            "name": self.name,
            "correlation_id": self.correlation_id,
            "start_utc": self.start_utc,
            "end_utc": self.end_utc,
            "status": self.status,
            "error": self.error,
            "attributes": self.attributes,
        }


class Tracer:
    """Deterministic W3C-shaped span collector with optional OpenTelemetry bridging."""

    def __init__(self, service_name: str, clock: Clock) -> None:
        self.service_name = service_name
        self._clock = clock
        self._spans: List[SpanRecord] = []
        self._stack: List[str] = []
        self._counter = 0

    def _trace_id_for(self, correlation_id: str) -> str:
        return hashlib.sha256(f"{self.service_name}:{correlation_id}".encode("utf-8")).hexdigest()[:32]

    def _next_span_id(self, correlation_id: str, name: str) -> str:
        self._counter += 1
        digest = hashlib.sha256(
            f"{correlation_id}:{self._counter}:{name}".encode("utf-8")
        ).hexdigest()
        return digest[:16]

    @property
    def spans(self) -> Tuple[SpanRecord, ...]:
        return tuple(self._spans)

    @contextmanager
    def span(
        self,
        name: str,
        *,
        correlation_id: str,
        attributes: Optional[Dict[str, Any]] = None,
    ) -> Iterator[SpanRecord]:
        trace_id = self._trace_id_for(correlation_id)
        span_id = self._next_span_id(correlation_id, name)
        parent_id = self._stack[-1] if self._stack else None
        record = SpanRecord(
            trace_id=trace_id,
            span_id=span_id,
            parent_span_id=parent_id,
            name=name,
            correlation_id=correlation_id,
            start_utc=self._clock.now_iso(),
            attributes=redact_sensitive(dict(attributes or {})),
        )
        self._spans.append(record)
        self._stack.append(span_id)

        otel_cm = None
        if _otel_trace is not None:  # pragma: no cover
            otel_cm = _otel_trace.get_tracer(self.service_name).start_as_current_span(name)
            otel_cm.__enter__()

        try:
            yield record
        except Exception as exc:
            record.status = "ERROR"
            record.error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            record.end_utc = self._clock.now_iso()
            self._stack.pop()
            if otel_cm is not None:  # pragma: no cover
                otel_cm.__exit__(None, None, None)

    def export_jsonl(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = [json.dumps(s.to_dict(), sort_keys=True) for s in self._spans]
        path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        return path
