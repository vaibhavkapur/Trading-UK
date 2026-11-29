"""Integration and deterministic replay tests for Phase 4: scenarios, API, HTML dashboard, and CLI."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from portfolio_agent.api import handle_analyze, handle_health, handle_propose, handle_scenarios
from portfolio_agent.audit import generate_rebalance_proposal
from portfolio_agent.cli import main as cli_main
from portfolio_agent.io_loader import (
    load_json,
    load_market_data_file,
    load_policy_file,
    load_portfolio_file,
    load_scenarios_file,
)
from portfolio_agent.report import write_html_dashboard
from portfolio_agent.scenarios import run_scenario_suite


class TestIntegrationAndReplay(unittest.TestCase):
    def setUp(self) -> None:
        self.policy = load_policy_file(PROJECT_ROOT / "configs" / "default_policy.json")
        self.portfolio = load_portfolio_file(PROJECT_ROOT / "fixtures" / "portfolio_base.json")
        self.market = load_market_data_file(PROJECT_ROOT / "fixtures" / "market_data_base.json")
        self.scenarios = load_scenarios_file(PROJECT_ROOT / "fixtures" / "scenarios.json")

    def test_deterministic_replay_identical_outputs(self) -> None:
        p1 = generate_rebalance_proposal(
            self.portfolio, self.market, self.policy, correlation_id="replay-1"
        )
        p2 = generate_rebalance_proposal(
            self.portfolio, self.market, self.policy, correlation_id="replay-2"
        )
        self.assertEqual(p1.proposal_id, p2.proposal_id)
        self.assertEqual(p1.input_digest_sha256, p2.input_digest_sha256)
        self.assertEqual(p1.optimization.target_weights, p2.optimization.target_weights)
        self.assertEqual(p1.optimization.trades, p2.optimization.trades)
        self.assertEqual(p1.optimization.estimated_total_cost_gbp, p2.optimization.estimated_total_cost_gbp)

    def test_scenario_suite_compares_baselines_and_shows_concentration_protection(self) -> None:
        prop = generate_rebalance_proposal(self.portfolio, self.market, self.policy)
        suite = run_scenario_suite(prop, self.market, self.policy, self.scenarios)

        strategy_names = {s.strategy_name for s in suite.strategies}
        self.assertEqual(
            strategy_names,
            {
                "Constrained Rebalance",
                "Buy-and-Hold (Current)",
                "Equal-Weight (1/N)",
                "Benchmark Target",
            },
        )

        # In single-name healthcare shock (-30% AZN_SYN), Constrained Rebalance must outperform Buy-and-Hold
        hc_rows = {
            r.strategy_name: r
            for r in suite.scenario_results
            if r.scenario_id == "single_name_healthcare_shock"
        }
        self.assertGreater(
            hc_rows["Constrained Rebalance"].pnl_gbp,
            hc_rows["Buy-and-Hold (Current)"].pnl_gbp,
        )

    def test_scenario_suite_refuses_blocked_valuation(self) -> None:
        mkt_missing = load_market_data_file(PROJECT_ROOT / "fixtures" / "market_data_missing_fx.json")
        blocked = generate_rebalance_proposal(self.portfolio, mkt_missing, self.policy)
        with self.assertRaises(ValueError):
            run_scenario_suite(blocked, mkt_missing, self.policy, self.scenarios)

    def test_transport_agnostic_api_handlers(self) -> None:
        health = handle_health()
        self.assertEqual(health["status"], "ok")
        self.assertFalse(health["allow_model_approval"])

        payload = {
            "portfolio": load_json(PROJECT_ROOT / "fixtures" / "portfolio_base.json"),
            "market_data": load_json(PROJECT_ROOT / "fixtures" / "market_data_base.json"),
            "policy": load_json(PROJECT_ROOT / "configs" / "default_policy.json"),
            "scenarios": load_json(PROJECT_ROOT / "fixtures" / "scenarios.json"),
            "include_paper_intent": True,
        }

        code_a, body_a = handle_analyze(payload)
        self.assertEqual(code_a, 200)
        self.assertTrue(body_a["valuation"]["is_valid_for_nav"])

        code_p, body_p = handle_propose(payload)
        self.assertEqual(code_p, 200)
        self.assertEqual(body_p["status"], "PROPOSED")
        self.assertEqual(body_p["paper_order_intent"]["execution_intent"], "PAPER_DEMO_ONLY")

        code_s, body_s = handle_scenarios(payload)
        self.assertEqual(code_s, 200)
        self.assertEqual(len(body_s["scenario_suite"]["strategies"]), 4)

        # Failure case: missing FX returns 422 on scenarios
        bad_payload = dict(payload)
        bad_payload["market_data"] = load_json(PROJECT_ROOT / "fixtures" / "market_data_missing_fx.json")
        code_bad, body_bad = handle_scenarios(bad_payload)
        self.assertEqual(code_bad, 422)
        self.assertEqual(body_bad["proposal"]["status"], "BLOCKED")

        # Malformed payload returns 400
        code_err, _ = handle_analyze({"portfolio": {}})
        self.assertEqual(code_err, 400)

    def test_html_dashboard_and_cli_demo_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "demo_out"
            rc = cli_main(["demo", "--output-dir", str(out_dir)])
            self.assertEqual(rc, 0)

            json_file = out_dir / "proposal_base.json"
            html_file = out_dir / "scenario_dashboard.html"
            audit_file = out_dir / "audit_log.jsonl"

            self.assertTrue(json_file.exists())
            self.assertTrue(html_file.exists())
            self.assertTrue(audit_file.exists())

            html_text = html_file.read_text(encoding="utf-8")
            self.assertIn("uk-core-gbp-demo-001", html_text)
            self.assertIn("<svg", html_text)
            self.assertIn("Constrained Rebalance", html_text)

            audit_lines = audit_file.read_text(encoding="utf-8").strip().splitlines()
            # Demo logs 5 runs: base, missing FX, stale price, no-trade, hallucinating LLM
            self.assertEqual(len(audit_lines), 5)
            statuses = [json.loads(line)["status"] for line in audit_lines]
            self.assertEqual(statuses, ["PROPOSED", "BLOCKED", "BLOCKED", "NO_TRADE", "PROPOSED"])

            # Direct write_html_dashboard check on blocked proposal
            mkt_missing = load_market_data_file(PROJECT_ROOT / "fixtures" / "market_data_missing_fx.json")
            blocked = generate_rebalance_proposal(self.portfolio, mkt_missing, self.policy)
            blocked_html = write_html_dashboard(blocked, Path(tmp) / "blocked.html")
            self.assertIn("BLOCKED", blocked_html.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
