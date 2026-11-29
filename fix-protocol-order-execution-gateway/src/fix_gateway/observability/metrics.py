"""Thread-safe metrics and measured latency collector (JSON & Prometheus text output)."""

from __future__ import annotations

from collections import Counter
import statistics
import threading
from typing import Any, Dict, List


class GatewayMetrics:
    """Tracks FIX protocol, OMS, recovery, and measured latency counters."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: Counter[str] = Counter()
        self._latencies_ms: List[float] = []

    def inc(self, name: str, amount: int = 1) -> None:
        with self._lock:
            self._counters[name] += amount

    def observe_latency_ms(self, latency_ms: float) -> None:
        with self._lock:
            self._latencies_ms.append(latency_ms)

    def get(self, name: str) -> int:
        with self._lock:
            return int(self._counters.get(name, 0))

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            counters = dict(sorted(self._counters.items()))
            lats = sorted(self._latencies_ms)

        latency_summary: Dict[str, Any] = {"samples": len(lats)}
        if lats:
            p95_idx = min(len(lats) - 1, int(0.95 * (len(lats) - 1)))
            latency_summary.update(
                {
                    "min_ms": round(lats[0], 3),
                    "median_ms": round(statistics.median(lats), 3),
                    "p95_ms": round(lats[p95_idx], 3),
                    "max_ms": round(lats[-1], 3),
                }
            )
        return {"counters": counters, "measured_round_trip_latency": latency_summary}

    def to_prometheus_text(self) -> str:
        snap = self.snapshot()
        lines: List[str] = []
        for name, val in snap["counters"].items():
            metric = "fix_gateway_" + name.replace(".", "_").replace("-", "_")
            lines.append(f"# TYPE {metric} counter")
            lines.append(f"{metric} {val}")
        lat = snap["measured_round_trip_latency"]
        lines.append("# TYPE fix_gateway_rtt_samples counter")
        lines.append(f"fix_gateway_rtt_samples {lat['samples']}")
        if lat["samples"] > 0:
            lines.append(f"fix_gateway_rtt_median_ms {lat['median_ms']}")
            lines.append(f"fix_gateway_rtt_p95_ms {lat['p95_ms']}")
        return "\n".join(lines) + "\n"
