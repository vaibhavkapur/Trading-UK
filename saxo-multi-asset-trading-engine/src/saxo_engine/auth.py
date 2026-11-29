"""OAuth2 token lifecycle management for Saxo OpenAPI SIM."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable, Optional

from saxo_engine.audit import AuditRecorder, new_correlation_id
from saxo_engine.domain.exceptions import TokenExpiredError, TokenRefreshError
from saxo_engine.domain.money import Clock, ensure_utc, format_utc_timestamp, utc_now


@dataclass(frozen=True)
class OAuthToken:
    """In-memory OAuth2 bearer token with redacted string representations."""

    access_token: str
    expires_at_utc: datetime
    token_type: str = "Bearer"
    refresh_token: Optional[str] = None
    refresh_expires_at_utc: Optional[datetime] = None
    scope: str = "sim:read sim:trade"

    def __post_init__(self) -> None:
        object.__setattr__(self, "expires_at_utc", ensure_utc(self.expires_at_utc))
        if self.refresh_expires_at_utc is not None:
            object.__setattr__(
                self, "refresh_expires_at_utc", ensure_utc(self.refresh_expires_at_utc)
            )

    def is_expired(self, now_utc: datetime) -> bool:
        return ensure_utc(now_utc) >= self.expires_at_utc

    def needs_refresh(self, now_utc: datetime, lead_seconds: int) -> bool:
        threshold = self.expires_at_utc - timedelta(seconds=max(lead_seconds, 0))
        return ensure_utc(now_utc) >= threshold

    def is_refresh_expired(self, now_utc: datetime) -> bool:
        if not self.refresh_token:
            return True
        if self.refresh_expires_at_utc is None:
            return False
        return ensure_utc(now_utc) >= self.refresh_expires_at_utc

    def __repr__(self) -> str:
        return (
            f"OAuthToken(token_type={self.token_type!r}, access_token='[REDACTED]', "
            f"expires_at_utc={format_utc_timestamp(self.expires_at_utc)!r}, "
            f"has_refresh_token={self.refresh_token is not None})"
        )

    def __str__(self) -> str:
        return repr(self)


TokenRefresher = Callable[[OAuthToken], OAuthToken]


class OAuthTokenManager:
    """Manages SIM OAuth bearer tokens with proactive refresh and deterministic expiry handling."""

    def __init__(
        self,
        initial_token: OAuthToken,
        *,
        refresh_lead_seconds: int = 120,
        auto_refresh: bool = True,
        refresher: Optional[TokenRefresher] = None,
        clock: Clock = utc_now,
        audit: Optional[AuditRecorder] = None,
    ) -> None:
        self._token = initial_token
        self._refresh_lead_seconds = refresh_lead_seconds
        self._auto_refresh = auto_refresh
        self._refresher = refresher
        self._clock = clock
        self._audit = audit
        self._refresh_count = 0

    @property
    def refresh_count(self) -> int:
        return self._refresh_count

    @property
    def current_token_metadata(self) -> dict:
        now = self._clock()
        return {
            "token_type": self._token.token_type,
            "expires_at_utc": format_utc_timestamp(self._token.expires_at_utc),
            "is_expired": self._token.is_expired(now),
            "needs_refresh": self._token.needs_refresh(now, self._refresh_lead_seconds),
            "refresh_count": self._refresh_count,
            "has_refresh_token": self._token.refresh_token is not None,
        }

    def get_valid_access_token(self, *, correlation_id: Optional[str] = None) -> str:
        """Return an unexpired access token, refreshing proactively if allowed."""
        corr_id = correlation_id or new_correlation_id("auth")
        now = self._clock()

        if self._token.is_expired(now):
            if self._auto_refresh and self._refresher is not None:
                return self.refresh_now(correlation_id=corr_id, reason="expired")
            self._record_audit(
                corr_id,
                "AUTH_TOKEN_REJECTED",
                "FAILED",
                {
                    "reason": "access_token_expired",
                    "expired_at_utc": format_utc_timestamp(self._token.expires_at_utc),
                    "now_utc": format_utc_timestamp(now),
                },
            )
            raise TokenExpiredError(
                f"Saxo SIM access token expired at {format_utc_timestamp(self._token.expires_at_utc)} "
                f"(current UTC {format_utc_timestamp(now)})",
                correlation_id=corr_id,
            )

        if self._token.needs_refresh(now, self._refresh_lead_seconds):
            if self._auto_refresh and self._refresher is not None:
                return self.refresh_now(correlation_id=corr_id, reason="proactive_lead_window")

        return self._token.access_token

    def get_authorization_header(self, *, correlation_id: Optional[str] = None) -> str:
        token = self.get_valid_access_token(correlation_id=correlation_id)
        return f"{self._token.token_type} {token}"

    def refresh_now(self, *, correlation_id: Optional[str] = None, reason: str = "manual") -> str:
        """Refresh the OAuth token using the configured refresher."""
        corr_id = correlation_id or new_correlation_id("auth")
        now = self._clock()
        if self._refresher is None:
            raise TokenExpiredError(
                "Cannot refresh Saxo SIM token: no refresher configured",
                correlation_id=corr_id,
            )
        if self._token.is_refresh_expired(now):
            self._record_audit(
                corr_id,
                "AUTH_TOKEN_REFRESH",
                "FAILED",
                {"reason": "refresh_token_missing_or_expired", "trigger": reason},
            )
            raise TokenExpiredError(
                "Saxo SIM refresh token is missing or expired; re-authentication required",
                correlation_id=corr_id,
            )

        try:
            new_token = self._refresher(self._token)
        except TokenExpiredError:
            raise
        except Exception as exc:
            self._record_audit(
                corr_id,
                "AUTH_TOKEN_REFRESH",
                "FAILED",
                {"reason": str(exc), "trigger": reason},
            )
            raise TokenRefreshError(
                f"Failed to refresh Saxo SIM token: {exc}",
                correlation_id=corr_id,
            ) from exc

        if new_token.is_expired(now):
            raise TokenRefreshError(
                "Refresher returned an already-expired token",
                correlation_id=corr_id,
            )

        self._token = new_token
        self._refresh_count += 1
        self._record_audit(
            corr_id,
            "AUTH_TOKEN_REFRESH",
            "SUCCESS",
            {
                "trigger": reason,
                "new_expires_at_utc": format_utc_timestamp(new_token.expires_at_utc),
                "refresh_count": self._refresh_count,
            },
        )
        return self._token.access_token

    def invalidate_for_test(self, expired_at_utc: datetime) -> None:
        """Replace current token with an expired token for deterministic failure testing."""
        self._token = OAuthToken(
            access_token="expired-sim-token",
            expires_at_utc=expired_at_utc,
            token_type=self._token.token_type,
            refresh_token=None,
        )

    def _record_audit(self, correlation_id: str, event_type: str, outcome: str, payload: dict) -> None:
        if self._audit is not None:
            self._audit.record(
                correlation_id=correlation_id,
                event_type=event_type,
                outcome=outcome,
                payload=payload,
            )
