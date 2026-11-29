"""Human Approval UI and JSON API (zero-dependency WSGI + optional FastAPI adapter)."""

from __future__ import annotations

import html
import json
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from wsgiref.simple_server import make_server

from mbatp.approval import ApprovalSecurityError, ApprovalService
from mbatp.audit import AuditTrail
from mbatp.kill_switch import KillSwitch
from mbatp.models import PrincipalRole


class ApprovalAPIHandler:
    """Framework-agnostic handler powering both zero-dependency WSGI and optional FastAPI."""

    def __init__(
        self,
        *,
        approval_service: ApprovalService,
        kill_switch: KillSwitch,
        audit: AuditTrail,
    ) -> None:
        self._approval = approval_service
        self._kill_switch = kill_switch
        self._audit = audit

    def handle_request(
        self,
        method: str,
        path: str,
        body: Optional[Dict[str, Any]] = None,
    ) -> Tuple[int, str, str]:
        """Dispatch request and return (status_code, content_type, response_body)."""
        clean_path = path.rstrip("/") or "/"
        method_upper = method.upper()

        if method_upper == "GET" and clean_path == "/health":
            return self._json(
                200,
                {
                    "status": "ok",
                    "mode": "offline_simulation",
                    "kill_switch_active": self._kill_switch.is_active,
                    "pending_proposals": len(self._approval.list_pending()),
                },
            )

        if method_upper == "GET" and clean_path == "/":
            return 200, "text/html; charset=utf-8", self._render_html_dashboard()

        if method_upper == "GET" and clean_path == "/proposals":
            pending = [intent.to_dict() for intent in self._approval.list_pending().values()]
            return self._json(200, {"proposals": pending})

        if method_upper == "GET" and clean_path == "/audit":
            valid, err = self._audit.verify_chain()
            return self._json(
                200,
                {
                    "chain_valid": valid,
                    "chain_error": err,
                    "count": len(self._audit.entries),
                    "entries": [e.to_dict() for e in self._audit.entries],
                },
            )

        if method_upper == "POST" and clean_path == "/kill-switch":
            payload = body or {}
            action = str(payload.get("action", "engage")).lower()
            actor = str(payload.get("actor", "human_operator"))
            reason = str(payload.get("reason", "Manual operator toggle"))
            if action == "engage":
                st = self._kill_switch.engage(actor=actor, reason=reason)
            elif action == "disengage":
                st = self._kill_switch.disengage(actor=actor, reason=reason)
            else:
                return self._json(400, {"error": f"Unknown kill-switch action: {action!r}"})
            return self._json(200, {"active": st.active, "actor": st.actor, "reason": st.reason})

        # POST /proposals/<intent_id>/approve or /reject
        parts = [p for p in clean_path.split("/") if p]
        if method_upper == "POST" and len(parts) == 3 and parts[0] == "proposals":
            intent_id, decision_action = parts[1], parts[2]
            if decision_action not in ("approve", "reject"):
                return self._json(404, {"error": f"Unknown action: {decision_action!r}"})
            payload = body or {}
            approver_id = str(payload.get("approver_id", "")).strip()
            raw_role = str(payload.get("approver_role", "")).strip()
            reason = str(payload.get("reason", "")).strip() or f"Human {decision_action}"
            expected_hash = payload.get("proposal_hash")

            if not approver_id or not raw_role:
                return self._json(
                    400,
                    {"error": "approver_id and approver_role are required"},
                )
            try:
                role = PrincipalRole(raw_role)
            except ValueError:
                return self._json(400, {"error": f"Invalid approver_role: {raw_role!r}"})

            try:
                record = self._approval.decide(
                    intent_id=intent_id,
                    approved=(decision_action == "approve"),
                    approver_id=approver_id,
                    approver_role=role,
                    reason=reason,
                    expected_proposal_hash=str(expected_hash) if expected_hash else None,
                )
            except ApprovalSecurityError as exc:
                return self._json(403, {"error": str(exc)})
            return self._json(200, {"approval": record.to_dict()})

        return self._json(404, {"error": f"Not found: {method_upper} {clean_path}"})

    def _json(self, code: int, data: Dict[str, Any]) -> Tuple[int, str, str]:
        return code, "application/json; charset=utf-8", json.dumps(data, sort_keys=True)

    def _render_html_dashboard(self) -> str:
        rows: List[str] = []
        for intent in self._approval.list_pending().values():
            rows.append(
                "<tr>"
                f"<td>{html.escape(intent.intent_id)}</td>"
                f"<td>{html.escape(intent.broker_id)} / {html.escape(intent.account_id)}</td>"
                f"<td>{html.escape(intent.side.value)} {html.escape(str(intent.quantity))} "
                f"{html.escape(intent.instrument)} @ {html.escape(str(intent.limit_price))} "
                f"{html.escape(intent.currency)}</td>"
                f"<td><code>{html.escape(intent.proposal_hash()[:16])}...</code></td>"
                f"<td>{html.escape(intent.expires_utc)}</td>"
                "</tr>"
            )
        table_body = "".join(rows) if rows else "<tr><td colspan='5'>No pending proposals</td></tr>"
        ks_badge = "ACTIVE (HALTED)" if self._kill_switch.is_active else "INACTIVE"
        return (
            "<!doctype html><html><head><meta charset='utf-8'>"
            "<title>MBATP Human Approval Queue (Paper Mode)</title>"
            "<style>body{font-family:system-ui,sans-serif;max-width:960px;margin:2rem auto;padding:0 1rem;}"
            "table{width:100%;border-collapse:collapse;}th,td{border:1px solid #ccc;padding:0.5rem;text-align:left;}"
            "</style></head><body>"
            "<h1>Multi-Broker Paper Order Approval Queue</h1>"
            f"<p><strong>Mode:</strong> Offline Paper Simulation &middot; "
            f"<strong>Kill Switch:</strong> {html.escape(ks_badge)}</p>"
            "<table><thead><tr><th>Intent</th><th>Broker / Account</th>"
            "<th>Order</th><th>Proposal Hash</th><th>Expires (UTC)</th></tr></thead>"
            f"<tbody>{table_body}</tbody></table>"
            "<p>Use <code>POST /proposals/{intent_id}/approve</code> with a verified "
            "<code>human_approver</code> principal and exact <code>proposal_hash</code>.</p>"
            "</body></html>"
        )

    def as_wsgi_app(self) -> Callable[[Dict[str, Any], Callable[..., Any]], Iterable[bytes]]:
        def wsgi_app(environ: Dict[str, Any], start_response: Callable[..., Any]) -> Iterable[bytes]:
            method = environ.get("REQUEST_METHOD", "GET")
            path = environ.get("PATH_INFO", "/")
            body: Optional[Dict[str, Any]] = None
            content_length = int(environ.get("CONTENT_LENGTH") or 0)
            if content_length > 0:
                raw = environ["wsgi.input"].read(content_length).decode("utf-8")
                try:
                    body = json.loads(raw)
                except json.JSONDecodeError:
                    status, ctype, text = self._json(400, {"error": "Invalid JSON body"})
                    start_response(f"{status} Bad Request", [("Content-Type", ctype)])
                    return [text.encode("utf-8")]

            status, ctype, text = self.handle_request(method, path, body)
            reason = {
                200: "OK",
                400: "Bad Request",
                403: "Forbidden",
                404: "Not Found",
            }.get(status, "Error")
            start_response(f"{status} {reason}", [("Content-Type", ctype)])
            return [text.encode("utf-8")]

        return wsgi_app


