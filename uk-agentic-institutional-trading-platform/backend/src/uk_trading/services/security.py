"""Dev-only authentication and server-side RBAC.

Identities come from ``configs/dev-identities.yaml`` and exist only for the
offline demo. Sessions are HMAC-signed bearer tokens. Permissions are checked
on the server for every operation; the UI is never trusted to enforce them.

No model/agent role holds approval or execution permissions, and the
``execution_service`` principal can only be constructed in-process -- it has
no identity entry and therefore can never be obtained through the API.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, FrozenSet, Optional

import yaml

from uk_trading.domain.errors import Forbidden, Unauthenticated, ValidationFailure
from uk_trading.domain.models import Role

READ = "read"
RESEARCH_RUN = "research:run"
WORKFLOW_START = "workflow:start"
PROPOSAL_CREATE = "proposal:create"
PROPOSAL_APPROVE = "proposal:approve"
ORDER_CANCEL = "order:cancel"
ORDER_RECONCILE = "order:reconcile"
KILL_SWITCH = "control:kill_switch"
POLICY_UPDATE = "policy:update"
SURVEILLANCE_REVIEW = "surveillance:review"
AUDIT_READ = "audit:read"
TOOL_READ = "tool:read"
EXECUTION_COMMAND = "execution:command"

ROLE_PERMISSIONS: Dict[Role, FrozenSet[str]] = {
    Role.RESEARCHER: frozenset({READ, RESEARCH_RUN, AUDIT_READ}),
    Role.TRADER: frozenset({READ, RESEARCH_RUN, WORKFLOW_START, PROPOSAL_CREATE, ORDER_CANCEL, AUDIT_READ}),
    Role.APPROVER: frozenset({READ, PROPOSAL_APPROVE, AUDIT_READ}),
    Role.RISK_ADMIN: frozenset({READ, KILL_SWITCH, POLICY_UPDATE, ORDER_CANCEL, ORDER_RECONCILE, AUDIT_READ}),
    Role.REVIEWER: frozenset({READ, SURVEILLANCE_REVIEW, AUDIT_READ}),
    # Agents may only call read-only tools. They hold no API mutation rights.
    Role.AGENT: frozenset({TOOL_READ}),
    # Only the in-process deterministic execution service holds this.
    Role.EXECUTION_SERVICE: frozenset({EXECUTION_COMMAND}),
}

HUMAN_ROLES = frozenset({Role.RESEARCHER, Role.TRADER, Role.APPROVER, Role.RISK_ADMIN, Role.REVIEWER})
SESSION_TTL_SECONDS = 8 * 3600


@dataclass(frozen=True)
class Principal:
    user_id: str
    role: Role
    accounts: FrozenSet[str]
    display_name: str = ""

    @property
    def is_human(self) -> bool:
        return self.role in HUMAN_ROLES

    def has(self, permission: str) -> bool:
        return permission in ROLE_PERMISSIONS.get(self.role, frozenset())

    def require(self, permission: str) -> None:
        if not self.has(permission):
            raise Forbidden(
                f"role {self.role.value!r} lacks permission {permission!r}",
                details={"user_id": self.user_id, "permission": permission},
            )

    def require_account(self, account_id: str) -> None:
        if account_id not in self.accounts:
            raise Forbidden(
                "account is outside this identity's scope",
                details={"user_id": self.user_id, "account_id": account_id},
            )


def execution_service_principal(accounts: FrozenSet[str]) -> Principal:
    """The privileged in-process identity of the deterministic execution service."""
    return Principal("svc.paper-execution", Role.EXECUTION_SERVICE, accounts, "Paper execution service")


class AuthService:
    def __init__(self, identities_path: Path, secret: Optional[bytes] = None) -> None:
        raw = yaml.safe_load(identities_path.read_text(encoding="utf-8")) or {}
        self._users: Dict[str, Principal] = {}
        for entry in raw.get("users", []):
            role = Role(entry["role"])
            if role == Role.EXECUTION_SERVICE:
                raise ValidationFailure("execution_service cannot be a configured identity")
            principal = Principal(
                user_id=str(entry["user_id"]),
                role=role,
                accounts=frozenset(str(a) for a in entry.get("accounts", [])),
                display_name=str(entry.get("display_name", entry["user_id"])),
            )
            self._users[principal.user_id] = principal
        env_secret = os.environ.get("UKT_DEV_AUTH_SECRET")
        self._secret = secret or (env_secret.encode("utf-8") if env_secret else secrets.token_bytes(32))

    @property
    def users(self) -> Dict[str, Principal]:
        return dict(self._users)

    def principal(self, user_id: str) -> Principal:
        try:
            return self._users[user_id]
        except KeyError as exc:
            raise Unauthenticated("unknown identity") from exc

    def _sign(self, body: str) -> str:
        mac = hmac.new(self._secret, body.encode("utf-8"), hashlib.sha256).digest()
        return base64.urlsafe_b64encode(mac).decode("ascii").rstrip("=")

    def issue(self, user_id: str, *, ttl_seconds: int = SESSION_TTL_SECONDS, now: Optional[float] = None) -> str:
        principal = self.principal(user_id)
        expires = int((now if now is not None else time.time()) + ttl_seconds)
        body = f"{principal.user_id}|{expires}"
        encoded = base64.urlsafe_b64encode(body.encode("utf-8")).decode("ascii").rstrip("=")
        return f"{encoded}.{self._sign(body)}"

    def authenticate(self, token: Optional[str], *, now: Optional[float] = None) -> Principal:
        if not token:
            raise Unauthenticated("missing bearer token")
        try:
            encoded, signature = token.split(".", 1)
            padded = encoded + "=" * (-len(encoded) % 4)
            body = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
            user_id, expires_text = body.rsplit("|", 1)
            expires = int(expires_text)
        except (ValueError, UnicodeDecodeError) as exc:
            raise Unauthenticated("malformed bearer token") from exc
        if not hmac.compare_digest(signature, self._sign(body)):
            raise Unauthenticated("invalid token signature")
        if (now if now is not None else time.time()) >= expires:
            raise Unauthenticated("session expired")
        return self.principal(user_id)
