from __future__ import annotations

from copy import deepcopy
from decimal import Decimal
import json
from pathlib import Path
import unittest

from fca_control_engine.cli import bootstrap_engine
from fca_control_engine.domain.governance import (
    GovernanceError,
    PolicyRegistry,
    StrategyRegistry,
    load_control_matrix,
    load_policy,
    parse_policy_dict,
)
from fca_control_engine.domain.models import (
    StrategyStatus,
    parse_utc,
    quantize_money,
    to_decimal,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestPhase1GovernanceAndContracts(unittest.TestCase):
    def test_control_matrix_covers_selected_fca_themes(self) -> None:
        matrix = load_control_matrix(PROJECT_ROOT / "configs" / "control_matrix.json")
        by_id = matrix.by_id()
        expected_ids = {
            "FCA-GOV-01",
            "FCA-GOV-02",
            "FCA-PTC-01",
            "FCA-PTC-02",
            "FCA-PTC-03",
            "FCA-PTC-04",
            "FCA-PTC-05",
            "FCA-REL-01",
            "FCA-REL-02",
            "FCA-AUD-01",
        }
        self.assertTrue(expected_ids.issubset(set(by_id.keys())))
        self.assertIn("not a certified regulatory compliance product", matrix.disclaimer.lower())
        self.assertGreaterEqual(len(matrix.applicability_assumptions), 3)
        for control in matrix.controls:
            self.assertTrue(control.owner_role)
            self.assertTrue(control.required_evidence)

    def test_policy_versioning_immutability_and_dual_control(self) -> None:
        p1 = load_policy(PROJECT_ROOT / "configs" / "policy_v1.json")
        p2 = load_policy(PROJECT_ROOT / "configs" / "policy_v2.json")
        self.assertNotEqual(p1.checksum_sha256, p2.checksum_sha256)
        self.assertEqual(p1.base_currency, "GBP")
        self.assertEqual(p1.rounding_mode, "ROUND_HALF_EVEN")

        registry = PolicyRegistry([p1, p2], active_version=p1.policy_version)
        self.assertEqual(registry.active_policy.policy_version, p1.policy_version)
        registry.activate(p2.policy_version)
        self.assertEqual(registry.active_policy.policy_version, p2.policy_version)
        self.assertEqual(len(registry.activation_history), 2)

        # Mutating an existing version identifier with different limits violates immutability
        raw_p1 = json.loads((PROJECT_ROOT / "configs" / "policy_v1.json").read_text(encoding="utf-8"))
        mutated = deepcopy(raw_p1)
        mutated["global_max_gross_notional_gbp"] = "999999.00"
        mutated_policy = parse_policy_dict(mutated)
        with self.assertRaises(GovernanceError):
            registry.register(mutated_policy)

        # Self-approved policy change must be rejected
        self_approved = deepcopy(raw_p1)
        self_approved["change_approval"]["approved_by"] = self_approved["change_approval"]["requested_by"]
        with self.assertRaises(GovernanceError):
            parse_policy_dict(self_approved)

        # Missing test evidence reference must be rejected
        no_evidence = deepcopy(raw_p1)
        no_evidence["change_approval"]["test_evidence_ref"] = ""
        with self.assertRaises(GovernanceError):
            parse_policy_dict(no_evidence)

    def test_policy_switch_is_audited(self) -> None:
        engine, _, store = bootstrap_engine(PROJECT_ROOT)
        try:
            p2 = engine.switch_policy(
                policy_version="2026.02.0-v2",
                actor="head.risk@demo.local",
                correlation_id="CORR-POL-SWITCH-01",
            )
            self.assertEqual(p2.policy_version, "2026.02.0-v2")
            events = engine.audit_sink.list_events()
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0].event_type, "POLICY_ACTIVATED")
            self.assertEqual(events[0].payload["new_policy_version"], "2026.02.0-v2")
        finally:
            store.close()

    def test_strategy_registry_statuses(self) -> None:
        reg = StrategyRegistry.from_file(PROJECT_ROOT / "configs" / "strategies.json")
        self.assertEqual(reg.get("UK-EQ-MM-01").status, StrategyStatus.APPROVED)
        self.assertEqual(reg.get("UK-EQ-EXP-99").status, StrategyStatus.TESTING)
        self.assertEqual(reg.get("UK-EQ-LEG-00").status, StrategyStatus.RETIRED)
        self.assertIsNone(reg.get("UNKNOWN-STRAT"))

    def test_exact_decimal_rounding_and_utc_timestamp_semantics(self) -> None:
        # Raw floats are rejected to prevent IEEE-754 precision drift
        with self.assertRaises(ValueError):
            to_decimal(115.20, "limit_price")

        self.assertEqual(quantize_money(Decimal("10.005"), "ROUND_HALF_EVEN"), Decimal("10.00"))
        self.assertEqual(quantize_money(Decimal("10.015"), "ROUND_HALF_EVEN"), Decimal("10.02"))
        self.assertEqual(quantize_money(Decimal("10.005"), "ROUND_HALF_UP"), Decimal("10.01"))

        # Naive timestamps without timezone must be rejected
        with self.assertRaises(ValueError):
            parse_utc("2026-03-10T09:30:00")
        dt = parse_utc("2026-03-10T09:30:00Z")
        self.assertEqual(dt.tzinfo.utcoffset(dt).total_seconds(), 0)


if __name__ == "__main__":
    unittest.main()