def create_fastapi_app(handler: ApprovalAPIHandler) -> Any:  # pragma: no cover - optional dep
    """Create a FastAPI app wrapping ApprovalAPIHandler when FastAPI is installed."""
    from fastapi import FastAPI, Request, Response  # type: ignore

    app = FastAPI(title="Multi-Broker Agentic Trading Platform Approval API (Paper Mode)")

    @app.api_route("/{full_path:path}", methods=["GET", "POST"])
    async def proxy(full_path: str, request: Request) -> Response:
        body: Optional[Dict[str, Any]] = None
        if request.method == "POST":
            raw = await request.body()
            if raw:
                body = json.loads(raw.decode("utf-8"))
        status, ctype, text = handler.handle_request(request.method, "/" + full_path, body)
        return Response(content=text, status_code=status, media_type=ctype.split(";")[0])

    return app


def serve_approval_ui(handler: ApprovalAPIHandler, host: str = "127.0.0.1", port: int = 8765) -> None:
    """Serve the local loopback-only human approval UI & API."""
    if host not in ("127.0.0.1", "localhost"):
        raise PermissionError("Approval UI must bind strictly to loopback (127.0.0.1/localhost)")
    with make_server(host, port, handler.as_wsgi_app()) as httpd:
        httpd.serve_forever()
