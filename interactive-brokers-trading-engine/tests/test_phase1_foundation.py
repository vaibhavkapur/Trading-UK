"""Phase 1 tests: contracts, cache, ambiguity, quote normalizer, stale-quote gate, and session state machine."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import unittest

from ib_engine.clock import FakeClock
from ib_engine.config import ConfigurationError, EngineConfig, MarketDataConfig, TwsPaperConfig, load_config
from ib_engine.contracts import (
    AmbiguousContractError,
    ContractNotFoundError,
    ContractPermissionError,
    ContractResolver,
    is_valid_tick,
    load_contracts_fixture,
)
from ib_engine.market_data import (
    MarketDataManager,
    QuoteNormalizer,
    QuoteValidationError,
    StaleQuoteError,
    SubscriptionLimitError,
)
from ib_engine.models import ContractQuery, RawQuote, SessionState
from ib_engine.session import InvalidSessionTransitionError, SessionStateMachine


ROOT = Path(__file__).resolve().parents[1]


class TestContractsAndQuotes(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = FakeClock("2026-10-15T09:00:00Z")
        self.contracts = load_contracts_fixture(ROOT / "fixtures" / "uk_contracts.json")
        self.resolver = ContractResolver(self.contracts, clock=self.clock, cache_ttl_seconds=60.0)

    def test_resolve_uk_equity_and_ttl_cache(self) -> None:
        q = ContractQuery(symbol="SHEL", primary_exchange="LSE", currency="GBX")
        c1 = self.resolver.resolve(q)
        c2 = self.resolver.resolve(q)
        self.assertEqual(c1.con_id, 26559801)
        self.assertEqual(c1, c2)
        self.assertEqual(self.resolver.cache_misses, 1)
        self.assertEqual(self.resolver.cache_hits, 1)

        # Advance past TTL -> cache miss
        self.clock.advance(61.0)
        self.resolver.resolve(q)
        self.assertEqual(self.resolver.cache_misses, 2)

    def test_ambiguous_contract_blocks_resolution(self) -> None:
        # RIO is dual-listed in fixtures (LSE/GBX and NYSE/USD)
        with self.assertRaises(AmbiguousContractError) as ctx:
            self.resolver.resolve(ContractQuery(symbol="RIO"))
        self.assertEqual(len(ctx.exception.candidates), 2)

        # Disambiguated with primary_exchange and currency succeeds
        rio_lse = self.resolver.resolve(ContractQuery(symbol="RIO", primary_exchange="LSE", currency="GBX"))
        self.assertEqual(rio_lse.con_id, 26559805)

    def test_unknown_contract_raises_not_found(self) -> None:
        with self.assertRaises(ContractNotFoundError):
            self.resolver.resolve(ContractQuery(symbol="DOESNOTEXIST"))

    def test_permissions_and_entitlement_validation(self) -> None:
        vod = self.resolver.resolve(ContractQuery(symbol="VOD", primary_exchange="LSE"))
        with self.assertRaises(ContractPermissionError):
            self.resolver.validate_trade_eligibility(vod, require_market_data=True)

        ulvr = self.resolver.resolve(ContractQuery(symbol="ULVR", primary_exchange="LSE"))
        with self.assertRaises(ContractPermissionError):
            self.resolver.validate_trade_eligibility(ulvr, require_market_data=True)

    def test_tick_validation(self) -> None:
        self.assertTrue(is_valid_tick(Decimal("2650.00"), Decimal("0.50")))
        self.assertTrue(is_valid_tick(Decimal("2649.50"), Decimal("0.50")))
        self.assertFalse(is_valid_tick(Decimal("2649.25"), Decimal("0.50")))
        self.assertFalse(is_valid_tick(Decimal("-10.00"), Decimal("0.50")))

    def test_quote_normalizer_gbx_to_gbp_and_invalid_quotes(self) -> None:
        shel = self.resolver.resolve(ContractQuery(symbol="SHEL", primary_exchange="LSE"))
        normalizer = QuoteNormalizer()
        raw = RawQuote(
            con_id=shel.con_id,
            bid=Decimal("2648.50"),
            ask=Decimal("2650.00"),
            last=Decimal("2649.50"),
            bid_size=Decimal("1000"),
            ask_size=Decimal("1200"),
            timestamp=self.clock.now(),
            currency="GBX",
        )
        norm = normalizer.normalize(raw, shel)
        self.assertEqual(norm.bid_settlement, Decimal("26.485000"))
        self.assertEqual(norm.ask_settlement, Decimal("26.500000"))
        self.assertEqual(norm.settlement_currency, "GBP")

        # Crossed book rejected
        crossed = RawQuote(
            con_id=shel.con_id,
            bid=Decimal("2652.00"),
            ask=Decimal("2650.00"),
            last=Decimal("2651.00"),
            bid_size=Decimal("100"),
            ask_size=Decimal("100"),
            timestamp=self.clock.now(),
            currency="GBX",
        )
        with self.assertRaises(QuoteValidationError):
            normalizer.normalize(crossed, shel)

        # Currency mismatch rejected
        wrong_ccy = RawQuote(
            con_id=shel.con_id,
            bid=Decimal("26.48"),
            ask=Decimal("26.50"),
            last=Decimal("26.49"),
            bid_size=Decimal("100"),
            ask_size=Decimal("100"),
            timestamp=self.clock.now(),
            currency="GBP",
        )
        with self.assertRaises(QuoteValidationError):
            normalizer.normalize(wrong_ccy, shel)

    def test_market_data_subscription_cap_and_stale_gate(self) -> None:
        md = MarketDataManager(MarketDataConfig(max_quote_age_seconds=5.0), clock=self.clock, max_lines=1)
        shel = self.resolver.resolve(ContractQuery(symbol="SHEL", primary_exchange="LSE"))
        azn = self.resolver.resolve(ContractQuery(symbol="AZN", primary_exchange="LSE"))
        vod = self.resolver.resolve(ContractQuery(symbol="VOD", primary_exchange="LSE"))

        # Unentitled subscription blocked
        with self.assertRaises(StaleQuoteError):
            md.subscribe(vod)

        # Subscription cap enforced
        md.subscribe(shel)
        with self.assertRaises(SubscriptionLimitError):
            md.subscribe(azn)

        # Missing quote blocked
        ok, _, _ = md.check_fresh_quote(shel)
        self.assertFalse(ok)

        # Fresh quote passes, stale quote fails after 6 seconds
        md.on_quote(
            RawQuote(
                con_id=shel.con_id,
                bid=Decimal("2648.50"),
                ask=Decimal("2650.00"),
                last=Decimal("2649.50"),
                bid_size=Decimal("500"),
                ask_size=Decimal("500"),
                timestamp=self.clock.now(),
                currency="GBX",
            ),
            shel,
        )
        ok, _, _ = md.check_fresh_quote(shel)
        self.assertTrue(ok)

        self.clock.advance(6.0)
        ok, _, reason = md.check_fresh_quote(shel)
        self.assertFalse(ok)
        self.assertIn("Stale quote", reason)


class TestSessionAndConfigSafety(unittest.TestCase):
    def test_session_state_transitions_and_monotonic_order_ids(self) -> None:
        clock = FakeClock("2026-10-15T09:00:00Z")
        sm = SessionStateMachine(client_id=101, account_id="DU000001", starting_order_id=1000, clock=clock)
        self.assertEqual(sm.state, SessionState.DISCONNECTED)

        # Cannot allocate orderId before READY
        with self.assertRaises(InvalidSessionTransitionError):
            sm.allocate_order_id()

        # Cannot jump directly DISCONNECTED -> READY
        with self.assertRaises(InvalidSessionTransitionError):
            sm.transition(SessionState.READY, "illegal")

        sm.transition(SessionState.CONNECTING, "connect")
        sm.transition(SessionState.HANDSHAKING, "handshake")
        sm.on_next_valid_id(1050)
        sm.transition(SessionState.READY, "ready")

        self.assertEqual(sm.generation, 1)
        self.assertEqual(sm.allocate_order_id(), 1050)
        self.assertEqual(sm.allocate_order_id(), 1051)

        # Broker reporting lower nextValidId on reconnect never regresses local ID
        sm.on_next_valid_id(1010)
        self.assertEqual(sm.next_valid_order_id, 1052)

    def test_config_blocks_live_ports_and_non_paper_accounts(self) -> None:
        cfg = load_config(ROOT / "configs" / "offline_sim.json", apply_env=False)
        self.assertEqual(cfg.mode, "simulator")

        with self.assertRaises(ConfigurationError):
            EngineConfig(
                mode="tws_paper",
                tws=TwsPaperConfig(port=7496, paper_only=True),
            ).validate()

        with self.assertRaises(ConfigurationError):
            EngineConfig(
                mode="tws_paper",
                tws=TwsPaperConfig(port=4001, paper_only=True),
            ).validate()


if __name__ == "__main__":
    unittest.main()
