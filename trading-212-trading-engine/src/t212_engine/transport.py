"""Transport abstraction separating Trading 212 domain logic from HTTP I/O."""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, Mapping, Optional, Protocol

from t212_engine.errors import AmbiguousOrderOutcomeError, TransportError
from t212_engine.security import validate_demo_base_url

try:
    import httpx  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - optional dependency
    httpx = None  # type: ignore[assignment]


@dataclass(frozen=True)
class HttpResponse:
    status_code: int
    headers: Dict[str, str] = field(default_factory=dict)
    body: bytes = b""

    def json(self) -> Any:
        if not self.body:
            return None
        return json.loads(self.body.decode("utf-8"))

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


class HttpTransport(Protocol):
    """Protocol implemented by both the offline demo broker and live-demo HTTP transport."""

    def send(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        json_body: Optional[Dict[str, Any]] = None,
        timeout_seconds: float = 10.0,
    ) -> HttpResponse: ...


class DemoHttpTransport:
    """External HTTP transport strictly restricted to https://demo.trading212.com.

    Uses `httpx` when available and falls back to Python stdlib `urllib.request`.
    """

    def __init__(self, *, base_url: str = "https://demo.trading212.com") -> None:
        self.base_url = validate_demo_base_url(base_url)

    def send(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        json_body: Optional[Dict[str, Any]] = None,
        timeout_seconds: float = 10.0,
    ) -> HttpResponse:
        # Enforce allowlist on every outbound URL (including pagination links).
        validate_demo_base_url(url)

        req_headers = dict(headers)
        req_headers.setdefault("Accept", "application/json")
        if json_body is not None:
            req_headers.setdefault("Content-Type", "application/json")

        if httpx is not None:
            return self._send_httpx(
                method,
                url,
                headers=req_headers,
                json_body=json_body,
                timeout_seconds=timeout_seconds,
            )
        return self._send_urllib(
            method,
            url,
            headers=req_headers,
            json_body=json_body,
            timeout_seconds=timeout_seconds,
        )

    def _send_httpx(
        self,
        method: str,
        url: str,
        *,
        headers: Dict[str, str],
        json_body: Optional[Dict[str, Any]],
        timeout_seconds: float,
    ) -> HttpResponse:
        try:
            with httpx.Client(timeout=timeout_seconds, follow_redirects=False) as client:
                resp = client.request(method.upper(), url, headers=headers, json=json_body)
            return HttpResponse(
                status_code=resp.status_code,
                headers={k.lower(): v for k, v in resp.headers.items()},
                body=resp.content,
            )
        except (httpx.TimeoutException, httpx.RemoteProtocolError, httpx.ReadError) as exc:
            raise AmbiguousOrderOutcomeError(
                f"Ambiguous HTTP transport failure on {method} {url}: {exc}",
                reason="http_timeout_or_reset",
            ) from exc
        except httpx.HTTPError as exc:
            raise TransportError(f"HTTP transport error on {method} {url}: {exc}") from exc

    def _send_urllib(
        self,
        method: str,
        url: str,
        *,
        headers: Dict[str, str],
        json_body: Optional[Dict[str, Any]],
        timeout_seconds: float,
    ) -> HttpResponse:
        data = json.dumps(json_body).encode("utf-8") if json_body is not None else None
        request = urllib.request.Request(url=url, data=data, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(request, timeout=timeout_seconds) as resp:
                return HttpResponse(
                    status_code=resp.status,
                    headers={k.lower(): v for k, v in resp.headers.items()},
                    body=resp.read(),
                )
        except urllib.error.HTTPError as exc:
            body = exc.read() if exc.fp is not None else b""
            hdrs = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
            return HttpResponse(status_code=exc.code, headers=hdrs, body=body)
        except (socket.timeout, TimeoutError, ConnectionResetError, BrokenPipeError) as exc:
            raise AmbiguousOrderOutcomeError(
                f"Ambiguous socket timeout/reset on {method} {url}: {exc}",
                reason="socket_timeout_or_reset",
            ) from exc
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, (socket.timeout, TimeoutError)):
                raise AmbiguousOrderOutcomeError(
                    f"Ambiguous URL timeout on {method} {url}: {exc.reason}",
                    reason="url_timeout",
                ) from exc
            raise TransportError(f"HTTP transport error on {method} {url}: {exc}") from exc
