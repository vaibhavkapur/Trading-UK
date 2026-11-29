"""Phase 3 tests: borrow/liquidity gates, stale-data blocks, partial-fill leg-risk alerts, and recovery."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
import unittest

from ftse250_statarb.audit import AuditLogger
from ftse250_statarb.config import load_config
from ftse250_statarb.controls.filters import check_pair_open_gates
from ftse250_statarb.data.store import MarketDataStore
from ftse250_statarb.execution.simulator import TwoLegFillSimulator
from ftse250_statarb.models import PairDirection

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = ROOT / "fixtures" / "ftse250_synthetic_v1"
DEFAULT_CONFIG = ROOT / "configs" / "default.json"


class TestControlsAndLegRisk(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = load_config(DEFAULT_CONFIG)
        self.store = MarketDataStore.from_fixture_dir(FIXTURE_DIR)

    def tearDown(self) -> None:
        self.store.close()

    def test_missing_borrow_locate_blocks_opening_pair(self) -> None:
        # HLTN has UNAVAILABLE borrow locate on trading day index 165
        d = self.store.trading_dates[165]
        # SHORT_SPREAD shorts Leg A (HLTN)
        res = check_pair_open_gates(
            store=self.store,
            config=self.cfg,
            trade_date=d,
            leg_a="HLTN",
            leg_b="JNSN",
            direction=PairDirection.SHORT_SPREAD,
            target_shares_a=1000,
            target_shares_b=1000,
            current_gross_exposure_gbp=Decimal("0"),
            current_net_exposure_gbp=Decimal("0"),
            current_open_pairs=0,
            current_drawdown_pct=Decimal("0"),
        )
        self.assertFalse(res.allowed)
        self.assertTrue(any("missing_borrow_locate" in r for r in res.reasons))

    def test_illiquid_leg_blocks_opening_pair(self) -> None:
        # IVRY has low ADV (~£420k < £1.5M) and wide spread (~68bps > 35bps)
        d = self.store.trading_dates[165]
        res = check_pair_open_gates(
            store=self.store,
            config=self.cfg,
            trade_date=d,
            leg_a="JNSN",
            leg_b="IVRY",
            direction=PairDirection.SHORT_SPREAD,  # Long IVRY, Short JNSN (valid borrow)
            target_shares_a=1000,
            target_shares_b=1000,
            current_gross_exposure_gbp=Decimal("0"),
            current_net_exposure_gbp=Decimal("0"),
            current_open_pairs=0,
            current_drawdown_pct=Decimal("0"),
        )
        self.assertFalse(res.allowed)
        self.assertTrue(any("IVRY:illiquid_adv" in r for r in res.reasons))
        self.assertTrue(any("IVRY:wide_spread" in r for r in res.reasons))

    def test_stale_bar_and_exposure_caps_block_opening_pair(self) -> None:
        # ELMH has is_stale=True on trading day index 300
        d_stale = self.store.trading_dates[300]
        res_stale = check_pair_open_gates(
            store=self.store,
            config=self.cfg,
            trade_date=d_stale,
            leg_a="ELMH",
            leg_b="GRNT",
            direction=PairDirection.LONG_SPREAD,
            target_shares_a=500,
            target_shares_b=500,
            current_gross_exposure_gbp=Decimal("0"),
            current_net_exposure_gbp=Decimal("0"),
            current_open_pairs=0,
            current_drawdown_pct=Decimal("0"),
        )
        self.assertFalse(res_stale.allowed)
        self.assertTrue(any("ELMH:stale_data" in r for r in res_stale.reasons))

        # Gross exposure cap block on healthy pair ALBN/BRMR
        d_ok = self.store.trading_dates[200]
        res_cap = check_pair_open_gates(
            store=self.store,
            config=self.cfg,
            trade_date=d_ok,
            leg_a="ALBN",
            leg_b="BRMR",
            direction=PairDirection.LONG_SPREAD,
            target_shares_a=4000,
            target_shares_b=6000,
            current_gross_exposure_gbp=Decimal("390000.00"),
            current_net_exposure_gbp=Decimal("0.00"),
            current_open_pairs=3,
            current_drawdown_pct=Decimal("0.00"),
        )
        self.assertFalse(res_cap.allowed)
        self.assertTrue(any("gross_exposure_cap" in r for r in res_cap.reasons))

    def test_partial_fill_triggers_leg_risk_alert_and_deterministic_recovery(self) -> None:
        """Liquidity dip on GRNT (2025-01-17) creates partial fill -> LEG_RISK_ALERT -> unwind_excess."""
        pf_date = date.fromisoformat(self.store.scenario_markers["partial_fill_stress_date"])
        prev_idx = self.store.trading_dates.index(pf_date) - 1
        sig_date = self.store.trading_dates[prev_idx]

        audit = AuditLogger(self.cfg.config_version)
        sim = TwoLegFillSimulator(self.store, self.cfg, audit)
        cid = audit.next_correlation_id("PAIR", sig_date, "FNHV/GRNT")

        # Target ~£50k per leg; on pf_date GRNT 5% ADV cap is ~£21k (~40% fill) while FNHV fills 100%
        bar_a = self.store.get_bar(pf_date, "FNHV")
        bar_b = self.store.get_bar(pf_date, "GRNT")
        assert bar_a is not None and bar_b is not None
        target_a = int(Decimal("50000") / bar_a.raw_open_gbp)
        target_b = int(Decimal("50000") / bar_b.raw_open_gbp)

        outcome = sim.execute_pair_open(
            correlation_id=cid,
            pair_id="FNHV/GRNT",
            leg_a="FNHV",
            leg_b="GRNT",
            direction=PairDirection.LONG_SPREAD,
            target_shares_a=target_a,
            target_shares_b=target_b,
            signal_date=sig_date,
            exec_date=pf_date,
            enforce_leg_risk_recovery=True,
        )

        self.assertTrue(outcome.leg_risk_alerted)
        self.assertTrue(outcome.leg_risk_recovered)
        self.assertFalse(outcome.aborted)
        # Reconciled fill ratios must match within max_leg_imbalance_ratio after excess unwind
        final_ratio_a = abs(outcome.net_shares_a) / target_a
        final_ratio_b = abs(outcome.net_shares_b) / target_b
        self.assertAlmostEqual(final_ratio_a, final_ratio_b, delta=0.01)
        # Audit events linked by exact correlation ID
        event_types = [e.event_type for e in audit.events if e.correlation_id == cid]
        self.assertIn("LEG_RISK_ALERT", event_types)
        self.assertIn("LEG_RISK_RECOVERED", event_types)

    def test_zero_fill_on_short_leg_flattens_filled_long_leg_completely(self) -> None:
        """If short leg locate vanishes at exec open, filled long leg is unwound to zero."""
        d = self.store.trading_dates[165]  # HLTN has UNAVAILABLE locate
        prev_d = self.store.trading_dates[164]
        audit = AuditLogger(self.cfg.config_version)
        sim = TwoLegFillSimulator(self.store, self.cfg, audit)
        cid = audit.next_correlation_id("PAIR", prev_d, "JNSN/HLTN")

        # LONG_SPREAD: Buy JNSN (fills 100%), Short HLTN (0 fill due to missing locate)
        outcome = sim.execute_pair_open(
            correlation_id=cid,
            pair_id="JNSN/HLTN",
            leg_a="JNSN",
            leg_b="HLTN",
            direction=PairDirection.LONG_SPREAD,
            target_shares_a=2000,
            target_shares_b=2000,
            signal_date=prev_d,
            exec_date=d,
            enforce_leg_risk_recovery=True,
        )
        self.assertTrue(outcome.leg_risk_alerted)
        self.assertTrue(outcome.leg_risk_recovered)
        self.assertTrue(outcome.aborted)
        self.assertEqual(outcome.net_shares_a, 0)
        self.assertEqual(outcome.net_shares_b, 0)
        self.assertEqual(outcome.recovery_action, "flattened_unhedged_leg")

    def test_retry_then_unwind_policy_and_audit_secret_redaction(self) -> None:
        pf_date = date.fromisoformat(self.store.scenario_markers["partial_fill_stress_date"])
        sig_date = self.store.trading_dates[self.store.trading_dates.index(pf_date) - 1]
        retry_cfg = replace(
            self.cfg,
            execution=replace(self.cfg.execution, leg_risk_recovery_policy="retry_then_unwind"),
        )
        audit = AuditLogger(retry_cfg.config_version)
        audit.record(
            trade_date=pf_date,
            correlation_id="TEST-REDACT",
            event_type="DIAGNOSTIC",
            severity="INFO",
            pair_id="FNHV/GRNT",
            message="Check redaction",
            details={"api_key": "super-secret-value", "safe": "ok"},
        )
        self.assertEqual(audit.events[0].details["api_key"], "[REDACTED]")
        self.assertEqual(audit.events[0].details["safe"], "ok")

        sim = TwoLegFillSimulator(self.store, retry_cfg, audit)
        outcome = sim.execute_pair_open(
            correlation_id="TEST-RETRY",
            pair_id="FNHV/GRNT",
            leg_a="FNHV",
            leg_b="GRNT",
            direction=PairDirection.LONG_SPREAD,
            target_shares_a=10000,
            target_shares_b=20000,
            signal_date=sig_date,
            exec_date=pf_date,
            enforce_leg_risk_recovery=True,
        )
        self.assertTrue(outcome.leg_risk_alerted)
        self.assertTrue(outcome.leg_risk_recovered)
        self.assertGreaterEqual(len(outcome.fills), 3)  # initial 2 + retry + optional unwind


if __name__ == "__main__":
    unittest.main()
