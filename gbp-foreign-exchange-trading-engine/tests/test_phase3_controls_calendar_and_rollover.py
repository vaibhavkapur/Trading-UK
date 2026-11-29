from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import unittest

from gbp_fx.calendar import (
    classify_session,
    count_rollover_days,
    is_fx_weekend_closed,
    is_rollover_blackout,
    is_us_uk_dst_mismatch,
)
from gbp_fx.config import CostAssumptions, RiskLimits, redact_secrets
from gbp_fx.execution.brokers import LocalPaperFXBroker
from gbp_fx.execution.reconciler import ExecutionReconciler
from gbp_fx.execution.rollover import RolloverModel
from gbp_fx.models import FXQuote, OrderIntent, OrderSide, OrderStatus, QuoteType, SessionName


class TestPhase3ControlsCalendarAndRollover(unittest.TestCase):
    def test_dst_weekend_and_rollover_boundaries(self) -> None:
        # Winter (EST = UTC-5): Friday 2024-01-12 17:00 NY == 22:00 UTC
        self.assertFalse(is_fx_weekend_closed(datetime(2024, 1, 12, 21, 30, tzinfo=timezone.utc)))
        self.assertTrue(is_fx_weekend_closed(datetime(2024, 1, 12, 22, 0, tzinfo=timezone.utc)))
        self.assertTrue(is_fx_weekend_closed(datetime(2024, 1, 14, 21, 59, tzinfo=timezone.utc)))
        self.assertFalse(is_fx_weekend_closed(datetime(2024, 1, 14, 22, 0, tzinfo=timezone.utc)))

        # US/UK DST Mismatch week (US entered EDT on 2024-03-10, UK still on GMT until 2024-03-31)
        mismatch_dt = datetime(2024, 3, 15, 21, 0, tzinfo=timezone.utc)  # Fri 17:00 EDT == 21:00 UTC
        self.assertTrue(is_us_uk_dst_mismatch(mismatch_dt))
        self.assertTrue(is_fx_weekend_closed(mismatch_dt))
        self.assertEqual(classify_session(mismatch_dt), SessionName.WEEKEND_CLOSED)

        # Daily rollover blackout at 17:00 NY (21:00 UTC in EDT, 22:00 UTC in EST)
        self.assertTrue(is_rollover_blackout(datetime(2024, 6, 12, 21, 0, tzinfo=timezone.utc)))
        self.assertFalse(is_rollover_blackout(datetime(2024, 6, 12, 22, 0, tzinfo=timezone.utc)))
        self.assertTrue(is_rollover_blackout(datetime(2024, 1, 10, 22, 0, tzinfo=timezone.utc)))

    def test_wednesday_triple_rollover_and_carry_directionality(self) -> None:
        # Tuesday 2024-06-11 20:00 UTC -> Wednesday 2024-06-12 00:00 UTC crosses Tue 17:00 NY (1x)
        days_tue, ev_tue = count_rollover_days(
            datetime(2024, 6, 11, 20, 0, tzinfo=timezone.utc),
            datetime(2024, 6, 12, 0, 0, tzinfo=timezone.utc),
            wednesday_triple=True,
        )
        self.assertEqual((days_tue, ev_tue), (1, 1))

        # Wednesday 2024-06-12 20:00 UTC -> Thursday 2024-06-13 00:00 UTC crosses Wed 17:00 NY (3x)
        days_wed, ev_wed = count_rollover_days(
            datetime(2024, 6, 12, 20, 0, tzinfo=timezone.utc),
            datetime(2024, 6, 13, 0, 0, tzinfo=timezone.utc),
            wednesday_triple=True,
        )
        self.assertEqual((days_wed, ev_wed), (3, 1))

        costs = CostAssumptions(enable_rollover=True, broker_financing_markup_bps=Decimal("50"))
        model = RolloverModel(costs)
        ts = datetime(2024, 6, 12, 22, 0, tzinfo=timezone.utc)
        quotes = {"GBP/JPY": FXQuote("GBP/JPY", ts, Decimal("200.000"), Decimal("200.020"))}

        # Long GBP/JPY (GBP 4.75% - JPY 0.25% - 0.50% markup = +4.00% net carry)
        est_1d = model.estimate_rollover("GBP/JPY", Decimal("100000"), 1, quotes)
        est_3d = model.estimate_rollover("GBP/JPY", Decimal("100000"), 3, quotes)
        est_short = model.estimate_rollover("GBP/JPY", Decimal("-100000"), 1, quotes)

        self.assertGreater(est_1d.rollover_pnl_gbp, Decimal("0.00"))
        self.assertLess(est_short.rollover_pnl_gbp, Decimal("0.00"))
        # 3-day Wednesday swap ~ 3x 1-day swap within 1p rounding
        self.assertLessEqual(abs(est_3d.rollover_pnl_gbp - est_1d.rollover_pnl_gbp * Decimal("3")), Decimal("0.02"))

    def test_pre_trade_blocks_reference_missing_stale_weekend_and_rollover(self) -> None:
        broker = LocalPaperFXBroker(Decimal("100000.00"), CostAssumptions(), RiskLimits())
        t_open = datetime(2024, 6, 12, 13, 0, tzinfo=timezone.utc)
        valid_q = FXQuote("GBP/USD", t_open, Decimal("1.27500"), Decimal("1.27510"), QuoteType.EXECUTABLE, "test")

        # 1. Missing quote -> blocked
        d_miss, f_miss = broker.submit_order(
            OrderIntent("o-miss", "c1", "GBP/USD", OrderSide.BUY, Decimal("10000"), t_open, "t"),
            None,
            {},
            t_open,
        )
        self.assertFalse(d_miss.allowed)
        self.assertEqual(d_miss.code, "MISSING_QUOTE")
        self.assertIsNone(f_miss)

        # 2. Reference rate -> blocked
        ref_q = FXQuote("GBP/USD", t_open, Decimal("1.27505"), Decimal("1.27505"), QuoteType.REFERENCE, "boe")
        d_ref, _ = broker.submit_order(
            OrderIntent("o-ref", "c2", "GBP/USD", OrderSide.BUY, Decimal("10000"), t_open, "t"),
            ref_q,
            {"GBP/USD": ref_q},
            t_open,
        )
        self.assertFalse(d_ref.allowed)
        self.assertEqual(d_ref.code, "REFERENCE_RATE_NON_EXECUTABLE")

        # 3. Stale quote -> blocked
        stale_q = FXQuote(
            "GBP/USD",
            datetime(2024, 6, 12, 5, 0, tzinfo=timezone.utc),  # 8h old > 4h limit
            Decimal("1.27500"),
            Decimal("1.27510"),
        )
        d_stale, _ = broker.submit_order(
            OrderIntent("o-stale", "c3", "GBP/USD", OrderSide.BUY, Decimal("10000"), t_open, "t"),
            stale_q,
            {"GBP/USD": stale_q},
            t_open,
        )
        self.assertFalse(d_stale.allowed)
        self.assertEqual(d_stale.code, "STALE_QUOTE_GUARD")

        # 4. Weekend closure -> blocked
        t_wk = datetime(2024, 6, 15, 12, 0, tzinfo=timezone.utc)  # Saturday
        q_wk = FXQuote("GBP/USD", t_wk, Decimal("1.27500"), Decimal("1.27510"))
        d_wk, _ = broker.submit_order(
            OrderIntent("o-wk", "c4", "GBP/USD", OrderSide.BUY, Decimal("10000"), t_wk, "t"),
            q_wk,
            {"GBP/USD": q_wk},
            t_wk,
        )
        self.assertFalse(d_wk.allowed)
        self.assertEqual(d_wk.code, "WEEKEND_MARKET_CLOSED")

        # 5. Rollover blackout -> blocked
        t_roll = datetime(2024, 6, 12, 21, 0, tzinfo=timezone.utc)  # 17:00 EDT
        q_roll = FXQuote("GBP/USD", t_roll, Decimal("1.27500"), Decimal("1.27510"))
        d_roll, _ = broker.submit_order(
            OrderIntent("o-roll", "c5", "GBP/USD", OrderSide.BUY, Decimal("10000"), t_roll, "t"),
            q_roll,
            {"GBP/USD": q_roll},
            t_roll,
        )
        self.assertFalse(d_roll.allowed)
        self.assertEqual(d_roll.code, "ROLLOVER_BLACKOUT_WINDOW")

        # Sanity: valid quote during London/NY overlap succeeds
        d_ok, f_ok = broker.submit_order(
            OrderIntent("o-ok", "c6", "GBP/USD", OrderSide.BUY, Decimal("10000"), t_open, "t"),
            valid_q,
            {"GBP/USD": valid_q},
            t_open,
        )
        self.assertTrue(d_ok.allowed)
        self.assertIsNotNone(f_ok)

    def test_drawdown_circuit_breaker_halts_entries_allows_exits_and_resets(self) -> None:
        limits = RiskLimits(drawdown_circuit_breaker_pct=Decimal("0.08"))
        broker = LocalPaperFXBroker(Decimal("100000.00"), CostAssumptions(), limits)
        t = datetime(2024, 6, 12, 13, 0, tzinfo=timezone.utc)
        q = FXQuote("GBP/USD", t, Decimal("1.27500"), Decimal("1.27510"))

        # Open an initial long position
        d_open, _ = broker.submit_order(
            OrderIntent("cb-open", "corr-cb", "GBP/USD", OrderSide.BUY, Decimal("20000"), t, "t"),
            q,
            {"GBP/USD": q},
            t,
        )
        self.assertTrue(d_open.allowed)

        # Trip circuit breaker (10% drawdown > 8% threshold)
        broker.risk_engine.update_drawdown(Decimal("100000.00"), t)
        broker.risk_engine.update_drawdown(Decimal("90000.00"), t)
        self.assertTrue(broker.risk_engine.circuit_breaker_active)

        # Risk-increasing BUY is rejected
        d_inc, f_inc = broker.submit_order(
            OrderIntent("cb-add", "corr-cb", "GBP/USD", OrderSide.BUY, Decimal("10000"), t, "t"),
            q,
            {"GBP/USD": q},
            t,
        )
        self.assertFalse(d_inc.allowed)
        self.assertEqual(d_inc.code, "CIRCUIT_BREAKER_ACTIVE")
        self.assertIsNone(f_inc)

        # Risk-reducing SELL exit is still permitted
        d_red, f_red = broker.submit_order(
            OrderIntent("cb-exit", "corr-cb", "GBP/USD", OrderSide.SELL, Decimal("20000"), t, "t", reduce_only=True),
            q,
            {"GBP/USD": q},
            t,
        )
        self.assertTrue(d_red.allowed)
        self.assertEqual(d_red.code, "APPROVED_RISK_REDUCING")
        self.assertIsNotNone(f_red)

        # Operator reset restores normal entries
        broker.risk_engine.reset_circuit_breaker("reviewed loss", t, broker.cash_gbp)
        self.assertFalse(broker.risk_engine.circuit_breaker_active)

    def test_exposure_limits_reconciler_and_secret_redaction(self) -> None:
        # Exposure cap enforcement
        tight_limits = RiskLimits(
            max_single_pair_notional_gbp=Decimal("50000"),
            max_gross_exposure_gbp=Decimal("60000"),
            max_net_currency_exposure_gbp=Decimal("55000"),
        )
        broker = LocalPaperFXBroker(Decimal("100000.00"), CostAssumptions(), tight_limits)
        t = datetime(2024, 6, 12, 13, 0, tzinfo=timezone.utc)
        q_gu = FXQuote("GBP/USD", t, Decimal("1.25000"), Decimal("1.25010"))
        q_gj = FXQuote("GBP/JPY", t, Decimal("200.000"), Decimal("200.020"))

        # Order for 80k GBP/USD gets capped down to 50k single-pair limit
        d1, f1 = broker.submit_order(
            OrderIntent("cap-1", "c-cap", "GBP/USD", OrderSide.BUY, Decimal("80000"), t, "t"),
            q_gu,
            {"GBP/USD": q_gu, "GBP/JPY": q_gj},
            t,
        )
        self.assertTrue(d1.allowed)
        self.assertEqual(d1.code, "APPROVED_CAPPED")
        assert f1 is not None
        self.assertEqual(f1.units, Decimal("50000"))

        # Second order for 20k GBP/JPY would bring gross exposure to 70k > 60k limit -> rejected
        d2, _ = broker.submit_order(
            OrderIntent("cap-2", "c-cap", "GBP/JPY", OrderSide.BUY, Decimal("20000"), t, "t"),
            q_gj,
            {"GBP/USD": q_gu, "GBP/JPY": q_gj},
            t,
        )
        self.assertFalse(d2.allowed)
        self.assertEqual(d2.code, "MAX_GROSS_EXPOSURE_EXCEEDED")

        # Ambiguous timeout reconciliation
        rec = ExecutionReconciler()
        intent = OrderIntent("amb-001", "corr-amb", "GBP/USD", OrderSide.BUY, Decimal("25000"), t, "t")
        self.assertEqual(rec.register_submission(intent), OrderStatus.PENDING)
        self.assertEqual(rec.mark_ambiguous("amb-001", t), OrderStatus.AMBIGUOUS_PENDING_RECON)
        self.assertFalse(rec.can_submit_retry("amb-001"))

        # Venue already filled -> retry forbidden
        r_filled = rec.reconcile_with_venue(
            "amb-001", {"amb-001": {"status": "FILLED", "fill_id": "V-999"}}, t
        )
        self.assertFalse(r_filled.allow_retry)
        self.assertEqual(r_filled.venue_fill_id, "V-999")

        # Secret redaction
        sanitized = redact_secrets(
            {"api_token": "super-secret-value", "Authorization": "Bearer abc123", "pair": "GBP/USD"}
        )
        self.assertEqual(sanitized["api_token"], "***REDACTED***")
        self.assertEqual(sanitized["Authorization"], "***REDACTED***")
        self.assertEqual(sanitized["pair"], "GBP/USD")


if __name__ == "__main__":
    unittest.main()
