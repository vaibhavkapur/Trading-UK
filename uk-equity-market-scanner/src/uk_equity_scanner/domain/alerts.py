"""Duplicate-resistant alert engine with deterministic window bucketing.

Guarantees:
- Only fresh, active, point-in-time eligible instruments can trigger alerts.
- Each (rule_id, isin, window_bucket) produces a deterministic dedupe_key.
- Repeated scans within the same window emit at most ONE alert per
  rule/instrument/window, tracking suppressed duplicate counts cleanly.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import List, Sequence, Tuple

from uk_equity_scanner.domain.dsl import parse_dsl
from uk_equity_scanner.domain.models import (
    AlertEvent,
    AlertRule,
    ScannerConfig,
    ScreenedInstrument,
    format_utc_timestamp,
)
from uk_equity_scanner.ports.interfaces import ScannerStore


@dataclass(frozen=True)
class AlertEvaluationSummary:
    """Outcome of running alert rules against a fresh PIT universe."""

    as_of: datetime
    correlation_id: str
    rules_evaluated: int
    total_matches: int
    emitted_alerts: Tuple[AlertEvent, ...]
    suppressed_duplicates: int
    capped_alerts: int

    def to_dict(self) -> dict:
        return {
            "as_of": format_utc_timestamp(self.as_of),
            "correlation_id": self.correlation_id,
            "rules_evaluated": self.rules_evaluated,
            "total_matches": self.total_matches,
            "emitted_count": len(self.emitted_alerts),
            "suppressed_duplicates": self.suppressed_duplicates,
            "capped_alerts": self.capped_alerts,
            "emitted_alerts": [a.to_dict() for a in self.emitted_alerts],
        }


def compute_window_bucket(as_of: datetime, window_seconds: int) -> str:
    """Map a UTC timestamp to a deterministic fixed tumbling window bucket string."""
    if window_seconds <= 0:
        raise ValueError(f"window_seconds must be positive, got {window_seconds}")
    epoch_sec = int(as_of.astimezone(timezone.utc).timestamp())
    bucket_start_epoch = (epoch_sec // window_seconds) * window_seconds
    bucket_dt = datetime.fromtimestamp(bucket_start_epoch, tz=timezone.utc)
    return f"{format_utc_timestamp(bucket_dt)}/{window_seconds}s"


def build_dedupe_key(rule_id: str, isin: str, window_bucket: str) -> str:
    """Deterministic key uniquely identifying (rule, instrument, window)."""
    return f"{rule_id}::{isin}::{window_bucket}"


def build_alert_id(dedupe_key: str) -> str:
    """Stable short alert identifier derived from dedupe_key."""
    digest = hashlib.sha256(dedupe_key.encode("utf-8")).hexdigest()[:12].upper()
    return f"ALT-{digest}"


def evaluate_alerts(
    fresh_instruments: Sequence[ScreenedInstrument],
    rules: Sequence[AlertRule],
    *,
    as_of: datetime,
    correlation_id: str,
    config: ScannerConfig,
    store: ScannerStore,
) -> AlertEvaluationSummary:
    """Evaluate enabled rules against fresh instruments and emit deduplicated alerts."""
    emitted: List[AlertEvent] = []
    suppressed = 0
    capped = 0
    total_matches = 0
    rules_evaluated = 0

    for rule in rules:
        if not rule.enabled:
            continue
        rules_evaluated += 1
        ast = parse_dsl(rule.dsl)
        window_seconds = rule.window_seconds or config.default_alert_window_seconds
        window_bucket = compute_window_bucket(as_of, window_seconds)

        for item in sorted(fresh_instruments, key=lambda x: (x.instrument.ticker, x.instrument.isin)):
            # Double-guard: stale quotes can never trigger alerts
            if not item.lineage.is_quote_fresh:
                continue
            if not ast.evaluate(item.field_map()):
                continue

            total_matches += 1
            if len(emitted) >= config.max_alerts_per_scan:
                capped += 1
                continue

            dedupe_key = build_dedupe_key(rule.rule_id, item.instrument.isin, window_bucket)
            alert = AlertEvent(
                alert_id=build_alert_id(dedupe_key),
                rule_id=rule.rule_id,
                rule_name=rule.name,
                severity=rule.severity,
                isin=item.instrument.isin,
                ticker=item.instrument.ticker,
                window_bucket=window_bucket,
                dedupe_key=dedupe_key,
                as_of=as_of,
                correlation_id=correlation_id,
                config_version=config.config_version,
                price_gbp=str(item.metrics.price_gbp) if item.metrics.price_gbp is not None else None,
                quote_timestamp=format_utc_timestamp(item.lineage.quote_timestamp)
                if item.lineage.quote_timestamp
                else None,
                price_source=item.lineage.price_source,
                metrics_snapshot={
                    "adv_value_gbp_20d": str(item.metrics.adv_value_gbp_20d)
                    if item.metrics.adv_value_gbp_20d is not None
                    else None,
                    "momentum_20d": item.metrics.momentum_20d,
                    "momentum_5d": item.metrics.momentum_5d,
                    "volatility_20d": item.metrics.volatility_20d,
                    "rel_volume": item.metrics.rel_volume,
                    "pe_ratio": item.metrics.pe_ratio,
                    "dividend_yield_pct": item.metrics.dividend_yield_pct,
                },
            )
            if store.record_alert_if_new(alert):
                emitted.append(alert)
            else:
                suppressed += 1

    return AlertEvaluationSummary(
        as_of=as_of,
        correlation_id=correlation_id,
        rules_evaluated=rules_evaluated,
        total_matches=total_matches,
        emitted_alerts=tuple(emitted),
        suppressed_duplicates=suppressed,
        capped_alerts=capped,
    )
