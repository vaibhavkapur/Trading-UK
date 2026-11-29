"""Transport-agnostic HTTP API router, zero-dependency stdlib HTTP server, and optional FastAPI factory."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from .application.gateway import UnifiedBrokerGateway
from .dashboard import render_dashboard_html
from .domain.exceptions import GatewayError, InvalidDecimalError
from .domain.models import (
    AccountType,
    BrokerId,
    OrderIntent,
    OrderSide,
    OrderState,
    OrderType,
    ProductClass,
    TimeInForce,
)
from .domain.money import to_decimal
from .openapi_spec import build_openapi_spec
from .ports.broker import FaultType


def parse_order_intent(payload: Dict[str, Any]) -> OrderIntent:
    """Strictly parse a JSON dict into an OrderIntent (forbidding floats for Decimal fields)."""
    try:
        target_broker = BrokerId(payload["target_broker"].lower()) if payload.get("target_broker") else None
        side = OrderSide(str(payload["side"]).upper())
        order_type = OrderType(str(payload["order_type"]).upper())
        tif = TimeInForce(str(payload.get("time_in_force", "DAY")).upper())
        expected_pc = (
            ProductClass(str(payload["expected_product_class"]).upper())
            if payload.get("expected_product_class")
            else None
        )
        acct_type = (
            AccountType(str(payload["account_type"]).upper())
            if payload.get("account_type")
            else None
        )
        qty = to_decimal(payload["quantity"], field_name="quantity")
        limit_px = (
            to_decimal(payload["limit_price"], field_name="limit_price")
            if payload.get("limit_price") is not None
            else None
        )
        stop_px = (
            to_decimal(payload["stop_price"], field_name="stop_price")
            if payload.get("stop_price") is not None
            else None
        )
        return OrderIntent(
            client_id=str(payload["client_id"]),
            idempotency_key=str(payload["idempotency_key"]),
            target_broker=target_broker,
            canonical_symbol=str(payload["canonical_symbol"]),
            side=side,
            quantity=qty,
            order_type=order_type,
            time_in_force=tif,
            limit_price=limit_px,
            stop_price=stop_px,
            expected_product_class=expected_pc,
            account_type=acct_type,
            short_sale=bool(payload.get("short_sale", False)),
            guaranteed_stop=bool(payload.get("guaranteed_stop", False)),
            correlation_id=payload.get("correlation_id"),
        )
    except GatewayError:
        raise
    except (KeyError, ValueError, TypeError) as exc:
        raise InvalidDecimalError(f"Invalid OrderIntent payload: {exc}") from exc


class GatewayHTTPRouter:
    """Framework-independent HTTP router usable directly in tests, stdlib HTTPServer, or FastAPI."""

    def __init__(self, gateway: UnifiedBrokerGateway) -> None:
        self.gateway = gateway

    def dispatch(
        self,
        method: str,
        raw_path: str,
        body: Optional[Dict[str, Any]] = None,
    ) -> Tuple[int, str, Any]:
        """Dispatch an HTTP request and return (status_code, content_type, response_payload)."""
        parsed = urlparse(raw_path)
        path = parsed.path.rstrip("/") or "/"
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        verb = method.upper()

        try:
            if verb == "GET" and path in ("/", "/dashboard"):
                return 200, "text/html; charset=utf-8", render_dashboard_html(self.gateway)
            if verb == "GET" and path == "/health":
                return 200, "application/json", self.gateway.health_snapshot()
            if verb == "GET" and path == "/openapi.json":
                return 200, "application/json", build_openapi_spec()
            if verb == "GET" and path == "/v1/capabilities":
                return 200, "application/json", {"capabilities": self.gateway.list_capabilities()}
            if verb == "GET" and path == "/v1/instruments":
                return 200, "application/json", {"instruments": self.gateway.list_instruments()}
            if verb == "GET" and path == "/v1/portfolio":
                return 200, "application/json", self.gateway.get_portfolio()
            if verb == "GET" and path == "/v1/circuit-breakers":
                return 200, "application/json", {"circuit_breakers": self.gateway.circuit_breakers.snapshot_all()}
            if verb == "GET" and path == "/v1/audit":
                broker = BrokerId(query["broker"].lower()) if "broker" in query else None
                corr = query.get("correlation_id")
                records = self.gateway.store.list_audit(correlation_id=corr, broker=broker)
                return 200, "application/json", {"audit": [r.to_dict() for r in records]}
            if verb == "GET" and path == "/v1/orders":
                broker = BrokerId(query["broker"].lower()) if "broker" in query else None
                state = OrderState(query["state"].upper()) if "state" in query else None
                orders = self.gateway.list_orders(broker=broker, state=state)
                return 200, "application/json", {"orders": [o.to_dict() for o in orders]}
            if verb == "POST" and path == "/v1/orders":
                intent = parse_order_intent(body or {})
                resp = self.gateway.submit_order(intent)
                return 200, "application/json", resp.to_dict()
            if verb == "GET" and path.startswith("/v1/orders/") and not path.endswith("/cancel"):
                order_id = path[len("/v1/orders/") :]
                order = self.gateway.get_order(order_id)
                fills = self.gateway.store.list_fills(order_id=order_id)
                return 200, "application/json", {
                    "order": order.to_dict(),
                    "fills": [f.to_dict() for f in fills],
                }
            if verb == "POST" and path.startswith("/v1/orders/") and path.endswith("/cancel"):
                order_id = path[len("/v1/orders/") : -len("/cancel")]
                order = self.gateway.cancel_order(order_id)
                return 200, "application/json", {"order": order.to_dict()}
            if verb == "POST" and path == "/v1/reconcile":
                payload = body or {}
                broker = BrokerId(payload["broker"].lower()) if payload.get("broker") else None
                report = self.gateway.reconcile(
                    broker=broker,
                    correlation_id=payload.get("correlation_id"),
                )
                return 200, "application/json", report.to_dict()
            if verb == "POST" and path == "/v1/faults":
                payload = body or {}
                if payload.get("action") == "clear":
                    broker = BrokerId(payload["broker"].lower()) if payload.get("broker") else None
                    return 200, "application/json", self.gateway.clear_faults(broker=broker)
                broker = BrokerId(str(payload["broker"]).lower())
                fault = FaultType(str(payload["fault"]).upper())
                res = self.gateway.inject_fault(
                    broker,
                    fault,
                    count=int(payload.get("count", 1)),
                    symbol=payload.get("symbol"),
                )
                return 200, "application/json", res
            return 404, "application/json", {"error_code": "NOT_FOUND", "message": f"No route for {verb} {path}"}
        except GatewayError as exc:
            return exc.http_status, "application/json", exc.to_dict()
        except ValueError as exc:
            return 422, "application/json", {"error_code": "VALIDATION_ERROR", "message": str(exc)}


def run_http_server(gateway: UnifiedBrokerGateway, *, host: str = "127.0.0.1", port: int = 8080) -> None:
    """Serve the Unified UK Broker Gateway HTTP API and dashboard using Python stdlib."""
    router = GatewayHTTPRouter(gateway)

    class _Handler(BaseHTTPRequestHandler):
        def _handle(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length) if length > 0 else b""
            body_json: Optional[Dict[str, Any]] = None
            if raw_body:
                try:
                    body_json = json.loads(raw_body.decode("utf-8"))
                except json.JSONDecodeError as exc:
                    self._send(400, "application/json", {"error_code": "INVALID_JSON", "message": str(exc)})
                    return
            status, ctype, payload = router.dispatch(self.command, self.path, body_json)
            self._send(status, ctype, payload)

        def _send(self, status: int, content_type: str, payload: Any) -> None:
            encoded = (
                payload.encode("utf-8")
                if isinstance(payload, str)
                else json.dumps(payload, indent=2).encode("utf-8")
            )
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:  # noqa: N802
            self._handle()

        def do_POST(self) -> None:  # noqa: N802
            self._handle()

        def log_message(self, fmt: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer((host, port), _Handler)
    print(f"Unified UK Broker Gateway listening on http://{host}:{port}/dashboard (OpenAPI: /openapi.json)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def create_fastapi_app(gateway: UnifiedBrokerGateway) -> Any:
    """Optional FastAPI application factory (requires `pip install .[api]`)."""
    try:
        from fastapi import FastAPI, Request
        from fastapi.responses import HTMLResponse, JSONResponse
    except ImportError as exc:
        raise RuntimeError(
            "FastAPI is an optional dependency. Install with `pip install '.[api]'` or use `run_http_server()`."
        ) from exc

    router = GatewayHTTPRouter(gateway)
    app = FastAPI(
        title="Unified UK Broker Gateway API",
        version="0.1.0",
        openapi_url=None,
    )

    async def _forward(request: Request) -> Any:
        body = None
        if request.method in ("POST", "PUT", "PATCH"):
            raw = await request.body()
            if raw:
                body = json.loads(raw.decode("utf-8"))
        full_path = request.url.path
        if request.url.query:
            full_path = f"{full_path}?{request.url.query}"
        status, ctype, payload = router.dispatch(request.method, full_path, body)
        if ctype.startswith("text/html"):
            return HTMLResponse(content=payload, status_code=status)
        return JSONResponse(content=payload, status_code=status)

    for route_path, methods in [
        ("/", ["GET"]),
        ("/dashboard", ["GET"]),
        ("/health", ["GET"]),
        ("/openapi.json", ["GET"]),
        ("/v1/capabilities", ["GET"]),
        ("/v1/instruments", ["GET"]),
        ("/v1/portfolio", ["GET"]),
        ("/v1/circuit-breakers", ["GET"]),
        ("/v1/audit", ["GET"]),
        ("/v1/orders", ["GET", "POST"]),
        ("/v1/orders/{order_id}", ["GET"]),
        ("/v1/orders/{order_id}/cancel", ["POST"]),
        ("/v1/reconcile", ["POST"]),
        ("/v1/faults", ["POST"]),
    ]:
        app.add_api_route(route_path, _forward, methods=methods)
    return app
