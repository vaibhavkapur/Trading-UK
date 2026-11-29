"""Phase 2 tests: REST snapshots, WebSocket deltas, _resetsubscriptions, reconnect, and fixture fallback."""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from saxo_engine.config import EngineConfig
from saxo_engine.domain.exceptions import MarketDataUnavailableError
from saxo_engine.domain.models import AssetType, DataEntitlement, InstrumentKey
from saxo_engine.domain.money import ManualClock
from saxo_engine.engine import SaxoTradingEngine

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = PROJECT_ROOT / "configs" / "sim_config.json"


class TestPhase2Streaming(unittest.TestCase):
    def test_snapshot_plus_deltas_reset_and_reconnect_reconstructs_exact_book(self) -> None:
        clock = ManualClock(datetime(2026, 11, 28, 9, 0, 0, tzinfo=timezone.utc))
        engine = SaxoTradingEngine(config=EngineConfig.from_file(CONFIG_PATH), clock=clock)

        gbpusd = InstrumentKey(31, AssetType.FX_SPOT)
        ctx1 = engine.streaming.connect(correlation_id="stream-test")
        self.assertEqual(ctx1, "sim-ctx-001")

        initial_book = engine.streaming.subscribe("sub-fx-gbpusd", gbpusd, correlation_id="stream-test")
        self.assertEqual(initial_book.last_sequence, 1)
        self.assertEqual(initial_book.best_bid, Decimal("1.27380"))
        self.assertEqual(initial_book.best_ask, Decimal("1.27400"))

        # Replay full fixture stream containing deltas, heartbeat, _resetsubscriptions, _disconnect, and post-reconnect delta
        engine.streaming.process_frames(correlation_id="stream-test")

        final_book = engine.streaming.get_book(gbpusd)
        assert final_book is not None

        # After _disconnect post_reconnect_snapshot (seq=20) + delta (seq=21):
        self.assertEqual(final_book.last_sequence, 21)
        self.assertEqual(final_book.best_bid, Decimal("1.27450"))
        self.assertEqual(final_book.best_ask, Decimal("1.27460"))
        self.assertEqual(final_book.bids[Decimal("1.27450")], Decimal("1600000"))
        self.assertEqual(final_book.asks[Decimal("1.27460")], Decimal("1100000"))
        # Stale pre-reset prices (1.27380 / 1.27420) must be completely purged after reset & reconnect
        self.assertNotIn(Decimal("1.27380"), final_book.bids)
        self.assertNotIn(Decimal("1.27420"), final_book.bids)
        # ContextId incremented on reconnect, backoff scheduled
        self.assertEqual(engine.streaming.context_id, "sim-ctx-002")
        self.assertEqual(engine.streaming.reset_count, 1)
        self.assertEqual(engine.streaming.reconnect_count, 1)
        self.assertEqual(engine.streaming.backoff_schedule, (0.25,))

        event_types = [e.event_type for e in engine.streaming.trace]
        self.assertIn("CONTROL_RESET_SUBSCRIPTIONS", event_types)
        self.assertIn("SUBSCRIPTION_RESYNCED", event_types)
        self.assertIn("WS_DISCONNECTED", event_types)
        self.assertIn("RECONNECT_RESUBSCRIBED", event_types)

    def test_stale_delta_ignored_and_sequence_gap_triggers_resync(self) -> None:
        clock = ManualClock(datetime(2026, 11, 28, 9, 0, 0, tzinfo=timezone.utc))
        engine = SaxoTradingEngine(config=EngineConfig.from_file(CONFIG_PATH), clock=clock)
        gbpusd = InstrumentKey(31, AssetType.FX_SPOT)

        engine.streaming.connect()
        engine.streaming.subscribe("sub-fx-gbpusd", gbpusd)

        custom_frames = [
            # Stale duplicate sequence=1 -> ignored
            {
                "frame_type": "delta",
                "reference_id": "sub-fx-gbpusd",
                "uic": 31,
                "asset_type": "FxSpot",
                "sequence": 1,
                "timestamp_utc": "2026-11-28T09:00:01Z",
                "bid_updates": [{"price": "1.99999", "size": "1"}],
                "ask_updates": [],
            },
            # Sequence gap: jumps from 1 directly to 5 -> triggers resync
            {
                "frame_type": "delta",
                "reference_id": "sub-fx-gbpusd",
                "uic": 31,
                "asset_type": "FxSpot",
                "sequence": 5,
                "timestamp_utc": "2026-11-28T09:00:02Z",
                "bid_updates": [{"price": "1.88888", "size": "1"}],
                "ask_updates": [],
            },
        ]
        engine.streaming.process_frames(custom_frames)

        book = engine.streaming.get_book(gbpusd)
        assert book is not None
        self.assertNotIn(Decimal("1.99999"), book.bids)
        self.assertNotIn(Decimal("1.88888"), book.bids)
        self.assertEqual(engine.streaming.reset_count, 1)
        event_types = [e.event_type for e in engine.streaming.trace]
        self.assertIn("DELTA_IGNORED_STALE", event_types)
        self.assertIn("SEQUENCE_GAP_DETECTED", event_types)

    def test_unavailable_sim_data_uses_labelled_fixture_fallback(self) -> None:
        clock = ManualClock(datetime(2026, 11, 28, 9, 0, 0, tzinfo=timezone.utc))
        engine = SaxoTradingEngine(config=EngineConfig.from_file(CONFIG_PATH), clock=clock)
        azn = InstrumentKey(211, AssetType.STOCK)

        # Direct REST snapshot raises MarketDataUnavailableError (entitlement=UNAVAILABLE in SIM)
        with self.assertRaises(MarketDataUnavailableError):
            engine.rest_adapter.get_infoprice_snapshot(azn, correlation_id="direct-snap")

        # Streaming manager activates explicitly labelled fixture fallback
        book = engine.streaming.subscribe("sub-eq-azn", azn, correlation_id="sub-azn")
        self.assertEqual(book.source, "FIXTURE_FALLBACK")
        self.assertEqual(book.entitlement, DataEntitlement.FIXTURE_FALLBACK)
        self.assertTrue(book.is_synthetic)
        self.assertEqual(book.fixture_label, "synthetic-uk-sim-market-v1")
        self.assertEqual(book.best_bid, Decimal("118.40"))
        self.assertEqual(book.best_ask, Decimal("118.50"))

    def test_unavailable_sim_data_fails_when_fixture_fallback_disabled(self) -> None:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        raw["streaming"]["allow_fixture_fallback"] = False
        config = EngineConfig.from_dict(raw, base_dir=PROJECT_ROOT)
        clock = ManualClock(datetime(2026, 11, 28, 9, 0, 0, tzinfo=timezone.utc))
        engine = SaxoTradingEngine(config=config, clock=clock)

        azn = InstrumentKey(211, AssetType.STOCK)
        with self.assertRaises(MarketDataUnavailableError):
            engine.streaming.subscribe("sub-eq-azn", azn)


if __name__ == "__main__":
    unittest.main()
