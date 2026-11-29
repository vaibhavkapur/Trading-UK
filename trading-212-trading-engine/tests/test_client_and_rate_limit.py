"""Tests for demo host allowlist, credentials, capabilities, cache, and 429 rate limiting."""

from __future__ import annotations

import base64
import unittest
from pathlib import Path

from t212_engine.capabilities import DEFAULT_CAPABILITIES
from t212_engine.client import Trading212Client
from t212_engine.demo_broker import OfflineDemoBrokerTransport
from t212_engine.errors import (
    CredentialsMissingError,
    HostNotAllowedError,
    RateLimitExceededError,
    UnsupportedCapabilityError,
)
from t212_engine.instruments import InstrumentCache
from t212_engine.rate_limit import RateLimitController
from t212_engine.security import (
    REDACTED_VALUE,
    Trading212Credentials,
    redact_secrets,
    validate_demo_base_url,
)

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


class SecurityAndCapabilitiesTests(unittest.TestCase):
    def test_demo_host_allowlist_accepts_only_demo_https(self) -> None:
        self.assertEqual(
            validate_demo_base_url("https://demo.trading212.com/"),
            "https://demo.trading212.com",
        )
        blocked_urls = [
            "https://live.trading212.com",
            "http://demo.trading212.com",
            "https://demo.trading212.com.evil.com",
            "https://user:pass@demo.trading212.com",
            "https://demo.trading212.com:8443",
            "https://example.com",
            "",
        ]
        for bad_url in blocked_urls:
            with self.subTest(url=bad_url):
                with self.assertRaises(HostNotAllowedError):
                    validate_demo_base_url(bad_url)

    def test_basic_auth_encoding_and_redaction(self) -> None:
        creds = Trading212Credentials.from_env(
            env={"T212_API_KEY": "demo-key-123", "T212_API_SECRET": "demo-secret-456"}
        )
        expected = "Basic " + base64.b64encode(b"demo-key-123:demo-secret-456").decode("ascii")
        self.assertEqual(creds.authorization_header(), expected)
        self.assertNotIn("demo-key-123", repr(creds))
        self.assertNotIn("demo-secret-456", repr(creds))

        sanitized = redact_secrets(
            {
                "headers": {"Authorization": expected, "X-Other": "ok"},
                "api_secret": "demo-secret-456",
                "nested": [{"token": "abc"}],
            }
        )
        self.assertEqual(sanitized["headers"]["Authorization"], REDACTED_VALUE)
        self.assertEqual(sanitized["api_secret"], REDACTED_VALUE)
        self.assertEqual(sanitized["nested"][0]["token"], REDACTED_VALUE)
        self.assertEqual(sanitized["headers"]["X-Other"], "ok")

    def test_missing_credentials_raises_cleanly(self) -> None:
        with self.assertRaises(CredentialsMissingError):
            Trading212Credentials.from_env(env={})

    def test_capability_matrix_records_supported_and_unsupported_types(self) -> None:
        DEFAULT_CAPABILITIES.assert_account_type_supported("INVEST_DEMO")
        DEFAULT_CAPABILITIES.assert_account_type_supported("ISA_DEMO")
        for acct in ("CFD_DEMO", "LIVE_INVEST", "LIVE_ISA"):
            with self.assertRaises(UnsupportedCapabilityError):
                DEFAULT_CAPABILITIES.assert_account_type_supported(acct)

        for otype in ("MARKET", "LIMIT", "STOP", "STOP_LIMIT"):
            DEFAULT_CAPABILITIES.assert_order_type_supported(otype)
        for bad_otype in ("TRAILING_STOP", "OCO", "BRACKET", "SHORT_SELL"):
            with self.assertRaises(UnsupportedCapabilityError):
                DEFAULT_CAPABILITIES.assert_order_type_supported(bad_otype)


class RateLimitAndCacheTests(unittest.TestCase):
    def test_429_respects_retry_after_and_reset_timing(self) -> None:
        clock = FakeClock()
        broker = OfflineDemoBrokerTransport(FIXTURES_DIR, clock=clock.time)
        limiter = RateLimitController(
            max_retries=2,
            max_wait_seconds=30.0,
            clock=clock.time,
            sleeper=clock.sleep,
        )
        client = Trading212Client(transport=broker, rate_limiter=limiter)

        # Broker sends 429 with reset_in=5s and Retry-After=3s -> must wait max(3, 5) = 5s
        broker.inject_fault(
            "GET",
            "/api/v0/equity/account/cash",
            {"type": "http_429", "retry_after": 3, "reset_in": 5},
        )
        cash = client.get_account_cash()
        self.assertGreater(cash.free, 0)
        self.assertEqual(clock.sleeps, [5.0])
        self.assertEqual(limiter.total_waits, 1)

    def test_429_enforces_bounded_retries_and_never_loops_unboundedly(self) -> None:
        clock = FakeClock()
        broker = OfflineDemoBrokerTransport(FIXTURES_DIR, clock=clock.time)
        limiter = RateLimitController(
            max_retries=2,
            max_wait_seconds=30.0,
            clock=clock.time,
            sleeper=clock.sleep,
        )
        client = Trading212Client(transport=broker, rate_limiter=limiter)

        # Inject 3 consecutive 429s when max_retries=2 -> fails on 3rd 429!
        for _ in range(3):
            broker.inject_fault(
                "GET",
                "/api/v0/equity/portfolio",
                {"type": "http_429", "retry_after": 2, "reset_in": 2},
            )
        with self.assertRaises(RateLimitExceededError) as ctx:
            client.get_portfolio()
        self.assertEqual(ctx.exception.attempts, 3)
        self.assertEqual(clock.sleeps, [2.0, 2.0])

    def test_429_rejects_wait_exceeding_ceiling(self) -> None:
        clock = FakeClock()
        broker = OfflineDemoBrokerTransport(FIXTURES_DIR, clock=clock.time)
        limiter = RateLimitController(
            max_retries=3,
            max_wait_seconds=10.0,
            clock=clock.time,
            sleeper=clock.sleep,
        )
        client = Trading212Client(transport=broker, rate_limiter=limiter)
        broker.inject_fault(
            "GET",
            "/api/v0/equity/orders",
            {"type": "http_429", "retry_after": 45, "reset_in": 45},
        )
        with self.assertRaises(RateLimitExceededError):
            client.get_orders()
        self.assertEqual(clock.sleeps, [])

    def test_instrument_cache_respects_ttl_and_exchange_lookup(self) -> None:
        clock = FakeClock()
        broker = OfflineDemoBrokerTransport(FIXTURES_DIR, clock=clock.time)
        client = Trading212Client(
            transport=broker,
            rate_limiter=RateLimitController(clock=clock.time, sleeper=clock.sleep),
        )
        cache = InstrumentCache(client, ttl_seconds=60, clock=clock.time)

        azn = cache.get_instrument("AZNl_EQ")
        self.assertEqual(azn.currency_code, "GBX")
        ex = cache.get_exchange_for_instrument("AZNl_EQ")
        self.assertIsNotNone(ex)
        assert ex is not None
        self.assertEqual(ex.name, "London Stock Exchange")

        # Second call within TTL uses cache (no extra HTTP requests)
        calls_after_first = len(broker.request_log)
        _ = cache.get_instrument("VUAGl_EQ")
        self.assertEqual(len(broker.request_log), calls_after_first)

        # Advance clock past TTL -> refreshes
        clock.now += 61.0
        _ = cache.get_instrument("VUAGl_EQ")
        self.assertGreater(len(broker.request_log), calls_after_first)


if __name__ == "__main__":
    unittest.main()
