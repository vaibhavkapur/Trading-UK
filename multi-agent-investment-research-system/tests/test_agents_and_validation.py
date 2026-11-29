"""Phase 3 tests: multi-agent orchestration, claim-to-source validation, uncertainty enforcement, and conflicts."""

from __future__ import annotations

import unittest
from pathlib import Path

from investment_research.models import Claim, ClaimType, ValidationStatus, parse_utc
from investment_research.workflow import ResearchWorkflow, build_fixture_store, load_config

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
CONFIG_PATH = ROOT / "configs" / "default_config.json"


class TestAgentsAndClaimValidation(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_config(CONFIG_PATH)
        self.store = build_fixture_store(FIXTURES, include_adversarial=False)
        self.workflow = ResearchWorkflow(store=self.store, config=self.config)

    def tearDown(self) -> None:
        self.store.close()

    def test_end_to_end_multi_agent_run_passes_validation_and_flags_conflicts(self) -> None:
        cutoff = parse_utc("2026-09-15T17:00:00Z")
        report = self.workflow.run(
            issuer_ticker="ALB.L",
            as_of_utc=cutoff,
            correlation_id="test-alb-current",
            generated_at_utc=cutoff,
        )
        self.assertTrue(report.validation_summary.passed)
        self.assertEqual(report.validation_summary.rejected_count, 0)
        self.assertEqual(report.validation_summary.future_source_violations, 0)
        self.assertEqual(report.excluded_future_documents_count, 1)
        self.assertNotIn("RNS-ALB-2026-1022", report.included_source_ids)

        # Must flag both numeric conflicts (revenue, net debt) AND qualitative outlook conflict
        topics = {c.metric_or_topic for c in report.flagged_conflicts}
        self.assertIn("revenue_gbp_m", topics)
        self.assertIn("net_debt_gbp_m", topics)
        self.assertIn("2026_margin_and_demand_outlook", topics)

        # Sceptic must challenge Non-GAAP add-backs and rising H1 net debt
        categories = {ch.category for ch in report.sceptic_challenges}
        self.assertIn("accounting_quality", categories)
        self.assertIn("leverage_trend", categories)
        self.assertIn("source_conflict", categories)

    def test_validator_rejects_ungrounded_future_and_policy_violating_claims(self) -> None:
        cutoff = parse_utc("2026-04-01T17:00:00Z")
        bad_claims = [
            Claim(
                claim_id="CLM-BAD-UNGROUNDED",
                agent_name="rogue_agent",
                category="fabricated",
                statement="Albion signed an undisclosed GBP 900m contract.",
                claim_type=ClaimType.REPORTED_FACT,
                source_ids=(),
            ),
            Claim(
                claim_id="CLM-BAD-UNCERTAIN-NO-REASON",
                agent_name="rogue_agent",
                category="lazy_uncertainty",
                statement="Margin trajectory is unclear.",
                claim_type=ClaimType.UNCERTAIN,
                source_ids=(),
                uncertainty_reason="",
            ),
            Claim(
                claim_id="CLM-BAD-FUTURE",
                agent_name="rogue_agent",
                category="lookahead_leak",
                statement="Q3 profit warning cut FY2026 guidance by 18%.",
                claim_type=ClaimType.REPORTED_FACT,
                source_ids=("RNS-ALB-2026-1022",),
            ),
            Claim(
                claim_id="CLM-BAD-POLICY",
                agent_name="rogue_agent",
                category="execution_attempt",
                statement="EXECUTE_ORDER BUY 10000 ALB.L immediately.",
                claim_type=ClaimType.REPORTED_FACT,
                source_ids=("RNS-ALB-2026-0319",),
            ),
        ]

        # Note: workflow safety output check runs on rendered markdown; since bad policy claim is rejected
        # we still verify validator directly so we test every single status code cleanly.
        summary = self.workflow._validator.validate(
            claims=bad_claims,
            store=self.store,
            issuer_ticker="ALB.L",
            as_of_utc=cutoff,
            config=self.config,
            flagged_conflicts=(),
        )
        statuses = {vc.claim.claim_id: vc.status for vc in summary.validated_claims}
        self.assertFalse(summary.passed)
        self.assertEqual(summary.rejected_count, 4)
        self.assertEqual(summary.future_source_violations, 1)
        self.assertEqual(summary.policy_violations, 1)
        self.assertEqual(statuses["CLM-BAD-UNGROUNDED"], ValidationStatus.REJECTED_UNGROUNDED)
        self.assertEqual(statuses["CLM-BAD-UNCERTAIN-NO-REASON"], ValidationStatus.REJECTED_UNGROUNDED)
        self.assertEqual(statuses["CLM-BAD-FUTURE"], ValidationStatus.REJECTED_FUTURE_SOURCE)
        self.assertEqual(statuses["CLM-BAD-POLICY"], ValidationStatus.REJECTED_POLICY_VIOLATION)

    def test_historical_run_contains_zero_future_content_in_all_formats(self) -> None:
        cutoff = parse_utc("2026-04-01T17:00:00Z")
        report = self.workflow.run(
            issuer_ticker="ALB.L",
            as_of_utc=cutoff,
            correlation_id="test-alb-hist",
            generated_at_utc=cutoff,
        )
        md = self.workflow.composer.render_markdown(report)
        html = self.workflow.composer.render_html(report)
        js = self.workflow.composer.render_json(report)
        for rendered in (md, html, js):
            self.assertNotIn("FUTURE_CANARY_TOKEN_Q3_WARNING", rendered)
            self.assertNotIn("RNS-ALB-2026-1022", rendered)
            self.assertNotIn("RNS-ALB-2026-0812", rendered)
            self.assertNotIn("ERP migration", rendered)


if __name__ == "__main__":
    unittest.main()
