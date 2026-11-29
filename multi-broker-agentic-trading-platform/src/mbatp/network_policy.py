"""Default-deny network egress policy enforcing offline simulation and no live endpoints."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Tuple
from urllib.parse import urlparse

from mbatp.models import PlatformConfig


class NetworkPolicyViolationError(PermissionError):
    """Raised when an adapter attempts to contact a disallowed or live endpoint."""


@dataclass(frozen=True)
class NetworkDecision:
    allowed: bool
    endpoint: str
    reason: str


class NetworkPolicy:
    """Default-deny network gate separating offline/mock transports from external hosts."""

    def __init__(self, config: PlatformConfig) -> None:
        self._default_action = config.network_default_action.lower()
        self._allow_external = config.allow_external_network
        self._allowed_hosts: Tuple[str, ...] = tuple(h.lower() for h in config.allowed_hosts)
        self._allowed_schemes: Tuple[str, ...] = tuple(s.lower() for s in config.allowed_schemes)
        self._permanently_denied_hosts: Tuple[str, ...] = tuple(
            h.lower() for h in config.permanently_denied_hosts
        )

    def evaluate(self, endpoint: str) -> NetworkDecision:
        parsed = urlparse(endpoint)
        scheme = (parsed.scheme or "").lower()
        host = (parsed.hostname or "").lower()

        if not scheme or not host:
            return NetworkDecision(
                allowed=False,
                endpoint=endpoint,
                reason="Malformed endpoint URI; default-deny applied",
            )

        # Live broker endpoints are permanently denied regardless of configuration flags.
        for denied in self._permanently_denied_hosts:
            if host == denied or host.endswith("." + denied):
                return NetworkDecision(
                    allowed=False,
                    endpoint=endpoint,
                    reason=f"Host {host!r} is permanently denied (live/external broker host)",
                )

        if scheme not in self._allowed_schemes:
            return NetworkDecision(
                allowed=False,
                endpoint=endpoint,
                reason=f"Scheme {scheme!r} not in allowed schemes {self._allowed_schemes}",
            )

        # Mock scheme stays strictly in-process and never opens network sockets.
        if scheme == "mock":
            if host.endswith(".local"):
                return NetworkDecision(
                    allowed=True,
                    endpoint=endpoint,
                    reason="In-process mock transport allowed",
                )
            return NetworkDecision(
                allowed=False,
                endpoint=endpoint,
                reason=f"Mock endpoint host {host!r} must end with '.local'",
            )

        # For real HTTP/HTTPS schemes, enforce strict allowlist and external-network toggle.
        if host in self._allowed_hosts:
            return NetworkDecision(
                allowed=True,
                endpoint=endpoint,
                reason=f"Loopback/allowlisted host {host!r} permitted",
            )

        if not self._allow_external or self._default_action == "deny":
            return NetworkDecision(
                allowed=False,
                endpoint=endpoint,
                reason=f"Default-deny network policy blocks external host {host!r}",
            )

        return NetworkDecision(
            allowed=False,
            endpoint=endpoint,
            reason=f"Host {host!r} not in explicit allowlist",
        )

    def assert_allowed(self, endpoint: str) -> None:
        decision = self.evaluate(endpoint)
        if not decision.allowed:
            raise NetworkPolicyViolationError(
                f"Network policy blocked endpoint {endpoint!r}: {decision.reason}"
            )
