"""HTTP / FastAPI adapter exposing composable screening, ranking, lineage, snapshots, alerts, and CSV export.

Includes both:
1. Transport-agnostic `ScannerAPIHandlers` usable directly in unit tests or stdlib HTTP servers
   without requiring FastAPI.
2. `create_fastapi_app(...)` factory for full OpenAPI / FastAPI + Uvicorn deployment when
   `pip install -e ".[api]"` is installed.
"""

from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from uk_equity_scanner.adapters.csv_export import render_screening_csv
from uk_equity_scanner.adapters.dashboard_html import render_dashboard_html
from uk_equity_scanner.application.scanner_service import EquityScannerService
from uk_equity_scanner.domain.dsl import DSLSyntaxError
from uk_equity_scanner.domain.models import AlertRule, parse_utc_timestamp

DEFAULT_AS_OF = "2026-03-10T15:30:00Z"


class ScannerAPIHandlers:
    """Framework-agnostic endpoint handlers returning (status_code, content_type, body)."""

    def __init__(
        self,
        service: EquityScannerService,
        alert_rules: Optional[List[AlertRule]] = None,
        default_as_of: str = DEFAULT_AS_OF,
    ) -> None:
        self.service = service
        self.alert_rules = alert_rules or []
        self.default_as_of = default_as_of

    def health(self) -> Tuple[int, str, Dict[str, Any]]:
        return (
            200,
            "application/json",
            {
                "status": "ok",
                "mode": self.service.config.mode,
                "config_version": self.service.config.config_version,
                "data_licence": self.service.config.default_licence,
            },
        )

    def screen(self, payload: Dict[str, Any]) -> Tuple[int, str, Dict[str, Any]]:
        try:
            as_of = parse_utc_timestamp(str(payload.get("as_of", self.default_as_of)))
            result = self.service.screen(
                as_of=as_of,
                dsl=str(payload.get("dsl", "")),
                filter_spec=payload.get("filter_spec"),
                sort_by=str(payload.get("sort_by", "adv_value_gbp_20d")),
                sort_dir=str(payload.get("sort_dir", "desc")),
                limit=int(payload["limit"]) if payload.get("limit") is not None else None,
                offset=int(payload.get("offset", 0)),
                persist_snapshot=bool(payload.get("persist_snapshot", True)),
                correlation_id=payload.get("correlation_id"),
            )
            return 200, "application/json", result.to_dict()
        except (DSLSyntaxError, ValueError) as exc:
            return 400, "application/json", {"error": str(exc)}

    def export_csv(self, payload: Dict[str, Any]) -> Tuple[int, str, str]:
        try:
            as_of = parse_utc_timestamp(str(payload.get("as_of", self.default_as_of)))
            result = self.service.screen(
                as_of=as_of,
                dsl=str(payload.get("dsl", "")),
                sort_by=str(payload.get("sort_by", "adv_value_gbp_20d")),
                sort_dir=str(payload.get("sort_dir", "desc")),
                persist_snapshot=False,
            )
            return 200, "text/csv; charset=utf-8", render_screening_csv(result)
        except (DSLSyntaxError, ValueError) as exc:
            return 400, "application/json", json.dumps({"error": str(exc)})

    def lineage(self, identifier: str, as_of_str: Optional[str] = None) -> Tuple[int, str, Dict[str, Any]]:
        try:
            as_of = parse_utc_timestamp(as_of_str or self.default_as_of)
            record = self.service.get_instrument_lineage(identifier, as_of=as_of)
            if record is None:
                return 404, "application/json", {"error": f"Instrument {identifier!r} not found"}
            return 200, "application/json", record
        except ValueError as exc:
            return 400, "application/json", {"error": str(exc)}

    def snapshots(self, limit: int = 50) -> Tuple[int, str, Dict[str, Any]]:
        return 200, "application/json", {"snapshots": self.service.store.list_snapshots(limit=limit)}

    def alerts(self, rule_id: Optional[str] = None, isin: Optional[str] = None) -> Tuple[int, str, Dict[str, Any]]:
        return (
            200,
            "application/json",
            {"alerts": self.service.store.list_alerts(rule_id=rule_id, isin=isin)},
        )

    def run_alerts(self, payload: Dict[str, Any]) -> Tuple[int, str, Dict[str, Any]]:
        try:
            as_of = parse_utc_timestamp(str(payload.get("as_of", self.default_as_of)))
            summary = self.service.run_alert_scan(
                self.alert_rules,
                as_of=as_of,
                correlation_id=payload.get("correlation_id"),
            )
            return 200, "application/json", summary.to_dict()
        except ValueError as exc:
            return 400, "application/json", {"error": str(exc)}

    def dashboard(self, dsl: str = "", as_of_str: Optional[str] = None) -> Tuple[int, str, str]:
        as_of = parse_utc_timestamp(as_of_str or self.default_as_of)
        result = self.service.screen(as_of=as_of, dsl=dsl, persist_snapshot=False)
        alerts = self.service.store.list_alerts(limit=100)
        return 200, "text/html; charset=utf-8", render_dashboard_html(result, alerts)


