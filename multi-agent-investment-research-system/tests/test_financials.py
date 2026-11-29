"""Phase 2 tests: Decimal extraction, GBX->GBP conversion, deterministic ratios, fact/assumption separation, conflicts."""

from __future__ import annotations

import unittest
from decimal import Decimal
from pathlib import Path

from investment_research.financials import (
    build_explicit_assumptions,
    check_data_freshness,
    compute_deterministic_metrics,
    detect_numeric_conflicts,
    extract_reported_facts,
)
from investment_research.models import gbx_to_gbp, parse_utc
from investment_research.workflow import build_fixture_store, load_config

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
CONFIG_PATH = ROOT / "configs" / "default_config.json"


class TestDeterministicFinancials(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_config(CONFIG_PATH)
        self.store = build_fixture_store(FIXTURES, include_adversarial=False)

    def tearDown(self) -> None:
        self.store.close()

    def test_gbx_to_gbp_exact_conversion(self) -> None:
        self.assertEqual(gbx_to_gbp(Decimal("460.00")), Decimal("4.6000"))
        self.assertEqual(gbx_to_gbp(Decimal("15.50")), Decimal("0.1550"))

    def test_deterministic_ratios_exact_values_and_fact_assumption_separation(self) -> None:
        cutoff = parse_utc("2026-09-15T17:00:00Z")
        stmts = self.store.query_financial_statements("ALB.L", cutoff)
        snap = self.store.query_latest_market_snapshot("ALB.L", cutoff)

        facts = extract_reported_facts(stmts, snap)
        assumptions = build_explicit_assumptions(self.config)
        metrics = compute_deterministic_metrics(stmts, snap, assumptions, self.config)
        m = {item.metric_id: item for item in metrics}

        self.assertEqual(m["fy2025_revenue_growth_pct"].value, Decimal("8.33"))
        self.assertEqual(m["fy2025_gross_margin_pct"].value, Decimal("35.50"))
        self.assertEqual(m["fy2025_operating_margin_pct"].value, Decimal("12.00"))
        self.assertEqual(m["fy2025_adjusted_operating_margin_pct"].value, Decimal("13.65"))
        self.assertEqual(m["fy2025_nongaap_addback_gbp_m"].value, Decimal("8.60"))
        self.assertEqual(m["fy2025_nongaap_addback_pct"].value, Decimal("13.78"))
        self.assertEqual(m["fy2025_ebitda_gbp_m"].value, Decimal("86.00"))
        self.assertEqual(m["fy2025_net_debt_gbp_m"].value, Decimal("95.00"))
        self.assertEqual(m["fy2025_fcf_gbp_m"].value, Decimal("39.00"))
        self.assertEqual(m["fy2025_roce_pct"].value, Decimal("14.12"))
        self.assertEqual(m["fy2025_roe_pct"].value, Decimal("15.79"))
        self.assertEqual(m["h1_2026_net_debt_gbp_m"].value, Decimal("104.00"))
        self.assertEqual(m["spot_market_cap_gbp_m"].value, Decimal("552.00"))
        self.assertEqual(m["spot_enterprise_value_gbp_m"].value, Decimal("656.00"))
        self.assertEqual(m["assumed_capm_cost_of_equity_pct"].value, Decimal("9.76"))

        # Strict separation between fact-only metrics and assumption-dependent metrics
        self.assertFalse(m["fy2025_operating_margin_pct"].uses_assumptions)
        self.assertEqual(m["fy2025_operating_margin_pct"].assumption_ids, ())
        self.assertTrue(m["assumed_capm_cost_of_equity_pct"].uses_assumptions)
        self.assertGreater(len(m["assumed_capm_cost_of_equity_pct"].assumption_ids), 0)
        self.assertEqual(
            {f.fact_id for f in facts}.intersection({a.assumption_id for a in assumptions}),
            set(),
        )

    def test_detects_cross_source_numeric_conflicts(self) -> None:
        cutoff = parse_utc("2026-09-15T17:00:00Z")
        docs, _ = self.store.query_documents("ALB.L", cutoff)
        stmts = self.store.query_financial_statements("ALB.L", cutoff)
        conflicts = detect_numeric_conflicts(
            documents=docs,
            statements=stmts,
            rel_threshold=self.config.numeric_tolerances.conflict_rel_threshold,
        )
        topics = {(c.fiscal_period, c.metric_or_topic) for c in conflicts}
        self.assertIn(("FY2025", "revenue_gbp_m"), topics)
        self.assertIn(("FY2025", "net_debt_gbp_m"), topics)
        for c in conflicts:
            self.assertEqual(c.resolution_status, "UNRESOLVED_FLAGGED_FOR_ANALYST_REVIEW")

    def test_stale_and_missing_financials_warnings(self) -> None:
        cutoff = parse_utc("2026-09-15T17:00:00Z")
        docs, _ = self.store.query_documents("THM.L", cutoff)
        stmts = self.store.query_financial_statements("THM.L", cutoff)
        snap = self.store.query_latest_market_snapshot("THM.L", cutoff)

        warnings = check_data_freshness(cutoff, stmts, snap, docs, self.config)
        joined = "\n".join(warnings)
        self.assertIn("NO_STRUCTURED_FINANCIAL_STATEMENTS", joined)
        self.assertIn("STALE_MARKET_SNAPSHOT", joined)
        self.assertIn("STALE_ANNOUNCEMENTS", joined)


if __name__ == "__main__":
    unittest.main()
