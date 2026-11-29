"""Phase 2 tests: User-mediated authorisation, least-privilege read scopes, official transport TLS & redaction."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import unittest

from ibkr_mcp_client.audit import AuditRecorder, redact_secrets
from ibkr_mcp_client.config import TransportConfig, load_config
from ibkr_mcp_client.mcp.client import MCPClient
from ibkr_mcp_client.mcp.protocol import JSONRPCRequest, MCP_PROTOCOL_VERSION
from ibkr_mcp_client.mcp.transport import (
    FakeIBKRMCPTransport,
    OfficialIBKRMCPTransport,
    TransportSecurityError,
)
from ibkr_mcp_client.models import parse_utc_timestamp
from ibkr_mcp_client.security.auth import AuthorizationError, UserMediatedAuthorizer

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestPhase2AuthAndTransport(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_config(PROJECT_ROOT / "configs" / "default_offline.json")
        self.official_config = load_config(PROJECT_ROOT / "configs" / "official_readonly_example.json")
        self.now = parse_utc_timestamp("2026-11-28T14:30:00Z")
        self.auth = UserMediatedAuthorizer(self.config.auth, clock=lambda: self.now)
        self.audit = AuditRecorder(config_version=self.config.config_version)

    def test_missing_session_fails_clearly_in_readonly_mode(self) -> None:
        assert self.config.fixtures is not None
        transport = FakeIBKRMCPTransport.from_fixture_config(self.config.fixtures)
        client = MCPClient(self.config, transport, self.auth, self.audit, clock=lambda: self.now)

        with self.assertRaises(AuthorizationError) as ctx:
            client.discover_and_verify_tools(None)
        self.assertEqual(ctx.exception.reason_code, "MISSING_SESSION")
        self.assertIn("Read-only access denied", str(ctx.exception))

    def test_expired_session_fails_clearly(self) -> None:
        expired = self.auth.create_offline_demo_session(
            now_utc=self.now - timedelta(minutes=30), ttl_seconds=60
        )
        with self.assertRaises(AuthorizationError) as ctx:
            self.auth.validate(expired, now_utc=self.now)
        self.assertEqual(ctx.exception.reason_code, "EXPIRED_SESSION")
        self.assertIn("Read-only access denied", str(ctx.exception))

    def test_missing_env_token_fails_without_secrets(self) -> None:
        with self.assertRaises(AuthorizationError) as ctx:
            self.auth.create_session_from_env(
                principal="uk-investor",
                granted_scopes=self.config.auth.required_scopes,
                consent_callback=lambda _p, _s: True,
                env={},
            )
        self.assertEqual(ctx.exception.reason_code, "MISSING_AUTH_TOKEN")

    def test_unconsented_user_mediated_auth_rejected(self) -> None:
        with self.assertRaises(AuthorizationError) as ctx:
            self.auth.create_session_from_env(
                principal="uk-investor",
                granted_scopes=self.config.auth.required_scopes,
                consent_callback=lambda _p, _s: False,
                env={"IBKR_MCP_ACCESS_TOKEN": "tok_secret_demo_12345"},
            )
        self.assertEqual(ctx.exception.reason_code, "CONSENT_REQUIRED")

    def test_forbidden_write_scope_rejected(self) -> None:
        with self.assertRaises(AuthorizationError) as ctx:
            self.auth.create_session_from_env(
                principal="uk-investor",
                granted_scopes=("portfolio:read", "marketdata:read", "research:read", "orders:execute"),
                consent_callback=lambda _p, _s: True,
                env={"IBKR_MCP_ACCESS_TOKEN": "tok_secret_demo_12345"},
            )
        self.assertEqual(ctx.exception.reason_code, "EXCESSIVE_PRIVILEGE")

    def test_insufficient_read_scope_rejected(self) -> None:
        with self.assertRaises(AuthorizationError) as ctx:
            self.auth.create_session_from_env(
                principal="uk-investor",
                granted_scopes=("portfolio:read",),
                consent_callback=lambda _p, _s: True,
                env={"IBKR_MCP_ACCESS_TOKEN": "tok_secret_demo_12345"},
            )
        self.assertEqual(ctx.exception.reason_code, "INSUFFICIENT_SCOPE")

    def test_official_transport_rejects_plaintext_http_and_allows_https_with_readonly_header(self) -> None:
        with self.assertRaises(TransportSecurityError):
            OfficialIBKRMCPTransport(
                TransportConfig(
                    endpoint_url="http://api.ibkr.com/mcp/v1",
                    timeout_seconds=10.0,
                    allow_insecure_localhost=False,
                    require_tls=True,
                )
            )

        captured_headers = {}

        def fake_http_opener(req, _timeout):
            captured_headers.update(dict(req.header_items()))
            body = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": "req-1",
                    "result": {
                        "protocolVersion": MCP_PROTOCOL_VERSION,
                        "serverInfo": {"name": "official-ibkr-mcp-stub"},
                    },
                }
            ).encode("utf-8")
            return 200, body

        transport = OfficialIBKRMCPTransport(self.official_config.transport, http_opener=fake_http_opener)
        secret_tok = "ibkr_live_session_secret_abc987"
        session = self.auth.create_session_from_env(
            principal="uk-investor",
            granted_scopes=self.official_config.auth.required_scopes,
            consent_callback=lambda _p, _s: True,
            env={"IBKR_MCP_ACCESS_TOKEN": secret_tok},
            issued_at_utc=self.now,
            expires_at_utc=self.now + timedelta(minutes=10),
        )
        # Ensure repr never exposes token
        self.assertNotIn(secret_tok, repr(session))

        resp = transport.send(JSONRPCRequest(id="req-1", method="initialize", params={}), session)
        self.assertIsNotNone(resp.result)
        self.assertEqual(captured_headers.get("X-mcp-read-only"), "true")
        self.assertEqual(captured_headers.get("Authorization"), f"Bearer {secret_tok}")

    def test_audit_and_redaction_scrub_credentials(self) -> None:
        secret = "tok_very_secret_999"
        self.audit.register_secret(secret)
        event = self.audit.record(
            "auth.debug",
            "ok",
            {"authorization": f"Bearer {secret}", "note": f"seen {secret} in header"},
        )
        self.assertEqual(event.details["authorization"], "[REDACTED]")
        self.assertNotIn(secret, event.details["note"])
        self.assertNotIn(secret, redact_secrets(f"Authorization: Bearer {secret}"))


if __name__ == "__main__":
    unittest.main()
