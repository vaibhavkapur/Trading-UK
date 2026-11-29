from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import platform
import sys
from typing import Any, Dict, Optional, Tuple

from fca_control_engine.application.engine import ControlEngine
from fca_control_engine.domain.models import canonical_sha256, format_utc, serialize_value, utc_now


def build_evidence_pack(
    engine: ControlEngine,
    replay_summary: Optional[Dict[str, Any]] = None,
    incident_drill: Optional[Dict[str, Any]] = None,
    test_results: Optional[Dict[str, Any]] = None,
    generated_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Assemble a reproducible, tamper-evident operational evidence pack."""
    gen_ts = generated_utc or utc_now()
    chain_valid, chain_message = engine.audit_sink.verify_chain()
    audit_events = [serialize_value(e) for e in engine.audit_sink.list_events()]
    alerts = [serialize_value(a) for a in engine.alert_dispatcher.list_alerts()]
    reservations = (
        [serialize_value(r) for r in engine.risk_store.list_reservations()]
        if engine.risk_store.check_health()
        else []
    )

    body: Dict[str, Any] = {
        "evidence_pack_schema": "1.0.0",
        "generated_utc": format_utc(gen_ts),
        "disclaimer": engine.control_matrix.disclaimer,
        "environment": {
            "python_version": sys.version.split()[0],
            "platform": platform.platform(),
            "mode": "OFFLINE_SIMULATION",
        },
        "control_matrix": serialize_value(engine.control_matrix),
        "policy_registry": {
            "active_policy_version": engine.policy_registry.active_policy.policy_version,
            "activation_history": engine.policy_registry.activation_history,
            "policies": [serialize_value(p) for p in engine.policy_registry.list_versions()],
        },
        "strategy_registry": {
            "registry_version": engine.strategy_registry.registry_version,
            "strategies": [serialize_value(s) for s in engine.strategy_registry.list_all()],
        },
        "engine_status_snapshot": engine.status_snapshot(),
        "replay_summary": replay_summary,
        "incident_drill": incident_drill,
        "test_results": test_results,
        "audit_integrity": {
            "chain_verified": chain_valid,
            "verification_message": chain_message,
            "event_count": len(audit_events),
            "tip_hash": audit_events[-1]["event_hash"] if audit_events else None,
        },
        "reservations": reservations,
        "alerts": alerts,
        "audit_events": audit_events,
        "telemetry_spans_count": len(engine.tracer.export_spans()),
    }
    body["pack_checksum_sha256"] = canonical_sha256(body)
    return body


def export_evidence_pack(pack: Dict[str, Any], output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(pack, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return output_path


def verify_evidence_pack_file(path: Path) -> Tuple[bool, str]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    recorded = raw.get("pack_checksum_sha256")
    if not recorded:
        return False, "Missing pack_checksum_sha256"
    body = {k: v for k, v in raw.items() if k != "pack_checksum_sha256"}
    recomputed = canonical_sha256(body)
    if recomputed != recorded:
        return False, f"Evidence pack checksum mismatch: expected {recorded}, got {recomputed}"

    # Re-verify embedded audit hash chain independently
    from fca_control_engine.adapters.audit_sink import GENESIS_HASH, HashChainedAuditSink
    from fca_control_engine.domain.models import parse_utc

    expected_prev = GENESIS_HASH
    events = raw.get("audit_events", [])
    for idx, ev in enumerate(events, start=1):
        if int(ev["seq"]) != idx or ev["prev_hash"] != expected_prev:
            return False, f"Audit chain link invalid at seq={ev.get('seq')}"
        calc = HashChainedAuditSink._compute_hash(
            seq=int(ev["seq"]),
            timestamp_utc=parse_utc(ev["timestamp_utc"]),
            event_type=str(ev["event_type"]),
            correlation_id=str(ev["correlation_id"]),
            policy_version=str(ev["policy_version"]),
            actor=str(ev["actor"]),
            payload=ev["payload"],
            prev_hash=str(ev["prev_hash"]),
        )
        if calc != ev["event_hash"]:
            return False, f"Audit event hash mismatch at seq={idx}"
        expected_prev = ev["event_hash"]

    return True, f"Evidence pack verified: checksum={recorded[:16]}..., audit_events={len(events)}."