def create_fastapi_app(
    service: EquityScannerService,
    alert_rules: Optional[List[AlertRule]] = None,
    default_as_of: str = DEFAULT_AS_OF,
) -> Any:
    """Create a FastAPI app if FastAPI is installed (`pip install -e '.[api]'`)."""
    try:
        from fastapi import FastAPI, Query, Request  # type: ignore
        from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse  # type: ignore
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise RuntimeError(
            "FastAPI is not installed. Install optional api extra: pip install -e '.[api]'"
        ) from exc

    handlers = ScannerAPIHandlers(service, alert_rules=alert_rules, default_as_of=default_as_of)
    app = FastAPI(title="UK Equity Market Scanner API", version="0.1.0")

    @app.get("/health")
    def get_health() -> JSONResponse:
        code, _, body = handlers.health()
        return JSONResponse(status_code=code, content=body)

    @app.post("/screen")
    async def post_screen(request: Request) -> JSONResponse:
        payload = await request.json()
        code, _, body = handlers.screen(payload)
        return JSONResponse(status_code=code, content=body)

    @app.get("/screen")
    def get_screen(
        dsl: str = "",
        sort_by: str = "adv_value_gbp_20d",
        sort_dir: str = "desc",
        limit: Optional[int] = None,
        as_of: str = default_as_of,
    ) -> JSONResponse:
        code, _, body = handlers.screen(
            {"dsl": dsl, "sort_by": sort_by, "sort_dir": sort_dir, "limit": limit, "as_of": as_of}
        )
        return JSONResponse(status_code=code, content=body)

    @app.get("/export/csv")
    def get_export_csv(
        dsl: str = "",
        sort_by: str = "adv_value_gbp_20d",
        sort_dir: str = "desc",
        as_of: str = default_as_of,
    ) -> PlainTextResponse:
        code, ctype, body = handlers.export_csv(
            {"dsl": dsl, "sort_by": sort_by, "sort_dir": sort_dir, "as_of": as_of}
        )
        return PlainTextResponse(status_code=code, content=body, media_type=ctype)

    @app.get("/lineage/{identifier}")
    def get_lineage(identifier: str, as_of: str = default_as_of) -> JSONResponse:
        code, _, body = handlers.lineage(identifier, as_of_str=as_of)
        return JSONResponse(status_code=code, content=body)

    @app.get("/snapshots")
    def get_snapshots(limit: int = Query(default=50, ge=1, le=500)) -> JSONResponse:
        code, _, body = handlers.snapshots(limit=limit)
        return JSONResponse(status_code=code, content=body)

    @app.get("/alerts")
    def get_alerts(rule_id: Optional[str] = None, isin: Optional[str] = None) -> JSONResponse:
        code, _, body = handlers.alerts(rule_id=rule_id, isin=isin)
        return JSONResponse(status_code=code, content=body)

    @app.post("/alerts/scan")
    async def post_alerts_scan(request: Request) -> JSONResponse:
        payload = await request.json()
        code, _, body = handlers.run_alerts(payload)
        return JSONResponse(status_code=code, content=body)

    @app.get("/", response_class=HTMLResponse)
    def get_dashboard(dsl: str = "", as_of: str = default_as_of) -> HTMLResponse:
        code, _, body = handlers.dashboard(dsl=dsl, as_of_str=as_of)
        return HTMLResponse(status_code=code, content=body)

    return app


def run_stdlib_http_server(
    service: EquityScannerService,
    alert_rules: Optional[List[AlertRule]] = None,
    *,
    host: str = "127.0.0.1",
    port: int = 8080,
    default_as_of: str = DEFAULT_AS_OF,
) -> None:
    """Zero-dependency local HTTP server exposing dashboard, /screen, /lineage, /alerts, /export/csv."""
    handlers = ScannerAPIHandlers(service, alert_rules=alert_rules, default_as_of=default_as_of)

    class _Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, content_type: str, body: Any) -> None:
            raw = body.encode("utf-8") if isinstance(body, str) else json.dumps(body, indent=2).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            qs = {k: v[0] for k, v in parse_qs(parsed.query).items()}
            if parsed.path == "/":
                self._send(*handlers.dashboard(dsl=qs.get("dsl", ""), as_of_str=qs.get("as_of")))
            elif parsed.path == "/health":
                self._send(*handlers.health())
            elif parsed.path == "/screen":
                self._send(*handlers.screen(qs))
            elif parsed.path == "/export/csv":
                self._send(*handlers.export_csv(qs))
            elif parsed.path == "/snapshots":
                self._send(*handlers.snapshots(limit=int(qs.get("limit", "50"))))
            elif parsed.path == "/alerts":
                self._send(*handlers.alerts(rule_id=qs.get("rule_id"), isin=qs.get("isin")))
            elif parsed.path.startswith("/lineage/"):
                ident = parsed.path[len("/lineage/") :]
                self._send(*handlers.lineage(ident, as_of_str=qs.get("as_of")))
            else:
                self._send(HTTPStatus.NOT_FOUND, "application/json", {"error": "Not found"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            payload = json.loads(raw.decode("utf-8"))
            if self.path == "/screen":
                self._send(*handlers.screen(payload))
            elif self.path == "/alerts/scan":
                self._send(*handlers.run_alerts(payload))
            else:
                self._send(HTTPStatus.NOT_FOUND, "application/json", {"error": "Not found"})

    server = HTTPServer((host, port), _Handler)
    print(f"Serving UK Equity Market Scanner at http://{host}:{port} (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
