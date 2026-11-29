from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import time
from typing import Any, Dict, List, Optional

from fca_control_engine.adapters.market_data import FixtureMarketDataProvider
from fca_control_engine.application.engine import ControlEngine
from fca_control_engine.domain.models import (
    OrderIntent,
    RestartAuthorisation,
    format_utc,
    parse_utc,
    serialize_value,
)


def load_synthetic_orders(path: Path) -> List[Dict[str, Any]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return list(raw.get("orders", []))


def run_order_replay(engine: ControlEngine, orders_path: Path) -> Dict[str, Any]:
    """Replay synthetic order stream deterministically and return measured summary and per-order outcomes."""
    order_specs = load_synthetic_orders(orders_path)
    results: List[Dict[str, Any]] = []
    status_counts: Dict[str, int] = {}
    t0 = time.perf_counter()

    for spec in order_specs:
        intent = OrderIntent.from_dict(spec)
        decision = engine.submit_intent(intent, now_utc=intent.timestamp_utc)
        status_key = decision.status.value
        status_counts[status_key] = status_counts.get(status_key, 0) + 1
        failed_codes = [c.code for c in decision.checks if not c.passed]
        results.append(
            {
                "scenario": spec.get("scenario", intent.intent_id),
                "intent_id": intent.intent_id,
                "correlation_id": intent.correlation_id,
                "strategy_id": intent.strategy_id,
                "instrument": intent.instrument,
                "notional_gbp": str(decision.notional_gbp) if decision.notional_gbp is not None else None,
                "status": status_key,
                "failed_codes": failed_codes,
                "reservation_id": decision.reservation_id,
                "venue_order_id": decision.execution_result.venue_order_id if decision.execution_result else None,
            }
        )

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    return {
        "fixture_path": str(orders_path),
        "total_orders": len(results),
        "elapsed_ms": elapsed_ms,
        "status_counts": status_counts,
        "results": results,
    }


def run_incident_drill(
    engine: ControlEngine,
    drill_path: Path,
    market_data: Optional[FixtureMarketDataProvider] = None,
) -> Dict[str, Any]:
    """Execute the structured kill-switch and controlled-restart incident drill."""
    spec = json.loads(drill_path.read_text(encoding="utf-8"))
    base_ts = parse_utc(spec["timestamp_base_utc"])
    transcript: List[Dict[str, Any]] = []
    all_expectations_met = True

    if market_data is not None:
        # Keep non-stale quotes fresh at the drill clock while preserving BARC.L as intentionally stale
        market_data.refresh_all_timestamps(base_ts - timedelta(seconds=1), preserve_instruments={"BARC.L"})

    for idx, step in enumerate(spec.get("steps", []), start=1):
        step_type = step["step"]
        step_ts = base_ts + timedelta(seconds=idx * 2)
        if market_data is not None:
            market_data.refresh_all_timestamps(step_ts - timedelta(seconds=1), preserve_instruments={"BARC.L"})

        if step_type == "strategy_halt":
            rec = engine.halt_strategy(
                strategy_id=step["strategy_id"],
                actor=step["actor"],
                reason=step["reason"],
                incident_ticket=step["incident_ticket"],
                correlation_id=step["correlation_id"],
                timestamp_utc=step_ts,
            )
            transcript.append(
                {
                    "step_index": idx,
                    "step": step_type,
                    "timestamp_utc": format_utc(step_ts),
                    "passed": True,
                    "details": serialize_value(rec),
                }
            )
        elif step_type == "global_halt":
            rec = engine.halt_global(
                actor=step["actor"],
                reason=step["reason"],
                incident_ticket=step["incident_ticket"],
                correlation_id=step["correlation_id"],
                timestamp_utc=step_ts,
            )
            transcript.append(
                {
                    "step_index": idx,
                    "step": step_type,
                    "timestamp_utc": format_utc(step_ts),
                    "passed": True,
                    "details": serialize_value(rec),
                }
            )
        elif step_type in (
            "submit_while_strategy_halted",
            "submit_other_strategy_still_active",
            "submit_while_global_halted",
            "submit_after_controlled_restart",
        ):
            intent = OrderIntent.from_dict(step["order"])
            if market_data is not None:
                market_data.refresh_all_timestamps(
                    intent.timestamp_utc - timedelta(seconds=1), preserve_instruments={"BARC.L"}
                )
            decision = engine.submit_intent(intent, now_utc=intent.timestamp_utc)
            expected = step["expected_outcome"]
            passed = decision.status.value == expected
            if not passed:
                all_expectations_met = False
            transcript.append(
                {
                    "step_index": idx,
                    "step": step_type,
                    "timestamp_utc": format_utc(intent.timestamp_utc),
                    "expected_outcome": expected,
                    "actual_outcome": decision.status.value,
                    "failed_codes": [c.code for c in decision.checks if not c.passed],
                    "passed": passed,
                }
            )
        elif step_type in ("unauthorized_restart_attempt", "authorized_global_restart", "authorized_strategy_restart"):
            auth = RestartAuthorisation(
                requested_by=step["requested_by"],
                approved_by=step["approved_by"],
                incident_ticket=step["incident_ticket"],
                reconciliation_confirmed=bool(step["reconciliation_confirmed"]),
                reason=step["reason"],
                correlation_id=step["correlation_id"],
                requested_utc=step_ts,
                strategy_id=step.get("strategy_id"),
            )
            accepted, message = engine.request_restart(auth)
            expected_accepted = bool(step["expected_accepted"])
            passed = accepted == expected_accepted
            if not passed:
                all_expectations_met = False
            transcript.append(
                {
                    "step_index": idx,
                    "step": step_type,
                    "timestamp_utc": format_utc(step_ts),
                    "expected_accepted": expected_accepted,
                    "actual_accepted": accepted,
                    "message": message,
                    "passed": passed,
                }
            )
        else:
            raise ValueError(f"Unknown incident drill step: {step_type!r}")

    return {
        "drill_id": spec["drill_id"],
        "description": spec["description"],
        "all_expectations_met": all_expectations_met,
        "steps_executed": len(transcript),
        "transcript": transcript,
    }
