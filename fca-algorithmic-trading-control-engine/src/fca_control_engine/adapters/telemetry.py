from __future__ import annotations

from contextlib import contextmanager
import threading
import time
from typing import Any, Dict, Iterator, List, Optional
import uuid

from fca_control_engine.domain.models import format_utc, serialize_value, utc_now


class OTelCompatibleTracer:
    """Zero-dependency OpenTelemetry-compatible span recorder with optional OTel SDK bridge."""

    def __init__(self, service_name: str = "fca-algorithmic-trading-control-engine") -> None:
        self.service_name = service_name
        self._lock = threading.RLock()
        self._spans: List[Dict[str, Any]] = []

    @contextmanager
    def span(self, name: str, attributes: Optional[Dict[str, Any]] = None) -> Iterator[Dict[str, Any]]:
        span_id = uuid.uuid4().hex[:16]
        trace_id = uuid.uuid4().hex
        start_utc = utc_now()
        start_ns = time.perf_counter_ns()
        attrs: Dict[str, Any] = dict(attributes or {})
        status = "OK"
        error_msg: Optional[str] = None
        try:
            yield attrs
        except Exception as exc:
            status = "ERROR"
            error_msg = str(exc)
            raise
        finally:
            duration_ms = round((time.perf_counter_ns() - start_ns) / 1_000_000.0, 4)
            record = {
                "service_name": self.service_name,
                "trace_id": trace_id,
                "span_id": span_id,
                "name": name,
                "start_utc": format_utc(start_utc),
                "duration_ms": duration_ms,
                "status": status,
                "error": error_msg,
                "attributes": serialize_value(attrs),
            }
            with self._lock:
                self._spans.append(record)

    def export_spans(self) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._spans)
