"""Phase 1 tests: Demo URL allowlist, session token manager, redaction, and EPIC catalogue."""

from __future__ import annotations

import unittest
from decimal import Decimal
from pathlib import Path

from ig_engine.auth import MockAuthBackend, SessionTokenManager, redact_headers
from ig_engine.catalogue import InstrumentCatalogue
from ig_engine.config import DemoAllowlist, DemoCredentials, SessionConfig, load_config
from ig_engine.errors import (
    AuthenticationError,
    EndpointNotAllowedError,
    InstrumentNotFoundError,
    LiveEndpointForbiddenError,
)
from ig_engine.replay import ManualClock
from ig_engine.types import MarketStatus, ProductType, parse_utc


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestDemoAllowlistAndAuth(unittest.TestCase):
    def test_allowlist_accepts_demo_and_mock_urls(self) -> None:
        allowlist = DemoAllowlist()
        self.assertEqual(
            allowlist.validate_url("https://demo-api.ig.com/gateway/deal"),
            "https://demo-api.ig.com/gateway/deal",
        )
        self.assertEqual(
            allowlist.validate_url("https://demo-apd.marketdatasystems.com"),
            "https://demo-apd.marketdatasystems.com",
        )
        self.assertEqual(
            allowlist.validate_url("mock://demo-api.ig.com/gateway/deal"),
            "mock://demo-api.ig.com/gateway/deal",
        )

    def test_allowlist_blocks_live_ig_endpoints_permanently(self) -> None:
        allowlist = DemoAllowlist()
        for url in [
            "https://api.ig.com/gateway/deal",
            "https://apd.marketdatasystems.com",
            "https://live-api.ig.com/gateway/deal",
            "https://trading.ig.com/gateway/deal",
        ]:
            with self.assertRaises(LiveEndpointForbiddenError):
                allowlist.validate_url(url)

        with self.assertRaises(LiveEndpointForbiddenError):
            DemoAllowlist(allowed_hosts=("api.ig.com",))

    def test_allowlist_blocks_unknown_or_non_tls_external_hosts(self) -> None:
        allowlist = DemoAllowlist()
        with self.assertRaises(EndpointNotAllowedError):
            allowlist.validate_url("https://evil.example.com/gateway/deal")
        with self.assertRaises(EndpointNotAllowedError):
            allowlist.validate_url("http://demo-api.ig.com/gateway/deal")

    def test_oauth_v3_login_proactive_refresh_and_redaction(self) -> None:
        clock = ManualClock(parse_utc("2026-11-28T09:00:00Z"))
        creds = DemoCredentials(
            api_key="super-secret-api-key",
            identifier="demo_user",
            password="super-secret-password",
        )
        self.assertNotIn("super-secret-api-key", repr(creds))
        self.assertNotIn("super-secret-password", str(creds))

        backend = MockAuthBackend()
        mgr = SessionTokenManager(
            base_url="mock://demo-api.ig.com/gateway/deal",
            allowlist=DemoAllowlist(),
            session_config=SessionConfig(
                auth_mode="oauth_v3", token_ttl_seconds=60, refresh_skew_seconds=10
            ),
            backend=backend,
            credentials=creds,
            clock=clock.now,
        )

        tok1 = mgr.login()
        self.assertEqual(backend.login_count, 1)
        self.assertNotIn(tok1.access_token or "", repr(tok1))
        self.assertNotIn(tok1.refresh_token or "", str(tok1))

        headers = mgr.auth_headers(api_version="3")
        self.assertIn("Authorization", headers)
        redacted = redact_headers(headers)
        self.assertEqual(redacted["Authorization"], "***REDACTED***")
        self.assertEqual(redacted["X-IG-API-KEY"], "***REDACTED***")

        # 40s elapsed -> still valid (50s threshold)
        clock.advance(40)
        tok_same = mgr.ensure_valid_token()
        self.assertEqual(tok_same.session_id, tok1.session_id)
        self.assertEqual(backend.refresh_count, 0)

        # 51s elapsed -> within 10s skew window -> proactive refresh
        clock.advance(11)
        tok2 = mgr.ensure_valid_token()
        self.assertNotEqual(tok2.session_id, tok1.session_id)
        self.assertEqual(backend.refresh_count, 1)

    def test_cst_v2_auth_headers_and_login_failure(self) -> None:
        clock = ManualClock(parse_utc("2026-11-28T09:00:00Z"))
        backend = MockAuthBackend(fail_next_login=True)
        mgr = SessionTokenManager(
            base_url="mock://demo-api.ig.com/gateway/deal",
            allowlist=DemoAllowlist(),
            session_config=SessionConfig(auth_mode="cst_v2", token_ttl_seconds=120),
            backend=backend,
            clock=clock.now,
        )
        with self.assertRaises(AuthenticationError):
            mgr.login()

        headers = mgr.auth_headers(api_version="2")
        self.assertIn("CST", headers)
        self.assertIn("X-SECURITY-TOKEN", headers)
        redacted = redact_headers(headers)
        self.assertEqual(redacted["CST"], "***REDACTED***")
        self.assertEqual(redacted["X-SECURITY-TOKEN"], "***REDACTED***")

    def test_load_example_config_validates_endpoints(self) -> None:
        cfg = load_config(PROJECT_ROOT / "configs" / "engine.example.json")
        self.assertEqual(cfg.environment, "offline_mock")
        self.assertEqual(cfg.account_currency, "GBP")


class TestInstrumentCatalogue(unittest.TestCase):
    def setUp(self) -> None:
        self.catalogue = InstrumentCatalogue.from_fixture(
            PROJECT_ROOT / "fixtures" / "markets.json"
        )

    def test_epic_lookup_and_rules_loaded(self) -> None:
        gbp = self.catalogue.get("CS.D.GBPUSD.MINI.IP")
        self.assertEqual(gbp.product_type, ProductType.CFD)
        self.assertEqual(gbp.market_status, MarketStatus.TRADEABLE)
        self.assertEqual(gbp.dealing_rules.min_deal_size, Decimal("0.5"))
        self.assertEqual(
            gbp.dealing_rules.min_stop_distance_in_points(Decimal("12750.0"), False),
            Decimal("6.0"),
        )
        self.assertEqual(
            gbp.dealing_rules.min_stop_distance_in_points(Decimal("12750.0"), True),
            Decimal("12.0"),
        )

    def test_percentage_stop_distance_conversion_on_dax(self) -> None:
        dax = self.catalogue.get("IX.D.DAX.CFD.IP")
        self.assertEqual(dax.market_status, MarketStatus.CLOSED)
        # 0.25% of 20000 = 50.0000 points
        self.assertEqual(
            dax.dealing_rules.min_stop_distance_in_points(Decimal("20000.0"), False),
            Decimal("50.0000"),
        )
        # Controlled risk 0.50% of 20000 = 100.0000 points
        self.assertEqual(
            dax.dealing_rules.min_stop_distance_in_points(Decimal("20000.0"), True),
            Decimal("100.0000"),
        )

    def test_unknown_epic_raises(self) -> None:
        with self.assertRaises(InstrumentNotFoundError):
            self.catalogue.get("UNKNOWN.EPIC.IP")

    def test_search_catalogue(self) -> None:
        results = self.catalogue.search("FTSE")
        epics = [r.epic for r in results]
        self.assertIn("IX.D.FTSE.CFD.IP", epics)
        self.assertIn("IX.D.FTSE.DAILY.IP", epics)


if __name__ == "__main__":
    unittest.main()
