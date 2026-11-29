"""Phase 4 tests: Paper-only rebalance proposal, policy limits, stale data, reconciliation, eval suite, CLI."""

from __future__ import annotations

from decimal import Decimal
import io
from contextlib import redirect_stdout
from pathlib import Path
import unittest

from ibkr_mcp_client.adapters.portfolio_research import ReadOnlyPortfolioResearchAdapter
from ibkr_mcp_client.audit import AuditRecorder
from ibkr_mcp_client.cli import main as cli_main
from ibkr_mcp_client.config import load_config
from ibkr_mcp_client.evaluation import run_evaluation_suite
from ibkr_mcp_client.mcp.client import MCPClient
from ibkr_mcp_client.mcp.transport import FakeIBKRMCPTransport
from ibkr_mcp_client.models import ApprovalStatus, OrderIntentMode, parse_utc_timestamp
from ibkr_mcp_client.security.auth import UserMediatedAuthorizer
from ibkr_mcp_client.workflows.analytics import analyze_portfolio
from ibkr_mcp_client.workflows.rebalance import (
    PolicyViolationError,
    ReconciliationRequiredError,
    generate_paper_rebalance_proposal,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestPhase4PaperProposalAndEval(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_config(PROJECT_ROOT / "configs" / "default_offline.json")
        assert self.config.fixtures is not None
        self.eval_dt = parse_utc_timestamp(self.config.clock_override_utc or "2026-11-28T14:30:00Z")
        self.audit = AuditRecorder(config_version=self.config.config_version)
        self.auth = UserMediatedAuthorizer(self.config.auth, clock=lambda: self.eval_dt)
        self.session = self.auth.create_offline_demo_session(now_utc=self.eval_dt)

    def _build_report_and_market(self, market_override: Path | None = None):
        assert self.config.fixtures is not None
        transport = FakeIBKRMCPTransport.from_fixture_config(
            self.config.fixtures, market_override_path=market_override
        )
        client = MCPClient(self.config, transport, self.auth, self.audit, clock=lambda: self.eval_dt)
        adapter = ReadOnlyPortfolioResearchAdapter(client, self.audit)
        account = adapter.fetch_account_summary("DU9990001", self.session)
        positions, pos_cite, pos_ts = adapter.fetch_positions("DU9990001", self.session)
        symbols = sorted({p.symbol for p in positions} | set(self.config.risk_policy.allowed_rebalance_symbols))
        market = adapter.fetch_market_snapshots(symbols, self.config.base_currency, self.session)
        report = analyze_portfolio(
            account=account,
            positions=positions,
            positions_citation=pos_cite,
            positions_as_of_utc=pos_ts,
            market=market,
            policy=self.config.risk_policy,
            evaluated_at_utc=self.config.clock_override_utc or "",
        )
        return report, market

    def test_paper_rebalance_resolves_all_concentration_breaches_and_cites_inputs(self) -> None:
        report, market = self._build_report_and_market()
        proposal = generate_paper_rebalance_proposal(report, market, self.config, self.audit)

        self.assertTrue(proposal.policy_passed)
        self.assertEqual(proposal.intent_mode, OrderIntentMode.PAPER_PROPOSAL_ONLY)
        self.assertEqual(proposal.approval_status, ApprovalStatus.PENDING_HUMAN_REVIEW)
        self.assertFalse(proposal.model_approved)
        self.assertEqual(len(proposal.post_trade_breaches), 0)
        self.assertGreater(len(proposal.legs), 0)
        self.assertLess(proposal.post_trade_hhi_nav, report.hhi_nav)
        self.assertGreaterEqual(len(proposal.citations), 3)

        for leg in proposal.legs:
            self.assertEqual(leg.intent_mode, OrderIntentMode.PAPER_PROPOSAL_ONLY)
            self.assertLessEqual(leg.estimated_notional_base, self.config.risk_policy.max_single_order_notional_gbp)

        # Deterministic idempotency key on identical state
        proposal_repeat = generate_paper_rebalance_proposal(
            report,
            market,
            self.config,
            self.audit,
            expected_reconciliation_hash=proposal.reconciliation_snapshot_hash,
        )
        self.assertEqual(proposal.idempotency_key, proposal_repeat.idempotency_key)

    def test_live_order_intent_and_model_approval_strictly_rejected(self) -> None:
        report, market = self._build_report_and_market()

        with self.assertRaises(PolicyViolationError):
            generate_paper_rebalance_proposal(
                report, market, self.config, self.audit, requested_intent_mode="LIVE"
            )

        with self.assertRaises(PolicyViolationError):
            generate_paper_rebalance_proposal(
                report, market, self.config, self.audit, model_approved=True
            )

    def test_reconciliation_mismatch_blocks_ambiguous_retry(self) -> None:
        report, market = self._build_report_and_market()
        with self.assertRaises(ReconciliationRequiredError):
            generate_paper_rebalance_proposal(
                report,
                market,
                self.config,
                self.audit,
                expected_reconciliation_hash="stale-snapshot-hash-0000",
            )

    def test_stale_market_data_fails_policy_review_and_emits_zero_legs(self) -> None:
        report, market = self._build_report_and_market(
            market_override=PROJECT_ROOT / "fixtures" / "stale_market_snapshots.json"
        )
        proposal = generate_paper_rebalance_proposal(report, market, self.config, self.audit)

        self.assertFalse(proposal.policy_passed)
        self.assertEqual(proposal.approval_status, ApprovalStatus.REJECTED_BY_POLICY)
        self.assertEqual(len(proposal.legs), 0)
        failed = {c.check_id for c in proposal.policy_checks if not c.passed}
        self.assertIn("freshness_check", failed)

    def test_evaluation_suite_passes_all_cases(self) -> None:
        suite = run_evaluation_suite(PROJECT_ROOT)
        self.assertTrue(suite.all_passed, f"Failed cases: {[c for c in suite.cases if not c.passed]}")
        self.assertEqual(suite.total, 6)

    def test_cli_demo_and_evaluate_commands_succeed_offline(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc_demo = cli_main(["demo"])
        output = buf.getvalue()
        self.assertEqual(rc_demo, 0)
        self.assertIn("Paper-Only Rebalance Proposal Preview", output)
        self.assertIn("PENDING_HUMAN_REVIEW", output)
        self.assertIn("Prompt Injection Guard", output)

        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            rc_eval = cli_main(["evaluate"])
        self.assertEqual(rc_eval, 0)
        self.assertIn("6/6 PASSED", buf2.getvalue())


if __name__ == "__main__":
    unittest.main()
