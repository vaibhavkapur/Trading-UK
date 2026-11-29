"""Phase 2 tests: Lightstreamer-compatible streaming, reconnect backoff, and staleness checks."""

from __future__ import annotations

import unittest
from decimal import Decimal
from pathlib import Path

from ig_engine.auth import MockAuthBackend, SessionTokenManager
from ig_engine.catalogue import InstrumentCatalogue
from ig_engine.config import DemoAllowlist, SessionConfig, StreamingConfig
from ig_engine.errors import StreamUnavailableError
from ig_engine.replay import ManualClock
from ig_engine.streaming import MockLightstreamerClient, parse_tlcp_update
from ig_engine.types import MarketStatus, PriceTick, StreamState, parse_utc


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestStreamingAndHealthChecks(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = ManualClock(parse_utc("2026-11-28T09:00:00Z"))
        self.catalogue = InstrumentCatalogue.from_fixture(
            PROJECT_ROOT / "fixtures" / "markets.json"
        )
        self.allowlist = DemoAllowlist()
        self.session_mgr = SessionTokenManager(
            base_url="mock://demo-api.ig.com/gateway/deal",
            allowlist=self.allowlist,
            session_config=SessionConfig(),
            backend=MockAuthBackend(),
            clock=self.clock.now,
        )
        self.stream = MockLightstreamerClient(
            stream_url="mock://demo-apd.marketdatasystems.com",
            allowlist=self.allowlist,
            config=StreamingConfig(
                max_quote_age_seconds=5,
                reconnect_base_delay_seconds=0.5,
                reconnect_max_delay_seconds=4.0,
                max_reconnect_attempts=4,
            ),
            session_manager=self.session_mgr,
            clock=self.clock.now,
        )
        self.stream.on_price(self.catalogue.apply_tick)

    def test_tlcp_update_parsing_and_delivery(self) -> None:
        frame = parse_tlcp_update(
            "U,1,1,12751.0|12753.0|TRADEABLE|2026-11-28T09:00:00Z"
        )
        self.assertIsNotNone(frame)
        assert frame is not None
        self.assertEqual(frame.fields[0], "12751.0")
        self.assertEqual(frame.fields[2], "TRADEABLE")

        self.stream.connect()
        self.stream.subscribe_market("CS.D.GBPUSD.MINI.IP")
        tick = self.stream.publish_tlcp_market_line(
            "CS.D.GBPUSD.MINI.IP",
            "U,1,1,12751.0|12753.0|TRADEABLE|2026-11-28T09:00:00Z",
        )
        self.assertIsNotNone(tick)
        self.assertEqual(self.catalogue.get("CS.D.GBPUSD.MINI.IP").snapshot.bid, Decimal("12751.0"))
        self.assertEqual(
            self.stream.check_market_health("CS.D.GBPUSD.MINI.IP", self.catalogue),
            [],
        )

    def test_stale_quote_and_non_tradeable_rejected(self) -> None:
        self.stream.connect()
        self.stream.subscribe_market("CS.D.GBPUSD.MINI.IP")
        self.stream.publish_price_tick(
            PriceTick(
                epic="CS.D.GBPUSD.MINI.IP",
                bid=Decimal("12748.0"),
                offer=Decimal("12750.0"),
                market_status=MarketStatus.TRADEABLE,
                timestamp_utc=self.clock.now(),
            )
        )
        self.clock.advance(6)  # exceeds max_quote_age_seconds=5
        reasons = self.stream.check_market_health("CS.D.GBPUSD.MINI.IP", self.catalogue)
        self.assertTrue(any(r.startswith("STALE_QUOTE:") for r in reasons))

        # Non-tradeable market (SUSPENDED)
        self.stream.subscribe_market("CS.D.EURUSD.CFD.IP")
        self.stream.publish_price_tick(
            PriceTick(
                epic="CS.D.EURUSD.CFD.IP",
                bid=Decimal("10540.0"),
                offer=Decimal("10542.0"),
                market_status=MarketStatus.SUSPENDED,
                timestamp_utc=self.clock.now(),
            )
        )
        reasons_eur = self.stream.check_market_health("CS.D.EURUSD.CFD.IP", self.catalogue)
        self.assertIn("MARKET_NOT_TRADEABLE:SUSPENDED", reasons_eur)

    def test_disconnect_and_exponential_backoff_reconnect(self) -> None:
        self.stream.connect()
        self.stream.subscribe_market("CS.D.GBPUSD.MINI.IP")
        self.stream.subscribe_account("DEMO-CFD-001")
        self.stream.disconnect("network_drop")

        self.assertEqual(self.stream.state, StreamState.DISCONNECTED)
        with self.assertRaises(StreamUnavailableError):
            self.stream.publish_price_tick(
                PriceTick(
                    epic="CS.D.GBPUSD.MINI.IP",
                    bid=Decimal("12748.0"),
                    offer=Decimal("12750.0"),
                    market_status=MarketStatus.TRADEABLE,
                    timestamp_utc=self.clock.now(),
                )
            )

        # Fail twice then succeed on 3rd attempt: backoffs 0.5, 1.0, 2.0
        self.stream.inject_reconnect_failures(2)
        ok = self.stream.reconnect()
        self.assertTrue(ok)
        self.assertEqual(self.stream.state, StreamState.CONNECTED)
        self.assertEqual(self.stream.backoff_history, [0.5, 1.0, 2.0])
        # Subscriptions preserved across reconnect
        self.assertIn("CS.D.GBPUSD.MINI.IP", self.stream.market_subscriptions)
        self.assertIn("DEMO-CFD-001", self.stream.account_subscriptions)

    def test_reconnect_exhausted_returns_false(self) -> None:
        self.stream.connect()
        self.stream.disconnect("outage")
        self.stream.inject_reconnect_failures(10)
        ok = self.stream.reconnect()
        self.assertFalse(ok)
        self.assertEqual(self.stream.state, StreamState.DISCONNECTED)
        self.assertEqual(self.stream.backoff_history, [0.5, 1.0, 2.0, 4.0])


if __name__ == "__main__":
    unittest.main()
