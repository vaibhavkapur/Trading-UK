"""Phase 1 tests: schema normalization, GBX->GBP scaling, UTC enforcement, FIX ingestion, and reconciliation."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import unittest

from tca_platform.adapters.json_loader import load_fix_execution_reports_jsonl
from tca_platform.domain.config import TCAConfig
from tca_platform.domain.models import FeeBreakdown, LiquidityFlag, Side
from tca_platform.domain.normalizer import (
    NormalizationError,
    normalize_child_fill,
    normalize_market_quote,
    normalize_parent_order,
    normalize_side,
    normalize_timestamp_utc,
)
from tca_platform.domain.reconciliation import reconcile_orders_and_fills

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestPhase1Foundation(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = TCAConfig()

    def test_side_normalization_aliases_and_sign_conventions(self) -> None:
        for raw in ("buy", "B", "1", "BOT", "long"):
            self.assertEqual(normalize_side(raw), Side.BUY)
            self.assertEqual(normalize_side(raw).sign, Decimal("1"))
        for raw in ("sell", "S", "2", "SLD", "5", "short"):
            self.assertEqual(normalize_side(raw), Side.SELL)
            self.assertEqual(normalize_side(raw).sign, Decimal("-1"))
        with self.assertRaises(NormalizationError):
            normalize_side("INVALID_SIDE")

    def test_gbx_minor_currency_scaling_to_gbp(self) -> None:
        fill = normalize_child_fill(
            {
                "fill_id": "F1",
                "parent_order_id": "P1",
                "instrument": "vod.l",
                "side": "1",
                "fill_qty": "1000",
                "fill_price": "74.50",
                "currency": "GBX",
                "exec_ts": "2026-03-18T09:05:00Z",
                "venue": "xlon",
                "fees": {"commission": "1.25"},
            },
            self.cfg,
        )
        self.assertEqual(fill.instrument, "VOD.L")
        self.assertEqual(fill.currency, "GBP")
        self.assertEqual(fill.original_currency, "GBX")
        self.assertEqual(fill.fill_price, Decimal("0.7450"))
        self.assertEqual(fill.fees.commission, Decimal("1.25"))

    def test_timestamp_requires_timezone_and_rejects_naive(self) -> None:
        dt = normalize_timestamp_utc("2026-03-18T10:00:00+01:00", "ts")
        self.assertEqual(dt, datetime(2026, 3, 18, 9, 0, 0, tzinfo=timezone.utc))

        fix_dt = normalize_timestamp_utc("20260318-09:01:15.250", "fix_ts")
        self.assertEqual(fix_dt, datetime(2026, 3, 18, 9, 1, 15, 250000, tzinfo=timezone.utc))

        with self.assertRaises(NormalizationError):
            normalize_timestamp_utc("2026-03-18T09:00:00", "naive_ts")

    def test_crossed_quote_and_inverted_order_timestamps_rejected(self) -> None:
        with self.assertRaises(NormalizationError):
            normalize_market_quote(
                {
                    "instrument": "VOD.L",
                    "ts": "2026-03-18T09:00:00Z",
                    "bid": "100.50",
                    "ask": "100.40",
                    "currency": "GBP",
                },
                self.cfg,
            )
        with self.assertRaises(NormalizationError):
            normalize_parent_order(
                {
                    "parent_order_id": "BAD-TS",
                    "instrument": "VOD.L",
                    "side": "BUY",
                    "target_qty": "100",
                    "currency": "GBP",
                    "decision_ts": "2026-03-18T09:05:00Z",
                    "arrival_ts": "2026-03-18T09:00:00Z",
                    "completion_ts": "2026-03-18T09:10:00Z",
                },
                self.cfg,
            )

    def test_fix_execution_report_jsonl_ingestion(self) -> None:
        fix_path = PROJECT_ROOT / "fixtures" / "sample_fix_exec_reports.jsonl"
        fills = load_fix_execution_reports_jsonl(fix_path, self.cfg)
        self.assertEqual(len(fills), 2)
        self.assertEqual(fills[0].fill_id, "EXEC-FILL-01")
        self.assertEqual(fills[0].currency, "GBP")
        self.assertEqual(fills[0].fill_price, Decimal("0.7450"))
        self.assertEqual(fills[0].liquidity_flag, LiquidityFlag.PASSIVE)
        self.assertEqual(fills[1].liquidity_flag, LiquidityFlag.AGGRESSIVE)

    def test_reconciliation_deduplicates_fills_and_prevents_fee_double_counting(self) -> None:
        parent = normalize_parent_order(
            {
                "parent_order_id": "P-FEE-1",
                "instrument": "HSBA.L",
                "side": "BUY",
                "target_qty": "1000",
                "currency": "GBP",
                "decision_ts": "2026-03-18T09:00:00Z",
                "arrival_ts": "2026-03-18T09:00:00Z",
                "completion_ts": "2026-03-18T09:10:00Z",
                "parent_level_fees": {"commission": "15.00", "venue_fee": "2.00"},
                "parent_fees_include_child_fees": True,
            },
            self.cfg,
        )
        fill1 = normalize_child_fill(
            {
                "fill_id": "F-1",
                "parent_order_id": "P-FEE-1",
                "instrument": "HSBA.L",
                "side": "BUY",
                "fill_qty": "600",
                "fill_price": "7.00",
                "currency": "GBP",
                "exec_ts": "2026-03-18T09:02:00Z",
                "venue": "XLON",
                "fees": {"commission": "9.00", "venue_fee": "1.20"},
            },
            self.cfg,
        )
        fill2 = normalize_child_fill(
            {
                "fill_id": "F-2",
                "parent_order_id": "P-FEE-1",
                "instrument": "HSBA.L",
                "side": "BUY",
                "fill_qty": "400",
                "fill_price": "7.10",
                "currency": "GBP",
                "exec_ts": "2026-03-18T09:05:00Z",
                "venue": "CHIX",
                "fees": {"commission": "6.00", "venue_fee": "0.80"},
            },
            self.cfg,
        )
        # Include an exact duplicate of fill1 to verify idempotent deduplication
        reconciled, global_issues = reconcile_orders_and_fills([parent], [fill1, fill1, fill2], self.cfg)
        self.assertEqual(len(global_issues), 0)
        rec = reconciled[0]
        self.assertFalse(rec.quarantined)
        self.assertEqual(rec.filled_qty, Decimal("1000"))
        self.assertEqual(rec.unfilled_qty, Decimal("0"))
        self.assertEqual(rec.duplicate_fill_ids_dropped, ("F-1",))
        # Fees MUST equal 17.00 (not 34.00 from double counting!)
        self.assertEqual(rec.total_fees.total, Decimal("17.00"))
        self.assertEqual(rec.total_fees, FeeBreakdown(commission=Decimal("15.00"), venue_fee=Decimal("2.00")))

    def test_reconciliation_quarantines_overfill_and_flags_orphan_fill(self) -> None:
        parent = normalize_parent_order(
            {
                "parent_order_id": "P-OVER",
                "instrument": "HSBA.L",
                "side": "BUY",
                "target_qty": "500",
                "currency": "GBP",
                "decision_ts": "2026-03-18T09:00:00Z",
                "arrival_ts": "2026-03-18T09:00:00Z",
                "completion_ts": "2026-03-18T09:10:00Z",
            },
            self.cfg,
        )
        over_fill = normalize_child_fill(
            {
                "fill_id": "F-OVER",
                "parent_order_id": "P-OVER",
                "instrument": "HSBA.L",
                "side": "BUY",
                "fill_qty": "600",
                "fill_price": "7.00",
                "currency": "GBP",
                "exec_ts": "2026-03-18T09:02:00Z",
                "venue": "XLON",
            },
            self.cfg,
        )
        orphan_fill = normalize_child_fill(
            {
                "fill_id": "F-ORPHAN",
                "parent_order_id": "DOES-NOT-EXIST",
                "instrument": "HSBA.L",
                "side": "BUY",
                "fill_qty": "100",
                "fill_price": "7.00",
                "currency": "GBP",
                "exec_ts": "2026-03-18T09:02:00Z",
                "venue": "XLON",
            },
            self.cfg,
        )
        reconciled, global_issues = reconcile_orders_and_fills([parent], [over_fill, orphan_fill], self.cfg)
        self.assertTrue(reconciled[0].quarantined)
        self.assertTrue(any(i.code == "OVERFILL_DETECTED" for i in reconciled[0].issues))
        self.assertTrue(any(i.code == "ORPHAN_CHILD_FILL" for i in global_issues))


if __name__ == "__main__":
    unittest.main()
