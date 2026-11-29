"""Session token manager with demo-only URL allowlist and credential redaction."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Dict, Optional, Protocol

from .config import DemoAllowlist, DemoCredentials, SessionConfig
from .errors import AuthenticationError
from .types import ClockFn, format_utc, utc_now


@dataclass(frozen=True)
class SessionToken:
    """Represents an authenticated IG demo session (OAuth v3 or CST/X-SECURITY-TOKEN v2)."""

    session_id: str
    account_id: str
    auth_mode: str
    lightstreamer_endpoint: str
    issued_at_utc: datetime
    expires_at_utc: datetime
    access_token: Optional[str] = None
    refresh_token: Optional[str] = None
    cst: Optional[str] = None
    security_token: Optional[str] = None

    def __repr__(self) -> str:
        return (
            f"SessionToken(session_id={self.session_id!r}, account_id={self.account_id!r}, "
            f"auth_mode={self.auth_mode!r}, expires_at_utc={format_utc(self.expires_at_utc)!r}, "
            f"tokens='***REDACTED***')"
        )

    __str__ = __repr__

    def is_expired(self, now: datetime, skew_seconds: int = 0) -> bool:
        return now >= (self.expires_at_utc - timedelta(seconds=skew_seconds))

    def redacted_summary(self) -> Dict[str, str]:
        return {
            "session_id": self.session_id,
            "account_id": self.account_id,
            "auth_mode": self.auth_mode,
            "lightstreamer_endpoint": self.lightstreamer_endpoint,
            "issued_at_utc": format_utc(self.issued_at_utc),
            "expires_at_utc": format_utc(self.expires_at_utc),
        }


class AuthBackend(Protocol):
    """Port for issuing and refreshing demo session tokens."""

    def create_session(
        self,
        base_url: str,
        auth_mode: str,
        credentials: Optional[DemoCredentials],
        now: datetime,
        ttl_seconds: int,
    ) -> SessionToken:
        ...

    def refresh_session(
        self,
        base_url: str,
        token: SessionToken,
        now: datetime,
        ttl_seconds: int,
    ) -> SessionToken:
        ...


class MockAuthBackend:
    """Offline deterministic demo auth backend requiring no external credentials."""

    def __init__(
        self,
        account_id: str = "DEMO-CFD-001",
        lightstreamer_endpoint: str = "mock://demo-apd.marketdatasystems.com",
        fail_next_login: bool = False,
        fail_next_refresh: bool = False,
    ) -> None:
        self.account_id = account_id
        self.lightstreamer_endpoint = lightstreamer_endpoint
        self.fail_next_login = fail_next_login
        self.fail_next_refresh = fail_next_refresh
        self.login_count = 0
        self.refresh_count = 0

    def create_session(
        self,
        base_url: str,
        auth_mode: str,
        credentials: Optional[DemoCredentials],
        now: datetime,
        ttl_seconds: int,
    ) -> SessionToken:
        if self.fail_next_login:
            self.fail_next_login = False
            raise AuthenticationError("Simulated demo login failure")
        self.login_count += 1
        session_id = f"sess-demo-{self.login_count:04d}"
        expires = now + timedelta(seconds=ttl_seconds)
        if auth_mode == "cst_v2":
            return SessionToken(
                session_id=session_id,
                account_id=self.account_id,
                auth_mode="cst_v2",
                lightstreamer_endpoint=self.lightstreamer_endpoint,
                issued_at_utc=now,
                expires_at_utc=expires,
                cst=f"mock-cst-{secrets.token_hex(8)}",
                security_token=f"mock-xst-{secrets.token_hex(8)}",
            )
        return SessionToken(
            session_id=session_id,
            account_id=self.account_id,
            auth_mode="oauth_v3",
            lightstreamer_endpoint=self.lightstreamer_endpoint,
            issued_at_utc=now,
            expires_at_utc=expires,
            access_token=f"mock-oauth-access-{secrets.token_hex(8)}",
            refresh_token=f"mock-oauth-refresh-{secrets.token_hex(8)}",
        )

    def refresh_session(
        self,
        base_url: str,
        token: SessionToken,
        now: datetime,
        ttl_seconds: int,
    ) -> SessionToken:
        if self.fail_next_refresh:
            self.fail_next_refresh = False
            raise AuthenticationError("Simulated demo token refresh failure")
        self.refresh_count += 1
        expires = now + timedelta(seconds=ttl_seconds)
        if token.auth_mode == "cst_v2":
            return SessionToken(
                session_id=f"{token.session_id}-r{self.refresh_count}",
                account_id=token.account_id,
                auth_mode="cst_v2",
                lightstreamer_endpoint=token.lightstreamer_endpoint,
                issued_at_utc=now,
                expires_at_utc=expires,
                cst=f"mock-cst-{secrets.token_hex(8)}",
                security_token=f"mock-xst-{secrets.token_hex(8)}",
            )
        return SessionToken(
            session_id=f"{token.session_id}-r{self.refresh_count}",
            account_id=token.account_id,
            auth_mode="oauth_v3",
            lightstreamer_endpoint=token.lightstreamer_endpoint,
            issued_at_utc=now,
            expires_at_utc=expires,
            access_token=f"mock-oauth-access-{secrets.token_hex(8)}",
            refresh_token=token.refresh_token,
        )


def redact_headers(headers: Dict[str, str]) -> Dict[str, str]:
    """Return a copy of HTTP headers with all secret tokens redacted for safe logging."""
    sensitive = {
        "x-ig-api-key",
        "authorization",
        "cst",
        "x-security-token",
        "password",
    }
    return {
        k: ("***REDACTED***" if k.lower() in sensitive else v)
        for k, v in headers.items()
    }


class SessionTokenManager:
    """Manages IG demo session authentication, URL allowlist checks, and proactive refresh."""

    def __init__(
        self,
        base_url: str,
        allowlist: DemoAllowlist,
        session_config: SessionConfig,
        backend: AuthBackend,
        credentials: Optional[DemoCredentials] = None,
        clock: ClockFn = utc_now,
    ) -> None:
        self.base_url = allowlist.validate_url(base_url)
        self.allowlist = allowlist
        self.session_config = session_config
        self.backend = backend
        self.credentials = credentials
        self._clock = clock
        self._current_token: Optional[SessionToken] = None

    @property
    def current_token(self) -> Optional[SessionToken]:
        return self._current_token

    def login(self) -> SessionToken:
        self.allowlist.validate_url(self.base_url)
        now = self._clock()
        token = self.backend.create_session(
            base_url=self.base_url,
            auth_mode=self.session_config.auth_mode,
            credentials=self.credentials,
            now=now,
            ttl_seconds=self.session_config.token_ttl_seconds,
        )
        self.allowlist.validate_url(token.lightstreamer_endpoint)
        self._current_token = token
        return token

    def ensure_valid_token(self) -> SessionToken:
        """Return an active token, logging in or refreshing proactively when near expiry."""
        now = self._clock()
        if self._current_token is None:
            return self.login()
        if self._current_token.is_expired(now, skew_seconds=self.session_config.refresh_skew_seconds):
            refreshed = self.backend.refresh_session(
                base_url=self.base_url,
                token=self._current_token,
                now=now,
                ttl_seconds=self.session_config.token_ttl_seconds,
            )
            self.allowlist.validate_url(refreshed.lightstreamer_endpoint)
            self._current_token = refreshed
        return self._current_token

    def auth_headers(self, api_version: str = "2") -> Dict[str, str]:
        """Build authenticated IG REST headers for outbound calls."""
        token = self.ensure_valid_token()
        headers: Dict[str, str] = {
            "Accept": "application/json; charset=UTF-8",
            "Content-Type": "application/json; charset=UTF-8",
            "Version": api_version,
            "IG-ACCOUNT-ID": token.account_id,
        }
        if self.credentials is not None:
            headers["X-IG-API-KEY"] = self.credentials.api_key
        if token.auth_mode == "cst_v2":
            if not (token.cst and token.security_token):
                raise AuthenticationError("CST/X-SECURITY-TOKEN missing from v2 session")
            headers["CST"] = token.cst
            headers["X-SECURITY-TOKEN"] = token.security_token
        else:
            if not token.access_token:
                raise AuthenticationError("OAuth access token missing from v3 session")
            headers["Authorization"] = f"Bearer {token.access_token}"
        return headers

    def logout(self) -> None:
        self._current_token = None
