"""Zero-dependency stdlib HTTP server exposing ComplianceApiRouter locally."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, Tuple
from urllib.parse import parse_qs, urlparse

from compliance_agent.api.handlers import ComplianceApiRouter
from compliance_agent.services.compliance_service import ComplianceService


def create_stdlib_server(
    service: ComplianceService,
    host: str = "127.0.0.1",
    port: int = 8015,
) -> ThreadingHTTPServer:
    """Create a local ThreadingHTTPServer backed by ComplianceApiRouter."""
    router = ComplianceApiRouter(service)

    class _Handler(BaseHTTPRequestHandler):
        def _handle(self, method: str) -> None:
            parsed = urlparse(self.path)
            query: Dict[str, str] = {
                k: v[0] for k, v in parse_qs(parsed.query).items() if v
            }
            body = None
            content_len = int(self.headers.get("Content-Length", "0") or "0")
            if content_len > 0:
                raw_bytes = self.rfile.read(content_len)
                try:
                    body = json.loads(raw_bytes.decode("utf-8"))
                except json.JSONDecodeError:
                    self._send_json(400, {"error": "Invalid JSON request body"})
                    return

            status, response_body = router.dispatch(
                method=method,
                path=parsed.path,
                body=body,
                query=query,
            )
            self._send_json(status, response_body)

        def _send_json(self, status: int, data: Dict) -> None:
            encoded = json.dumps(data, sort_keys=True).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:  # noqa: N802
            self._handle("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._handle("POST")

        def log_message(self, format: str, *args: Tuple) -> None:  # noqa: A002
            return

    return ThreadingHTTPServer((host, port), _Handler)
