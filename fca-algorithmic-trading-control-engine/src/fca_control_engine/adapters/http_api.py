from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from typing import Any, Dict, Optional, Tuple

from fca_control_engine.application.engine import ControlEngine
from fca_control_engine.application.evidence import build_evidence_pack
from fca_control_engine.domain.models import (
    OrderIntent,
    RestartAuthorisation,
    parse_utc,
    serialize_value,
    utc_now,
)


class ControlAPIHandler:
    """Transport-agnostic JSON request router (used by stdlib HTTP server and optionally FastAPI)."""

    def __init__(self, engine: ControlEngine) -> None:
        self.engine = engine

    def handle(self, method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Tuple[int, Dict[str, Any]]:
        payload = body or {}
        if method == "GET" and path == "/health":
            snap = self.engine.status_snapshot()
            code = HTTPStatus.OK if snap["risk_store_healthy"] else HTTPStatus.SERVICE_UNAVAILABLE
            return int(code), snap

        if method == "GET" and path == "/v1/policies":
            return int(HTTPStatus.OK), {
                "active_policy_version": self.engine.policy_registry.active_policy.policy_version,
                "policies": [serialize_value(p) for p in self.engine.policy_registry.list_versions()],
            }

        if method == "GET" and path == "/v1/evidence":
            return int(HTTPStatus.OK), build_evidence_pack(self.engine)

        if method == "POST" and path == "/v1/intents":
            try:
                intent = OrderIntent.from_dict(payload)
            except (KeyError, ValueError) as exc:
                return int(HTTPStatus.BAD_REQUEST), {"error": f"Invalid order intent: {exc}"}
            decision = self.engine.submit_intent(intent)
            return int(HTTPStatus.OK), serialize_value(decision)

        if method == "POST" and path == "/v1/kill-switch/global":
            try:
                record = self.engine.halt_global(
                    actor=str(payload["actor"]),
                    reason=str(payload["reason"]),
                    incident_ticket=str(payload["incident_ticket"]),
                    correlation_id=str(payload["correlation_id"]),
                )
            except KeyError as exc:
                return int(HTTPStatus.BAD_REQUEST), {"error": f"Missing required field: {exc}"}
            return int(HTTPStatus.OK), {"status": "GLOBAL_HALTED", "halt": serialize_value(record)}

        if method == "POST" and path == "/v1/kill-switch/strategy":
            try:
                record = self.engine.halt_strategy(
                    strategy_id=str(payload["strategy_id"]),
                    actor=str(payload["actor"]),
                    reason=str(payload["reason"]),
                    incident_ticket=str(payload["incident_ticket"]),
                    correlation_id=str(payload["correlation_id"]),
                )
            except KeyError as exc:
                return int(HTTPStatus.BAD_REQUEST), {"error": f"Missing required field: {exc}"}
            return int(HTTPStatus.OK), {"status": "STRATEGY_HALTED", "halt": serialize_value(record)}

        if method == "POST" and path == "/v1/restart":
            try:
                ts = parse_utc(payload["requested_utc"]) if payload.get("requested_utc") else utc_now()
                auth = RestartAuthorisation(
                    requested_by=str(payload["requested_by"]),
                    approved_by=str(payload["approved_by"]),
                    incident_ticket=str(payload["incident_ticket"]),
                    reconciliation_confirmed=bool(payload["reconciliation_confirmed"]),
                    reason=str(payload["reason"]),
                    correlation_id=str(payload["correlation_id"]),
                    requested_utc=ts,
                    strategy_id=str(payload["strategy_id"]) if payload.get("strategy_id") else None,
                )
            except (KeyError, ValueError) as exc:
                return int(HTTPStatus.BAD_REQUEST), {"error": f"Invalid restart request: {exc}"}
            accepted, message = self.engine.request_restart(auth)
            status = HTTPStatus.OK if accepted else HTTPStatus.FORBIDDEN
            return int(status), {"accepted": accepted, "message": message}

        return int(HTTPStatus.NOT_FOUND), {"error": f"Route not found: {method} {path}"}


def create_http_server(engine: ControlEngine, host: str = "127.0.0.1", port: int = 8080) -> ThreadingHTTPServer:
    router = ControlAPIHandler(engine)

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send(self, status_code: int, payload: Dict[str, Any]) -> None:
            raw = json.dumps(payload, sort_keys=True).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            code, resp = router.handle("GET", self.path.split("?", 1)[0])
            self._send(code, resp)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length) if length > 0 else b"{}"
            try:
                parsed = json.loads(raw_body.decode("utf-8"))
            except json.JSONDecodeError as exc:
                self._send(int(HTTPStatus.BAD_REQUEST), {"error": f"Invalid JSON: {exc}"})
                return
            code, resp = router.handle("POST", self.path.split("?", 1)[0], parsed)
            self._send(code, resp)

    return ThreadingHTTPServer((host, port), _Handler)
