"""Transport-agnostic HTTP request router backed by ComplianceService."""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from compliance_agent.domain.models import OrderIntent, ReviewAction, parse_utc_timestamp
from compliance_agent.services.compliance_service import ComplianceActionError, ComplianceService


class ComplianceApiRouter:
    """Maps REST endpoints to ComplianceService methods without coupling to an HTTP framework."""

    def __init__(self, service: ComplianceService) -> None:
        self._service = service

    def dispatch(
        self,
        method: str,
        path: str,
        body: Optional[Dict[str, Any]] = None,
        query: Optional[Dict[str, str]] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        method_u = method.upper()
        clean_path = path.rstrip("/") or "/"
        payload = body or {}
        params = query or {}

        try:
            if method_u == "GET" and clean_path == "/health":
                return 200, {
                    "status": "ok",
                    "policy_version": self._service.catalogue.policy_version,
                    "policy_hash": self._service.catalogue.content_hash,
                    "mode": "offline-review-prototype",
                }

            if method_u == "GET" and clean_path == "/v1/policies":
                return 200, {
                    "metadata": self._service.catalogue.to_metadata_dict(),
                    "rules": [r.to_dict() for r in self._service.catalogue.rules],
                    "fca_themes": [t.to_dict() for t in self._service.catalogue.fca_themes.values()],
                }

            if method_u == "POST" and clean_path == "/v1/evaluate":
                order_data = payload.get("order", payload)
                order = OrderIntent.from_dict(order_data)
                now_override = parse_utc_timestamp(payload.get("evaluation_clock_utc"))
                simulate_outage = bool(payload.get("simulate_risk_store_unavailable", False))
                bundle = self._service.evaluate_order(
                    order=order,
                    now_utc=now_override,
                    simulate_risk_store_unavailable=simulate_outage,
                )
                return 200, bundle.to_dict()

            if method_u == "GET" and clean_path == "/v1/queue":
                status_filter = params.get("status")
                items = self._service.store.list_queue_items(status=status_filter)
                return 200, {"items": [i.to_dict() for i in items], "count": len(items)}

            if method_u == "GET" and clean_path.startswith("/v1/cases/"):
                parts = clean_path.split("/")
                if len(parts) == 4:
                    case_id = parts[3]
                    detail = self._service.get_case_detail(case_id)
                    if detail is None:
                        return 404, {"error": f"Case {case_id} not found"}
                    return 200, detail

            if method_u == "POST" and clean_path.startswith("/v1/cases/") and clean_path.endswith("/review"):
                parts = clean_path.split("/")
                if len(parts) == 5:
                    case_id = parts[3]
                    raw_action = str(payload.get("action", "")).upper()
                    try:
                        action = ReviewAction(raw_action)
                    except ValueError:
                        return 400, {
                            "error": f"Invalid review action {raw_action!r}; expected one of {[a.value for a in ReviewAction]}"
                        }
                    updated = self._service.record_human_review(
                        case_id=case_id,
                        action=action,
                        reviewer_identity=str(payload.get("reviewer_identity", "")),
                        reviewer_role=str(payload.get("reviewer_role", "compliance_analyst")),
                        reason=str(payload.get("reason", "")),
                    )
                    return 200, {"queue_item": updated.to_dict()}

            if method_u == "GET" and clean_path == "/v1/kill-switch":
                switches = self._service.store.list_kill_switches()
                return 200, {"kill_switches": [k.to_dict() for k in switches]}

            if method_u == "POST" and clean_path == "/v1/kill-switch":
                rec = self._service.set_kill_switch(
                    scope=str(payload.get("scope", "")),
                    active=bool(payload.get("active", True)),
                    operator_identity=str(payload.get("operator_identity", "")),
                    operator_role=str(payload.get("operator_role", "compliance_officer")),
                    reason=str(payload.get("reason", "")),
                    correlation_id=payload.get("correlation_id"),
                )
                return 200, {"kill_switch": rec.to_dict()}

            if method_u == "GET" and clean_path == "/v1/audit":
                records = self._service.store.list_audit_records(
                    case_id=params.get("case_id"),
                    correlation_id=params.get("correlation_id"),
                )
                return 200, {"records": [r.to_dict() for r in records], "count": len(records)}

            return 404, {"error": f"Route not found: {method_u} {clean_path}"}
        except ComplianceActionError as exc:
            return 400, {"error": str(exc)}
        except Exception as exc:  # Defensive API boundary
            return 500, {"error": f"Internal error: {type(exc).__name__}: {exc}"}
