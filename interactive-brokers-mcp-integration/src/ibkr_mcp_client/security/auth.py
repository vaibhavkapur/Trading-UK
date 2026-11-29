"""User-mediated authorisation and least-privilege read-only session enforcement."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import os
from typing import Callable, Mapping, Optional, Tuple

from ibkr_mcp_client.audit import redact_secrets
from ibkr_mcp_client.config import AuthConfig


class AuthorizationError(PermissionError):
    """Raised when user-mediated authorisation is missing, expired, unconsented, or over-scoped."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"[{reason_code}] {redact_secrets(message)}")


@dataclass(frozen=True)
class AuthSession:
    """Short-lived, user-consented read-only authorisation session."""

    principal: str
    scopes: Tuple[str, ...]
    issued_at_utc: datetime
    expires_at_utc: datetime
    user_consented: bool
    read_only_confirmed: bool
    _token: str = ""

    def authorization_header(self) -> str:
        """Return Authorization header only for direct transport use; never log this value."""
        if not self._token:
            raise AuthorizationError(
                "MISSING_CREDENTIAL",
                "Read-only access denied: session contains no bearer token.",
            )
        return f"Bearer {self._token}"

    def __repr__(self) -> str:
        return (
            f"AuthSession(principal={self.principal!r}, scopes={self.scopes!r}, "
            f"expires_at_utc={self.expires_at_utc.isoformat()!r}, "
            f"user_consented={self.user_consented!r}, token='[REDACTED]')"
        )


class UserMediatedAuthorizer:
    """Validates user-mediated consent, token freshness, and least-privilege read-only scopes."""

    def __init__(
        self,
        auth_config: AuthConfig,
        clock: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self._config = auth_config
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def create_offline_demo_session(
        self,
        principal: str = "local-demo-user",
        now_utc: Optional[datetime] = None,
        scopes: Optional[Tuple[str, ...]] = None,
        user_consented: bool = True,
        ttl_seconds: Optional[int] = None,
    ) -> AuthSession:
        """Issue a synthetic local session for offline fixture replay (no real credentials)."""
        now = (now_utc or self._clock()).astimezone(timezone.utc)
        ttl = self._config.session_ttl_seconds if ttl_seconds is None else ttl_seconds
        granted = scopes if scopes is not None else self._config.required_scopes
        return AuthSession(
            principal=principal,
            scopes=tuple(granted),
            issued_at_utc=now,
            expires_at_utc=now + timedelta(seconds=ttl),
            user_consented=user_consented,
            read_only_confirmed=True,
            _token="offline-synthetic-session",
        )

    def create_session_from_env(
        self,
        principal: str,
        granted_scopes: Tuple[str, ...],
        consent_callback: Callable[[str, Tuple[str, ...]], bool],
        env: Optional[Mapping[str, str]] = None,
        issued_at_utc: Optional[datetime] = None,
        expires_at_utc: Optional[datetime] = None,
    ) -> AuthSession:
        """Build a session from an environment variable only after explicit user consent."""
        source_env = env if env is not None else os.environ
        token = source_env.get(self._config.token_env_var, "").strip()
        if not token:
            raise AuthorizationError(
                "MISSING_AUTH_TOKEN",
                f"Read-only access denied: environment variable '{self._config.token_env_var}' is not set. "
                "Complete IBKR's user-mediated sign-in flow and provide a short-lived read-only token outside prompts and Git.",
            )

        consented = bool(consent_callback(principal, granted_scopes))
        now = (issued_at_utc or self._clock()).astimezone(timezone.utc)
        exp = (
            expires_at_utc.astimezone(timezone.utc)
            if expires_at_utc is not None
            else now + timedelta(seconds=self._config.session_ttl_seconds)
        )
        session = AuthSession(
            principal=principal,
            scopes=tuple(granted_scopes),
            issued_at_utc=now,
            expires_at_utc=exp,
            user_consented=consented,
            read_only_confirmed=not any(s in self._config.forbidden_scopes for s in granted_scopes),
            _token=token,
        )
        self.validate(session)
        return session

    def validate(self, session: Optional[AuthSession], now_utc: Optional[datetime] = None) -> None:
        """Enforce user consent, non-expiry, required read scopes, and absence of write scopes."""
        if session is None:
            raise AuthorizationError(
                "MISSING_SESSION",
                "Read-only access denied: no active user-mediated authorisation session.",
            )

        if self._config.require_user_mediated_consent and not session.user_consented:
            raise AuthorizationError(
                "CONSENT_REQUIRED",
                "Read-only access denied: explicit user-mediated authorisation consent was not granted.",
            )

        now = (now_utc or self._clock()).astimezone(timezone.utc)
        if session.expires_at_utc <= now:
            raise AuthorizationError(
                "EXPIRED_SESSION",
                f"Read-only access denied: authorisation session expired at {session.expires_at_utc.strftime('%Y-%m-%dT%H:%M:%SZ')}. "
                "Re-authorise interactively to continue in read-only mode.",
            )

        granted = set(session.scopes)
        forbidden_present = sorted(granted.intersection(self._config.forbidden_scopes))
        if forbidden_present or not session.read_only_confirmed:
            raise AuthorizationError(
                "EXCESSIVE_PRIVILEGE",
                f"Read-only access denied: session carries forbidden write/execution scopes {forbidden_present}. "
                "Re-issue a least-privilege read-only token.",
            )

        missing_required = sorted(set(self._config.required_scopes).difference(granted))
        if missing_required:
            raise AuthorizationError(
                "INSUFFICIENT_SCOPE",
                f"Read-only access denied: missing required read-only scopes {missing_required}.",
            )
