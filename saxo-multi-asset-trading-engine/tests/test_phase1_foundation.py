"""Phase 1 tests: SIM-only endpoints, OAuth token lifecycle, secret redaction, and (UIC, AssetType)."""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from saxo_engine.audit import AuditRecorder, redact_secrets
from saxo_engine.auth import OAuthToken, OAuthTokenManager
from saxo_engine.config import EngineConfig, validate_sim_only_url
from saxo_engine.domain.exceptions import (
    InstrumentNotFoundError,
    InvalidInstrumentKeyError,
    LiveEndpointForbiddenError,
    TokenExpiredError,
    TokenRefreshError,
)
from saxo_engine.domain.models import AssetType, InstrumentKey
from saxo_engine.domain.money import ManualClock, ensure_utc, round_money, to_decimal
from saxo_engine.engine import SaxoTradingEngine

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = PROJECT_ROOT / "configs" / "sim_config.json"


class TestPhase1Foundation(unittest.TestCase):
    def test_sim_only_url_enforcement_rejects_live_endpoints(self) -> None:
        # Allowed SIM and local endpoints
        validate_sim_only_url("https://gateway.saxobank.com/sim/openapi", field_name="rest")
        validate_sim_only_url(
            "wss://streaming.saxobank.com/sim/openapi/streamingws/connect", field_name="ws"
        )
        validate_sim_only_url("https://sim.logonvalidation.net/token", field_name="token")
        validate_sim_only_url("http://127.0.0.1:8080/sim/openapi", field_name="local")

        # Forbidden LIVE endpoints
        forbidden_urls = [
            "https://gateway.saxobank.com/openapi",
            "wss://streaming.saxobank.com/openapi/streamingws/connect",
            "https://live.logonvalidation.net/token",
            "https://live.saxobank.com/sim/openapi",
            "https://evil.example.com/sim/openapi",
        ]
        for url in forbidden_urls:
            with self.subTest(url=url):
                with self.assertRaises(LiveEndpointForbiddenError):
                    validate_sim_only_url(url, field_name="test_url")

    def test_config_rejects_live_environment(self) -> None:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        raw["environment"] = "LIVE"
        with self.assertRaises(LiveEndpointForbiddenError):
            EngineConfig.from_dict(raw, base_dir=PROJECT_ROOT)

    def test_oauth_token_redaction_and_proactive_refresh(self) -> None:
        clock = ManualClock(datetime(2026, 11, 28, 9, 0, 0, tzinfo=timezone.utc))
        audit = AuditRecorder(config_version="1.0.0", clock=clock)
        token = OAuthToken(
            access_token="super-secret-access-token-123",
            expires_at_utc=clock() + timedelta(seconds=60),  # inside 120s refresh window
            refresh_token="super-secret-refresh-token-456",
            refresh_expires_at_utc=clock() + timedelta(hours=1),
        )

        self.assertNotIn("super-secret-access-token-123", repr(token))
        self.assertNotIn("super-secret-refresh-token-456", str(token))

        def refresher(old: OAuthToken) -> OAuthToken:
            return OAuthToken(
                access_token="refreshed-secret-token-789",
                expires_at_utc=clock() + timedelta(minutes=20),
                refresh_token=old.refresh_token,
                refresh_expires_at_utc=old.refresh_expires_at_utc,
            )

        mgr = OAuthTokenManager(
            token, refresh_lead_seconds=120, auto_refresh=True, refresher=refresher, clock=clock, audit=audit
        )
        active = mgr.get_valid_access_token(correlation_id="corr-1")
        self.assertEqual(active, "refreshed-secret-token-789")
        self.assertEqual(mgr.refresh_count, 1)

        # Ensure audit logs never contain raw secrets
        serialized_audit = json.dumps([e.to_dict() for e in audit.events])
        self.assertNotIn("super-secret-access-token-123", serialized_audit)
        self.assertNotIn("refreshed-secret-token-789", serialized_audit)

    def test_expired_token_handled_deterministically(self) -> None:
        clock = ManualClock(datetime(2026, 11, 28, 9, 0, 0, tzinfo=timezone.utc))
        config = EngineConfig.from_file(CONFIG_PATH)
        expired_token = OAuthToken(
            access_token="expired-token",
            expires_at_utc=clock() - timedelta(seconds=10),
            refresh_token=None,
        )
        engine = SaxoTradingEngine(config=config, clock=clock, initial_token=expired_token)

        with self.assertRaises(TokenExpiredError) as ctx:
            engine.reference_data.discover_client_and_accounts(correlation_id="corr-exp")
        self.assertEqual(ctx.exception.code, "TOKEN_EXPIRED")
        self.assertEqual(ctx.exception.correlation_id, "corr-exp")

    def test_refresh_failure_raises_token_refresh_error(self) -> None:
        clock = ManualClock(datetime(2026, 11, 28, 9, 0, 0, tzinfo=timezone.utc))
        token = OAuthToken(
            access_token="soon-expiring",
            expires_at_utc=clock() + timedelta(seconds=10),
            refresh_token="valid-refresh",
            refresh_expires_at_utc=clock() + timedelta(hours=1),
        )

        def failing_refresher(_: OAuthToken) -> OAuthToken:
            raise ConnectionError("SIM auth server unreachable")

        mgr = OAuthTokenManager(
            token, refresh_lead_seconds=120, auto_refresh=True, refresher=failing_refresher, clock=clock
        )
        with self.assertRaises(TokenRefreshError):
            mgr.get_valid_access_token(correlation_id="corr-fail")

    def test_invalid_uic_and_asset_type_rejected_deterministically(self) -> None:
        with self.assertRaises(InvalidInstrumentKeyError):
            InstrumentKey.from_raw(0, "Stock")
        with self.assertRaises(InvalidInstrumentKeyError):
            InstrumentKey.from_raw(-5, "Stock")
        with self.assertRaises(InvalidInstrumentKeyError):
            InstrumentKey.from_raw(True, "Stock")
        with self.assertRaises(InvalidInstrumentKeyError):
            InstrumentKey.from_raw(211, "UnknownAssetClass")

        clock = ManualClock(datetime(2026, 11, 28, 9, 0, 0, tzinfo=timezone.utc))
        engine = SaxoTradingEngine(config=EngineConfig.from_file(CONFIG_PATH), clock=clock)

        # Valid composite syntax, but unknown UIC/AssetType pair
        with self.assertRaises(InstrumentNotFoundError) as ctx:
            engine.reference_data.resolve_instrument(999999, "Stock", correlation_id="corr-404")
        self.assertEqual(ctx.exception.code, "INSTRUMENT_NOT_FOUND")

        # Same UIC=211 resolves to TWO distinct instruments depending on AssetType!
        azn_stock = engine.reference_data.resolve_instrument(211, "Stock")
        isf_etf = engine.reference_data.resolve_instrument(211, "Etf")
        self.assertEqual(azn_stock.symbol, "AZN:xlon")
        self.assertEqual(isf_etf.symbol, "ISF:xlon")
        self.assertEqual(azn_stock.key.asset_type, AssetType.STOCK)
        self.assertEqual(isf_etf.key.asset_type, AssetType.ETF)

    def test_exact_decimal_and_utc_constraints(self) -> None:
        with self.assertRaises(TypeError):
            to_decimal(12.34)  # type: ignore[arg-type]
        self.assertEqual(round_money(Decimal("10.005")), Decimal("10.00"))  # ROUND_HALF_EVEN
        self.assertEqual(round_money(Decimal("10.015")), Decimal("10.02"))
        with self.assertRaises(ValueError):
            ensure_utc(datetime(2026, 11, 28, 9, 0, 0))  # naive datetime rejected

    def test_secret_redaction_helper(self) -> None:
        redacted = redact_secrets(
            {
                "Authorization": "Bearer abc.def.ghi",
                "access_token": "tok123",
                "nested": {"note": "Header was Bearer xyz987"},
            }
        )
        self.assertEqual(redacted["Authorization"], "[REDACTED]")
        self.assertEqual(redacted["access_token"], "[REDACTED]")
        self.assertEqual(redacted["nested"]["note"], "Header was Bearer [REDACTED]")


if __name__ == "__main__":
    unittest.main()
