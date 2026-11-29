"""Tests for FixtureQuoteProvider staleness checks and PollingScheduler pacing/backoff."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from t212_engine.client import Trading212Client
from t212_engine.config import PollingConfig
from t212_engine.demo_broker import OfflineDemoBrokerTransport
from t212_engine.errors import BrokerAPIError, StaleDataError
from t212_engine.poller import PollingScheduler
from t212_engine.quotes import FixtureQuoteProvider
from t212_engine.rate_limit import RateLimitController

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"


class FakeClock:
    def __init__(self, initial: float = 1_700_000_000.0) -> None:
        self.now = initial
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class PollerAndQuotesTests(unittest.TestCase):
    def test_fixture_quote_provider_enforces_staleness(self) -> None:
        current = datetime(2026, 11, 28, 10, 0, 30, tzinfo=timezone.utc)
        provider = FixtureQuoteProvider(
            FIXTURES_DIR / "quotes.json",
            default_max_age_seconds=60,
            now_utc=lambda: current,
        )
        quote = provider.get_quote("VUAGl_EQ")
        self.assertEqual(quote.last, Decimal("85.25"))

        # Mark stale beyond 60s -> raises StaleDataError
        provider.mark_stale("VUAGl_EQ", age_seconds=120)
        with self.assertRaises(StaleDataError):
            provider.get_quote("VUAGl_EQ")

    def test_poller_respects_intervals_and_backoff_on_errors(self) -> None:
        clock = FakeClock()
        broker = OfflineDemoBrokerTransport(FIXTURES_DIR, clock=clock.time)
        client = Trading212Client(
            transport=broker,
            rate_limiter=RateLimitController(clock=clock.time, sleeper=clock.sleep),
        )
        poller = PollingScheduler(
            client,
            config=PollingConfig(
                cash_interval_seconds=2.0,
                portfolio_interval_seconds=5.0,
                orders_interval_seconds=5.0,
                max_consecutive_errors=2,
                error_backoff_base_seconds=3.0,
                error_backoff_max_seconds=12.0,
            ),
            clock=clock.time,
            sleeper=clock.sleep,
        )

        # First poll fetches all 3 resources
        snap1 = poller.poll_once(force=True)
        self.assertEqual(snap1.polled_resources, ["cash", "portfolio", "orders"])
        self.assertIsNotNone(snap1.cash)

        # 1 second later: nothing due yet
        clock.now += 1.0
        snap2 = poller.poll_once()
        self.assertEqual(snap2.polled_resources, [])

        # Inject 500 error on cash poll -> triggers backoff (3s) without crashing under max_consecutive_errors
        clock.now += 10.0  # past rate-limit window
        broker.inject_fault("GET", "/api/v0/equity/account/cash", {"type": "http_status", "status_code": 500})
        snap3 = poller.poll_once(force=True)
        self.assertIn("cash", snap3.errors)
        self.assertIn("portfolio", snap3.polled_resources)

        # Exceeding max_consecutive_errors (2) raises on the 3rd consecutive failure
        broker.inject_fault("GET", "/api/v0/equity/account/cash", {"type": "http_status", "status_code": 500})
        poller.poll_once(force=True)
        broker.inject_fault("GET", "/api/v0/equity/account/cash", {"type": "http_status", "status_code": 500})
        with self.assertRaises(BrokerAPIError):
            poller.poll_once(force=True)


if __name__ == "__main__":
    unittest.main()
