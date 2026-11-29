"""Zero-dependency stdlib HTTP JSON API server and pure in-process router for offline usage."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from typing import Dict, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from gilt_analytics.api.handlers import GiltAPIHandlers


def dispatch_http_request(
    handlers: GiltAPIHandlers,
    method: str,
    raw_path: str,
    body_bytes: bytes = b"",
) -> Tuple[int, Dict[str, object]]:
    """Route an HTTP method, path+query, and raw JSON body to GiltAPIHandlers."""
    parsed = urlparse(raw_path)
    qs = parse_qs(parsed.query)
    verb = method.upper()

    if verb == "GET":
        if parsed.path == "/health":
            return handlers.health()
        if parsed.path == "/gilts":
            inc = qs.get("include_unsupported", ["false"])[0].lower() == "true"
            return handlers.list_gilts(include_unsupported=inc)
        if parsed.path == "/curve":
            source = qs.get("source", ["boe"])[0]
            interp = qs.get("interpolation", [None])[0]
            return handlers.get_curve(source=source, interpolation=interp)
        return 404, {"error": f"Not found: {parsed.path}"}

    if verb == "POST":
        try:
            body = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return 400, {"error": f"Invalid JSON body: {exc}", "error_type": "ValidationError"}

        if parsed.path == "/price":
            return handlers.price_gilt(body)
        if parsed.path == "/scenarios":
            return handlers.run_scenarios(body)
        return 404, {"error": f"Not found: {parsed.path}"}

    return 405, {"error": f"Method not allowed: {verb}"}


def create_http_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    handlers: Optional[GiltAPIHandlers] = None,
) -> HTTPServer:
    """Create a configured stdlib HTTPServer bound to GiltAPIHandlers."""
    api = handlers if handlers is not None else GiltAPIHandlers()

    class RequestHandler(BaseHTTPRequestHandler):
        def _send_json(self, status: int, payload: dict) -> None:
            encoded = json.dumps(payload, indent=2).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:
            status, data = dispatch_http_request(api, "GET", self.path)
            self._send_json(status, data)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b""
            status, data = dispatch_http_request(api, "POST", self.path, raw)
            self._send_json(status, data)

        def log_message(self, format: str, *args: object) -> None:
            return

    return HTTPServer((host, port), RequestHandler)
