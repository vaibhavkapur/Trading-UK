"""Demo host allowlist, HTTP Basic auth encoding, and credential redaction."""

from __future__ import annotations

import base64
import os
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional
from urllib.parse import urlparse

from t212_engine.errors import CredentialsMissingError, HostNotAllowedError

ALLOWED_DEMO_HOSTS = frozenset({"demo.trading212.com"})
BLOCKED_LIVE_HOSTS = frozenset({"live.trading212.com"})
REDACTED_VALUE = "***REDACTED***"

SENSITIVE_KEY_TOKENS = (
    "authorization",
    "api_key",
    "apikey",
    "api_secret",
    "secret",
    "token",
    "password",
    "passwd",
    "credential",
)


def validate_demo_base_url(base_url: str) -> str:
    """Validate that base_url strictly targets the Trading 212 demo host over HTTPS.

    Rejects live.trading212.com, non-HTTPS schemes, credentials embedded in URLs,
    non-standard hosts, and lookalike subdomains.
    """
    if not base_url or not isinstance(base_url, str):
        raise HostNotAllowedError("Base URL must be a non-empty HTTPS URL for demo.trading212.com.")

    parsed = urlparse(base_url.strip())
    if parsed.scheme.lower() != "https":
        raise HostNotAllowedError(
            f"Only HTTPS is permitted for Trading 212 demo access; got scheme {parsed.scheme!r}."
        )
    if parsed.username or parsed.password:
        raise HostNotAllowedError("Credentials must not be embedded in the base URL.")

    hostname = (parsed.hostname or "").lower()
    if hostname in BLOCKED_LIVE_HOSTS:
        raise HostNotAllowedError(
            "Trading 212 live host (live.trading212.com) is explicitly disabled in this engine."
        )
    if hostname not in ALLOWED_DEMO_HOSTS:
        raise HostNotAllowedError(
            f"Host {hostname!r} is not in the Trading 212 demo allowlist {sorted(ALLOWED_DEMO_HOSTS)}."
        )
    if parsed.port is not None and parsed.port != 443:
        raise HostNotAllowedError(f"Non-standard port {parsed.port} is not allowed for demo host.")

    clean_path = parsed.path.rstrip("/")
    return f"https://{hostname}{clean_path}"


@dataclass(frozen=True)
class Trading212Credentials:
    """Trading 212 API key and secret loaded exclusively from environment variables.

    Per current Trading 212 API documentation, authentication uses HTTP Basic Auth
    encoded as `Basic base64(api_key:api_secret)`.
    """

    api_key: str
    api_secret: str

    def __repr__(self) -> str:
        return (
            f"Trading212Credentials(api_key={REDACTED_VALUE!r}, "
            f"api_secret={REDACTED_VALUE!r})"
        )

    def authorization_header(self) -> str:
        raw = f"{self.api_key}:{self.api_secret}".encode("utf-8")
        encoded = base64.b64encode(raw).decode("ascii")
        return f"Basic {encoded}"

    @classmethod
    def from_env(
        cls,
        *,
        env: Optional[Mapping[str, str]] = None,
        key_var: str = "T212_API_KEY",
        secret_var: str = "T212_API_SECRET",
    ) -> "Trading212Credentials":
        source = env if env is not None else os.environ
        api_key = (source.get(key_var) or "").strip()
        api_secret = (source.get(secret_var) or "").strip()
        if not api_key or not api_secret:
            raise CredentialsMissingError(
                f"External demo mode requires both {key_var} and {secret_var} environment variables. "
                "Use mode='offline' (default) to run without credentials."
            )
        return cls(api_key=api_key, api_secret=api_secret)


def redact_secrets(payload: Any) -> Any:
    """Recursively scrub credentials and Authorization headers from logs and audit records."""
    if isinstance(payload, Mapping):
        sanitized: Dict[str, Any] = {}
        for key, value in payload.items():
            key_lower = str(key).lower()
            if any(token in key_lower for token in SENSITIVE_KEY_TOKENS):
                sanitized[str(key)] = REDACTED_VALUE
            else:
                sanitized[str(key)] = redact_secrets(value)
        return sanitized
    if isinstance(payload, list):
        return [redact_secrets(item) for item in payload]
    if isinstance(payload, tuple):
        return [redact_secrets(item) for item in payload]
    if isinstance(payload, str):
        if payload.startswith("Basic ") or payload.startswith("Bearer "):
            return REDACTED_VALUE
        return payload
    return payload
