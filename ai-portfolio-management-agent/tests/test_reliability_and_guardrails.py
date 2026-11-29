"""Unit tests for Phase 3: LLM guardrails, hallucination rejection, governance, and audit log."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Any, Dict

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from portfolio_agent.audit import AuditLogger, generate_rebalance_proposal
from portfolio_agent.io_loader import (
    load_json,
    load_market_data_file,
    load_policy_file,
    load_portfolio_file,
    parse_policy_config,
)
from portfolio_agent.llm import redact_secrets


class _StaticMockNarrator:
    def __init__(self, payload: Dict[str, Any], name: str = "mock_llm") -> None:
        self.payload = payload
        self.provider_name = name

    def generate_raw_narrative(self, valuation, optimization, market_data, policy) -> Dict[str, Any]:
        return self.payload


class _CrashingNarrator:
    provider_name = "crashing_llm"

    def generate_raw_narrative(self, valuation, optimization, market_data, policy) -> Dict[str, Any]:
        raise ConnectionError("Simulated upstream LLM timeout")


class TestReliabilityAndGuardrails(unittest.TestCase):
    def setUp(self) -> None:
        self.policy = load_policy_file(PROJECT_ROOT / "configs" / "default_policy.json")
        self.portfolio = load_portfolio_file(PROJECT_ROOT / "fixtures" / "portfolio_base.json")
        self.market = load_market_data_file(PROJECT_ROOT / "fixtures" / "market_data_base.json")
        self.base_proposal = generate_rebalance_proposal(
            self.portfolio, self.market, self.policy, correlation_id="test-base"
        )

    def test_hallucinated_holdings_are_rejected_and_weights_untouched(self) -> None:
        narrator = _StaticMockNarrator(
            {
                "headline": "Rebalance into NVDA and TSLA for higher growth",
                "summary": "Sell AZN_SYN and buy NVDA to improve portfolio return.",
                "key_drivers": ["Add NVDA 10.00%"],
                "risk_and_uncertainty": ["Market volatility applies."],
            }
        )
        prop = generate_rebalance_proposal(
            self.portfolio, self.market, self.policy, narrator=narrator
        )
        self.assertTrue(prop.narrative.fallback_used)
        self.assertTrue(
            any("HALLUCINATED_HOLDINGS_DETECTED" in r for r in prop.narrative.rejection_reasons)
        )
        self.assertNotIn("NVDA", prop.narrative.headline)
        self.assertEqual(prop.optimization.target_weights, self.base_proposal.optimization.target_weights)
        self.assertEqual(prop.optimization.trades, self.base_proposal.optimization.trades)

    def test_llm_cannot_override_optimizer_outputs(self) -> None:
        narrator = _StaticMockNarrator(
            {
                "headline": "Constrained rebalance summary",
                "summary": "Rebalancing UKX_ETF and GBP_CASH.",
                "key_drivers": ["Trim AZN_SYN"],
                "risk_and_uncertainty": ["Returns are uncertain."],
                "target_weights": {"GBP_CASH": "1.0000"},
                "approved": True,
            }
        )
        prop = generate_rebalance_proposal(
            self.portfolio, self.market, self.policy, narrator=narrator
        )
        self.assertTrue(prop.narrative.fallback_used)
        self.assertTrue(
            any("LLM_ATTEMPTED_OPTIMIZER_OVERRIDE" in r for r in prop.narrative.rejection_reasons)
        )
        self.assertEqual(prop.optimization.target_weights, self.base_proposal.optimization.target_weights)
        self.assertEqual(prop.approval_status, "HUMAN_REVIEW_REQUIRED")

    def test_llm_numeric_tampering_rejected(self) -> None:
        narrator = _StaticMockNarrator(
            {
                "headline": "Constrained rebalance trims AZN_SYN",
                "summary": "Rebalance sets AZN_SYN to 45.00% to maximize upside.",
                "key_drivers": ["Set AZN_SYN to 45.00%"],
                "risk_and_uncertainty": ["Model risk applies."],
            }
        )
        prop = generate_rebalance_proposal(
            self.portfolio, self.market, self.policy, narrator=narrator
        )
        self.assertTrue(prop.narrative.fallback_used)
        self.assertTrue(
            any("NUMERIC_MISMATCH_FOR_AZN_SYN" in r for r in prop.narrative.rejection_reasons)
        )

    def test_forbidden_approval_language_rejected(self) -> None:
        narrator = _StaticMockNarrator(
            {
                "headline": "Auto-approved rebalance ready to execute immediately",
                "summary": "This proposal is approved for live execution.",
                "key_drivers": ["Rebalance portfolio."],
                "risk_and_uncertainty": ["Standard risk."],
            }
        )
        prop = generate_rebalance_proposal(
            self.portfolio, self.market, self.policy, narrator=narrator
        )
        self.assertTrue(prop.narrative.fallback_used)
        self.assertTrue(
            any("FORBIDDEN_APPROVAL_LANGUAGE" in r for r in prop.narrative.rejection_reasons)
        )

    def test_crashing_narrator_falls_back_cleanly(self) -> None:
        prop = generate_rebalance_proposal(
            self.portfolio, self.market, self.policy, narrator=_CrashingNarrator()
        )
        self.assertEqual(prop.status, "PROPOSED")
        self.assertTrue(prop.narrative.fallback_used)
        self.assertEqual(prop.narrative.provider, "deterministic")
        self.assertTrue(any("NARRATOR_EXCEPTION" in r for r in prop.narrative.rejection_reasons))

    def test_missing_fx_blocks_proposal_and_suppresses_paper_intent(self) -> None:
        mkt_missing_fx = load_market_data_file(PROJECT_ROOT / "fixtures" / "market_data_missing_fx.json")
        prop = generate_rebalance_proposal(
            self.portfolio,
            mkt_missing_fx,
            self.policy,
            include_paper_intent=True,
        )
        self.assertEqual(prop.status, "BLOCKED")
        self.assertEqual(len(prop.optimization.trades), 0)
        self.assertIsNone(prop.paper_order_intent)
        self.assertGreater(len(prop.narrative.unavailable_inputs), 0)
        self.assertIn("MISSING_FX_RATE", prop.optimization.reason_codes)

    def test_governance_invariants_and_immutability(self) -> None:
        # Even if a config tries to set allow_model_approval=true, parser hard-enforces False.
        raw_cfg = load_json(PROJECT_ROOT / "configs" / "default_policy.json")
        raw_cfg["governance"]["allow_model_approval"] = True
        parsed = parse_policy_config(raw_cfg)
        self.assertFalse(parsed.governance.allow_model_approval)

        prop = generate_rebalance_proposal(
            self.portfolio, self.market, parsed, include_paper_intent=True
        )
        self.assertIsNotNone(prop.paper_order_intent)
        assert prop.paper_order_intent is not None
        self.assertEqual(prop.paper_order_intent.execution_intent, "PAPER_DEMO_ONLY")
        self.assertEqual(prop.paper_order_intent.approval_status, "HUMAN_REVIEW_REQUIRED")
        self.assertFalse(prop.paper_order_intent.model_approved)

        # Immutable frozen dataclass cannot be mutated post-hoc
        with self.assertRaises(FrozenInstanceError):
            prop.status = "APPROVED"  # type: ignore[misc]

    def test_secret_redaction_and_audit_log_recording(self) -> None:
        cleaned = redact_secrets("Using sk-abcdefghijklmnop1234 and Bearer tok_1234567890abcdef")
        self.assertNotIn("sk-abcdefghijklmnop1234", cleaned)
        self.assertNotIn("tok_1234567890abcdef", cleaned)
        self.assertIn("[REDACTED_SECRET]", cleaned)

        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "audit.jsonl"
            logger = AuditLogger(log_path)
            prop = generate_rebalance_proposal(
                self.portfolio,
                self.market,
                self.policy,
                correlation_id="corr-audit-check",
                audit_logger=logger,
            )
            lines = log_path.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 1)
            rec = json.loads(lines[0])
            self.assertEqual(rec["correlation_id"], "corr-audit-check")
            self.assertEqual(rec["proposal_id"], prop.proposal_id)
            self.assertEqual(rec["config_version"], self.policy.config_version)
            self.assertEqual(rec["input_digest_sha256"], prop.input_digest_sha256)
            self.assertEqual(rec["status"], "PROPOSED")


if __name__ == "__main__":
    unittest.main()
