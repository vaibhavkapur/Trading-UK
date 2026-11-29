"""Phase 2 tests: windowed features, deterministic rules, benign high-cancel checks,
out-of-order/duplicate invariance, and missing-identifier safety.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import random
import unittest

from surveillance_engine.adapters.fixtures_loader import (
    load_json_file,
    load_jsonl_events,
    load_market_snapshots,
)
from surveillance_engine.application.engine import SurveillanceEngine
from surveillance_engine.domain.lifecycle import MarketContextTimeline, build_event_timeline
from surveillance_engine.domain.models import IndicatorType


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestPhase2Detectors(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_json_file(PROJECT_ROOT / "configs" / "surveillance_config_v1.json")
        self.snapshots = load_market_snapshots(PROJECT_ROOT / "fixtures" / "market_context.json")
        self.training_events = load_jsonl_events(PROJECT_ROOT / "fixtures" / "training_events.jsonl")
        self.engine = SurveillanceEngine(config=self.config)

    def test_detects_all_three_anomalous_indicators_and_zero_benign_high_cancel_fps(self) -> None:
        res = self.engine.replay(self.training_events, self.snapshots, dataset_name="trn")
        triggered_by_scenario = {}
        for alert in res.alerts:
            for sid in alert.scenario_ids:
                triggered_by_scenario.setdefault(sid, set()).add(alert.indicator_type)

        # Anomalous scenarios must fire the exact expected indicator
        self.assertIn(IndicatorType.UNUSUAL_CANCELLATION_RATIO, triggered_by_scenario.get("TRN-S05-ANOM-UCR", set()))
        self.assertIn(IndicatorType.POTENTIAL_SELF_TRADING, triggered_by_scenario.get("TRN-S06-ANOM-PST", set()))
        self.assertIn(IndicatorType.LAYERING_LIKE_PATTERN, triggered_by_scenario.get("TRN-S07-ANOM-LAY", set()))

        # Benign normal + all benign high-cancel scenarios must NOT alert
        for benign_sid in (
            "TRN-S01-NORMAL",
            "TRN-S02-BENIGN-MM",
            "TRN-S03-BENIGN-VOL",
            "TRN-S04-BENIGN-KS",
            "TRN-S08-BENIGN-AUC",
        ):
            self.assertNotIn(benign_sid, triggered_by_scenario, f"False positive on {benign_sid}")

        # Verify benign suppressions were audited
        suppression_reasons = {s["reason"] for s in res.diagnostics.benign_suppressions}
        self.assertIn("benign_market_maker_quote_refresh", suppression_reasons)
        self.assertIn("benign_high_volatility_repricing", suppression_reasons)
        self.assertIn("risk_control_mass_cancel", suppression_reasons)
        self.assertIn("exempt_market_state:AUCTION_OPEN", suppression_reasons)

    def test_out_of_order_and_duplicate_messages_do_not_inflate_alerts(self) -> None:
        # Clean canonical replay
        baseline = self.engine.replay(self.training_events, self.snapshots, dataset_name="inv")

        # Heavily shuffled + 3x duplicated + altered ingest timestamps
        rng = random.Random(42)
        mutated = list(self.training_events)
        # Add 20 exact duplicates and 10 semantic duplicates with shifted ingest timestamps
        for item in self.training_events[:20]:
            mutated.append(dict(item))
        for item in self.training_events[20:30]:
            mutated.append(dict(item, ingest_ts_utc="2026-03-10T09:59:59.000000Z"))
        rng.shuffle(mutated)

        noisy = self.engine.replay(mutated, self.snapshots, dataset_name="inv")

        self.assertGreater(noisy.timeline.stats.duplicates_dropped, baseline.timeline.stats.duplicates_dropped)
        self.assertGreater(noisy.timeline.stats.out_of_order_reordered, 0)
        self.assertEqual(len(noisy.alerts), len(baseline.alerts))
        self.assertEqual(
            [(a.alert_id, a.indicator_type, a.score, a.confidence) for a in noisy.alerts],
            [(a.alert_id, a.indicator_type, a.score, a.confidence) for a in baseline.alerts],
        )
        self.assertEqual(
            [c.evidence_digest_sha256 for c in noisy.cases],
            [c.evidence_digest_sha256 for c in baseline.cases],
        )

    def test_missing_identifiers_do_not_inflate_self_trading_alerts(self) -> None:
        heldout = load_jsonl_events(PROJECT_ROOT / "fixtures" / "heldout_events.jsonl")
        missing_id_events = [e for e in heldout if e.get("scenario_id") == "HO-S05-BENIGN-NOID"]
        self.assertEqual(len(missing_id_events), 4)

        res = self.engine.replay(missing_id_events, self.snapshots, dataset_name="missing_ids")
        self.assertEqual(len(res.alerts), 0)
        self.assertGreaterEqual(len(res.diagnostics.data_quality_observations), 1)
        self.assertEqual(
            res.diagnostics.data_quality_observations[0]["reason"],
            "missing_identifiers_prevents_self_match_attribution",
        )

    def test_distinct_desks_dampen_self_trading_score_and_attach_benign_note(self) -> None:
        base_events = [e for e in self.training_events if e.get("scenario_id") == "TRN-S06-ANOM-PST"]
        same_desk_res = self.engine.replay(base_events, self.snapshots, dataset_name="same_desk")

        # Mutate sell side to a distinct desk & algo under same beneficial owner
        cross_desk_events = []
        for e in base_events:
            copy_e = dict(e)
            if copy_e["side"] == "SELL":
                copy_e["desk_id"] = "DESK-STATARB-2"
                copy_e["algo_id"] = "STATARB-ALPHA"
            cross_desk_events.append(copy_e)
        cross_desk_res = self.engine.replay(cross_desk_events, self.snapshots, dataset_name="cross_desk")

        self.assertEqual(len(same_desk_res.alerts), 1)
        self.assertEqual(len(cross_desk_res.alerts), 1)
        self.assertLess(cross_desk_res.alerts[0].score, same_desk_res.alerts[0].score)
        self.assertTrue(
            any("distinct_desks_and_algos" in n for n in cross_desk_res.alerts[0].benign_context_notes)
        )

    def test_order_lifecycle_tracks_orphan_and_overfill_anomalies_without_crashing(self) -> None:
        weird_events = [
            {
                "event_id": "W-1",
                "event_ts_utc": "2026-03-10T09:00:01.000000Z",
                "venue": "XLON-SIM",
                "venue_seq": 1,
                "instrument": "AZN.L",
                "order_id": "ORPHAN-1",
                "event_type": "CANCEL",
                "side": "BUY",
                "quantity": "100",
                "price": "115.10",
                "currency": "GBP",
            },
            {
                "event_id": "W-2",
                "event_ts_utc": "2026-03-10T09:00:02.000000Z",
                "venue": "XLON-SIM",
                "venue_seq": 2,
                "instrument": "AZN.L",
                "order_id": "OVERFILL-1",
                "event_type": "NEW_ORDER",
                "side": "BUY",
                "quantity": "100",
                "price": "115.10",
                "currency": "GBP",
            },
            {
                "event_id": "W-3",
                "event_ts_utc": "2026-03-10T09:00:03.000000Z",
                "venue": "XLON-SIM",
                "venue_seq": 3,
                "instrument": "AZN.L",
                "order_id": "OVERFILL-1",
                "event_type": "FILL",
                "side": "BUY",
                "quantity": "150",
                "price": "115.10",
                "currency": "GBP",
            },
        ]
        tl = build_event_timeline(weird_events)
        self.assertTrue(any("orphan_lifecycle_start" in a for a in tl.orders["ORPHAN-1"].anomalies))
        self.assertTrue(any("overfill" in a for a in tl.orders["OVERFILL-1"].anomalies))
        self.assertEqual(tl.orders["OVERFILL-1"].filled_qty, Decimal("150.0000"))


if __name__ == "__main__":
    unittest.main()
