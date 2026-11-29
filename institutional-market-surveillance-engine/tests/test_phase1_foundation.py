"""Phase 1 tests: foundation contracts, exact Decimal/UTC semantics, PII guards, and fixtures."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import unittest

from surveillance_engine.adapters.fixtures_loader import (
    load_json_file,
    load_jsonl_events,
    load_market_snapshots,
)
from surveillance_engine.domain.lifecycle import build_event_timeline, normalize_raw_event
from surveillance_engine.domain.models import (
    PRICE_QUANTUM,
    format_utc_timestamp,
    parse_utc_timestamp,
    pseudonymize_token,
    to_decimal,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestPhase1Foundation(unittest.TestCase):
    def test_exact_decimal_rounding_and_validation(self) -> None:
        # Banker's rounding (ROUND_HALF_EVEN)
        self.assertEqual(to_decimal("10.00005", PRICE_QUANTUM), Decimal("10.0000"))
        self.assertEqual(to_decimal("10.00015", PRICE_QUANTUM), Decimal("10.0002"))
        with self.assertRaises(ValueError):
            to_decimal("NaN")
        with self.assertRaises(ValueError):
            to_decimal("")

    def test_utc_timestamp_enforcement(self) -> None:
        dt = parse_utc_timestamp("2026-03-10T10:30:00+01:00")
        self.assertEqual(format_utc_timestamp(dt), "2026-03-10T09:30:00.000000Z")
        with self.assertRaises(ValueError):
            parse_utc_timestamp("2026-03-10T09:30:00")  # Naive timestamp rejected

    def test_gbx_currency_and_unmasked_pii_rejected(self) -> None:
        base = {
            "event_id": "EVT-1",
            "event_ts_utc": "2026-03-10T09:00:00.000000Z",
            "venue": "XLON-SIM",
            "venue_seq": 1,
            "instrument": "AZN.L",
            "order_id": "ORD-1",
            "event_type": "NEW_ORDER",
            "side": "BUY",
            "quantity": "100",
            "price": "115.10",
            "currency": "GBX",
        }
        evt, err, is_pii = normalize_raw_event(base)
        self.assertIsNone(evt)
        self.assertFalse(is_pii)
        self.assertIn("GBX", err or "")

        pii_payload = dict(base, currency="GBP", email="trader@example.invalid")
        evt2, err2, is_pii2 = normalize_raw_event(pii_payload)
        self.assertIsNone(evt2)
        self.assertTrue(is_pii2)
        self.assertIn("PII", err2 or "")

    def test_pseudonymization_is_deterministic_and_irreversible_format(self) -> None:
        t1 = pseudonymize_token("ACC-PROP-77")
        t2 = pseudonymize_token("ACC-PROP-77")
        t3 = pseudonymize_token("ACC-PROP-78")
        self.assertEqual(t1, t2)
        self.assertNotEqual(t1, t3)
        self.assertTrue((t1 or "").startswith("PSEUDO-"))
        self.assertNotIn("ACC-PROP-77", t1 or "")

    def test_indicator_catalog_and_config_contracts(self) -> None:
        cfg = load_json_file(PROJECT_ROOT / "configs" / "surveillance_config_v1.json")
        cat = load_json_file(PROJECT_ROOT / "configs" / "indicator_catalog.json")

        self.assertEqual(cfg["config_version"], "1.0.0")
        self.assertEqual(cfg["decimal_semantics"]["currency"], "GBP")
        self.assertEqual(cfg["timestamp_semantics"]["timezone"], "UTC")
        self.assertFalse(cfg["detectors"]["potential_self_trading"]["allow_inferred_match_without_identifiers"])

        ids = {ind["indicator_id"] for ind in cat["indicators"]}
        self.assertEqual(ids, {"IND-UCR-01", "IND-PST-02", "IND-LAY-03"})
        for ind in cat["indicators"]:
            self.assertGreaterEqual(len(ind["observable_signals"]), 2)
            self.assertGreaterEqual(len(ind["benign_explanations"]), 2)
            self.assertGreaterEqual(len(ind["limitations"]), 2)

    def test_synthetic_fixtures_load_with_benign_high_cancel_coverage(self) -> None:
        snaps = load_market_snapshots(PROJECT_ROOT / "fixtures" / "market_context.json")
        trn = load_jsonl_events(PROJECT_ROOT / "fixtures" / "training_events.jsonl")
        ho = load_jsonl_events(PROJECT_ROOT / "fixtures" / "heldout_events.jsonl")
        gt = load_json_file(PROJECT_ROOT / "fixtures" / "ground_truth.json")

        self.assertGreater(len(snaps), 10)
        self.assertGreater(len(trn), 50)
        self.assertGreater(len(ho), 50)

        trn_bhc = [s for s in gt["training"] if s.get("is_benign_high_cancel")]
        ho_bhc = [s for s in gt["heldout"] if s.get("is_benign_high_cancel")]
        self.assertGreaterEqual(len(trn_bhc), 3)
        self.assertGreaterEqual(len(ho_bhc), 3)

        timeline = build_event_timeline(trn)
        self.assertEqual(timeline.stats.malformed_events_rejected, 0)
        self.assertGreater(timeline.stats.duplicates_dropped, 0)
        self.assertGreater(timeline.stats.out_of_order_reordered, 0)


if __name__ == "__main__":
    unittest.main()
