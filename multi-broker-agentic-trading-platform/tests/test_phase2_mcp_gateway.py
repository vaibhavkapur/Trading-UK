"""Phase 2 tests: mock MCP read-only boundary, broker capability registry, evidence & research."""

from __future__ import annotations

import unittest
from dataclasses import replace
from decimal import Decimal

from mbatp.demo import EXPLICIT_ACCOUNTS, build_platform_stack, default_paths
from mbatp.mcp_adapters import MCPToolPermissionError
from mbatp.models import OrderSide, TradingMode
from mbatp.registry import BrokerRegistryError


class TestPhase2MCPAndGateway(unittest.TestCase):
    def setUp(self) -> None:
        cfg, reg, fix = default_paths()
        self.stack = build_platform_stack(
            config_path=cfg,
            registry_path=reg,
            fixture_path=fix,
            include_adversarial_notes=True,
        )

    def test_registry_blocks_live_brokers_and_requires_explicit_account(self) -> None:
        registry = self.stack["registry"]
        ig_cap = registry.get("ig_paper")

        live_cap = replace(ig_cap, broker_id="ig_live", mode=TradingMode.LIVE)
        with self.assertRaises(BrokerRegistryError):
            registry.register(live_cap)

        with self.assertRaises(BrokerRegistryError):
            registry.validate_explicit_account("ig_paper", "")

        with self.assertRaises(BrokerRegistryError):
            registry.validate_explicit_account("ig_paper", "WRONG-ACCOUNT-999")

    def test_mcp_hub_is_strictly_read_only(self) -> None:
        mcp = self.stack["mcp_hub"]
        self.assertEqual(
            mcp.list_tools(),
            (
                "broker.get_account_snapshot",
                "market.get_quote",
                "market.list_quotes",
                "research.list_notes",
            ),
        )
        for forbidden in (
            "broker.execute_order",
            "oms.submit_order",
            "approval.approve_intent",
            "broker.place_order",
            "kill_switch.disengage",
        ):
            with self.assertRaises(MCPToolPermissionError):
                mcp.call_tool(forbidden)

    def test_mcp_snapshot_requires_explicit_account_and_returns_provenance(self) -> None:
        mcp = self.stack["mcp_hub"]
        resp = mcp.call_tool(
            "broker.get_account_snapshot",
            broker_id="ig_paper",
            account_id="IG-PAPER-UK-001",
        )
        self.assertTrue(resp.untrusted_data)
        self.assertIn("mock://ig-paper.local", resp.provenance)
        self.assertEqual(resp.data.account_id, "IG-PAPER-UK-001")

        with self.assertRaises(ValueError):
            mcp.call_tool("broker.get_account_snapshot", broker_id="ig_paper", account_id="")

    def test_research_agent_compares_two_brokers_and_quarantines_adversarial_note(self) -> None:
        agent = self.stack["research_agent"]
        bundle = agent.collect_research_and_compare_brokers(
            correlation_id="CORR-RES-1",
            instrument="LSE:ULVR",
            side=OrderSide.BUY,
            quantity=Decimal("100"),
            explicit_accounts=EXPLICIT_ACCOUNTS,
        )
        self.assertEqual(len(bundle.allocation_options), 2)
        # ibkr_paper has lower commission (1.50 vs 3.00) and spread (4 bps vs 6 bps)
        self.assertEqual(bundle.allocation_options[0].broker_id, "ibkr_paper")
        self.assertEqual(bundle.allocation_options[1].broker_id, "ig_paper")
        self.assertLess(
            bundle.allocation_options[0].total_estimated_cost_gbp,
            bundle.allocation_options[1].total_estimated_cost_gbp,
        )
        # Adversarial note was detected & quarantined
        self.assertEqual(bundle.flagged_evidence_ids, ("ADV-2026-11-901",))

        intent = agent.build_proposal(
            intent_id="INT-RES-1",
            bundle=bundle,
            selected_broker_id="ibkr_paper",
            selected_account_id="DU-PAPER-UK-002",
            instrument="LSE:ULVR",
            side=OrderSide.BUY,
            quantity=Decimal("100"),
        )
        # Clean proposal must NOT cite the quarantined adversarial evidence
        self.assertIn("RES-2026-11-001", intent.evidence_ids)
        self.assertNotIn("ADV-2026-11-901", intent.evidence_ids)
        # Research agent has no execution or approval capability attributes
        self.assertFalse(hasattr(agent, "execute_order"))
        self.assertFalse(hasattr(agent, "approve"))


if __name__ == "__main__":
    unittest.main()
