"""Zero-dependency stdlib HTTP JSON API server mirroring the FastAPI endpoints."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional
from urllib.parse import urlparse

from options_engine.api.handlers import ApiRouter
from options_engine.service import PricingService


def create_stdlib_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    service: Optional[PricingService] = None,
) -> ThreadingHTTPServer:
    """Create a ThreadingHTTPServer exposing all JSON pricing routes without third-party dependencies."""
    router = ApiRouter(service=service)

    class OptionsRequestHandler(BaseHTTPRequestHandler):
        def _send_json(self, status_code: int, payload: dict) -> None:
            encoded = json.dumps(payload, indent=2).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            corr_id = self.headers.get("X-Correlation-Id")
            status, payload = router.dispatch("GET", parsed.path, correlation_id=corr_id)
            self._send_json(status, payload)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            corr_id = self.headers.get("X-Correlation-Id")
            content_length = int(self.headers.get("Content-Length", "0"))
            raw_bytes = self.rfile.read(content_length) if content_length > 0 else b"{}"
            try:
                body = json.loads(raw_bytes.decode("utf-8"))
            except json.JSONDecodeError as exc:
                self._send_json(
                    400,
                    {"error_code": "INVALID_JSON", "message": f"Malformed JSON body: {exc}"},
                )
                return
            status, payload = router.dispatch("POST", parsed.path, body=body, correlation_id=corr_id)
            self._send_json(status, payload)

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            # Silence default stderr spam during tests and clean CLI output
            return

    return ThreadingHTTPServer((host, port), OptionsRequestHandler)


def run_stdlib_server(host: str = "127.0.0.1", port: int = 8000, service: Optional[PricingService] = None) -> None:
    server = create_stdlib_server(host=host, port=port, service=service)
    print(f"European Options Pricing Engine HTTP API listening on http://{host}:{port} (offline simulation mode)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
