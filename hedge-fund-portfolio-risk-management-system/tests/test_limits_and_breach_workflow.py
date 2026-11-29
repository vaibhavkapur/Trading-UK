"""Tests for limit evaluation, escalation records, and separate breach acknowledgement."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from hedge_fund_risk.config import load_config
from hedge_fund_risk.limits import acknowledge_breach, evaluate_limits
from hedge_fund_risk.models import BreachStatus, LimitSeverity
from hedge_fund_risk.storage import RiskAuditStore
from hedge_fund_risk.engine import run_daily_risk

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestLimitsAndBreachWorkflow(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_config(REPO_ROOT / "configs" / "default_risk_config.json")

    def test_limit_severities_ok_warning_and_breach(self) -> None:
        metrics = {
            "gross_leverage": 1.20,               # OK (<1.60)
            "abs_net_exposure_pct_nav": 0.70,     # WARNING (>=0.65, <0.80)
            "max_single_name_equity_pct_nav": 0.25,  # BREACH (>=0.22)
            "hist_var_99_pct_nav": 0.015,         # OK
            "hist_es_99_pct_nav": 0.020,          # OK
            "worst_stress_loss_pct_nav": 0.060,   # OK
            "abs_non_gbp_net_pct_nav": 0.10,      # OK
            "illiquid_over_5d_pct_gross": 0.05,   # OK
        }
        evals, breaches = evaluate_limits(
            metrics=metrics,
            config=self.config,
            correlation_id="TEST-CORR-001",
            as_of_date="2026-06-15",
        )
        by_id = {e.limit_id: e for e in evals}
        self.assertEqual(by_id["LIM_GROSS_LEV"].severity, LimitSeverity.OK)
        self.assertEqual(by_id["LIM_NET_EXP"].severity, LimitSeverity.WARNING)
        self.assertEqual(by_id["LIM_SINGLE_NAME_EQ"].severity, LimitSeverity.BREACH)

        # Exactly 2 OPEN escalations created, neither auto-acknowledged
        self.assertEqual(len(breaches), 2)
        for br in breaches:
            self.assertEqual(br.status, BreachStatus.OPEN)
            self.assertIsNone(br.acknowledgement)

    def test_breach_acknowledged_separately_and_persisted(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "audit.sqlite"
            store = RiskAuditStore(db_path)

            report = run_daily_risk(
                config_path=REPO_ROOT / "configs" / "default_risk_config.json",
                positions_path=REPO_ROOT / "fixtures" / "positions.json",
                market_path=REPO_ROOT / "fixtures" / "market_snapshot.json",
                returns_path=REPO_ROOT / "fixtures" / "historical_returns.csv",
                stress_path=REPO_ROOT / "fixtures" / "stress_scenarios.json",
                correlation_id="TEST-ACK-RUN",
            )
            store.save_report(report)
            self.assertGreater(len(report.breaches), 0)

            target_id = report.breaches[0].breach_id
            # Before acknowledgement: status is OPEN
            before = store.get_breach(target_id)
            self.assertIsNotNone(before)
            assert before is not None
            self.assertEqual(before.status, BreachStatus.OPEN)
            self.assertIsNone(before.acknowledgement)

            # Separate acknowledgement persists to SQLite
            updated = store.record_breach_acknowledgement(
                breach_id=target_id,
                acknowledged_by="CRO Test",
                rationale="Approved temporary excess pending scheduled rebalance.",
                action_plan="Reduce position within 24h.",
            )
            self.assertEqual(updated.status, BreachStatus.ACKNOWLEDGED)
            self.assertIsNotNone(updated.acknowledgement)

            # Re-open store to verify durability
            store2 = RiskAuditStore(db_path)
            reloaded = store2.get_breach(target_id)
            self.assertIsNotNone(reloaded)
            assert reloaded is not None
            self.assertEqual(reloaded.status, BreachStatus.ACKNOWLEDGED)
            assert reloaded.acknowledgement is not None
            self.assertEqual(reloaded.acknowledgement.acknowledged_by, "CRO Test")

            # Duplicate acknowledgement is rejected
            with self.assertRaises(ValueError):
                store2.record_breach_acknowledgement(
                    breach_id=target_id,
                    acknowledged_by="CRO Test",
                    rationale="Duplicate",
                    action_plan="Duplicate",
                )

    def test_acknowledge_breach_rejects_empty_fields(self) -> None:
        _, breaches = evaluate_limits(
            metrics={
                "gross_leverage": 2.50,
                "abs_net_exposure_pct_nav": 0.1,
                "max_single_name_equity_pct_nav": 0.1,
                "hist_var_99_pct_nav": 0.01,
                "hist_es_99_pct_nav": 0.01,
                "worst_stress_loss_pct_nav": 0.01,
                "abs_non_gbp_net_pct_nav": 0.1,
                "illiquid_over_5d_pct_gross": 0.01,
            },
            config=self.config,
            correlation_id="TEST-VAL",
            as_of_date="2026-06-15",
        )
        with self.assertRaises(ValueError):
            acknowledge_breach(breaches[0], "", "reason", "plan")
        with self.assertRaises(ValueError):
            acknowledge_breach(breaches[0], "CRO", "   ", "plan")
        with self.assertRaises(ValueError):
            acknowledge_breach(breaches[0], "CRO", "reason", "")


if __name__ == "__main__":
    unittest.main()
