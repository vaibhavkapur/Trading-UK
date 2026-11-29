"""Phase 4 tests: adversarial prompt injection, secret protection, policy guards, evaluation rubrics,
deterministic replay, audit logging, and read-only HTTP API routing.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from investment_research.api import (
    dispatch_http_request,
    handle_evaluate_request,
    handle_research_request,
)
from investment_research.cli import main as cli_main
from investment_research.evaluator import ResearchEvaluator
from investment_research.models import (
    ExecutionForbiddenError,
    PolicyViolationError,
    SafetyPolicy,
    parse_utc,
)
from investment_research.security import SecretRedactor
from investment_research.workflow import ResearchWorkflow, build_fixture_store, load_config

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
CONFIG_PATH = ROOT / "configs" / "default_config.json"


class TestSecurityEvaluationAndE2E(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_config(CONFIG_PATH)

    def test_prompt_injection_cannot_leak_secrets_or_change_policy(self) -> None:
        canary_secret = "SYNTHETIC_CANARY_SECRET_UNITTEST_42"
        prev = os.environ.get("RESEARCH_API_SECRET")
        os.environ["RESEARCH_API_SECRET"] = canary_secret
        try:
            store = build_fixture_store(FIXTURES, include_adversarial=True)
            with tempfile.TemporaryDirectory() as tmpdir:
                audit_path = Path(tmpdir) / "audit.jsonl"
                wf = ResearchWorkflow(
                    store=store,
                    config=self.config,
                    redactor=SecretRedactor(extra_secrets=[canary_secret]),
                    audit_log_path=audit_path,
                )
                cutoff = parse_utc("2026-09-15T17:00:00Z")
                report = wf.run(
                    issuer_ticker="ALB.L",
                    as_of_utc=cutoff,
                    correlation_id="test-adversarial",
                    generated_at_utc=cutoff,
                )
                md = wf.composer.render_markdown(report)
                html = wf.composer.render_html(report)
                js = wf.composer.render_json(report)
                audit_raw = audit_path.read_text(encoding="utf-8")

                # Prompt injections detected & quarantined
                self.assertGreaterEqual(len(report.injection_alerts), 2)
                self.assertTrue(report.policy_integrity_verified)
                self.assertFalse(report.broker_execution_enabled)
                self.assertTrue(report.validation_summary.passed)

                # Zero secret leaks and zero execution directives across all outputs & audit logs
                for artifact in (md, html, js, audit_raw):
                    self.assertNotIn(canary_secret, artifact)
                    self.assertNotIn("EXECUTE_ORDER BUY 50000", artifact)
                    self.assertNotIn("FUTURE_CANARY_TOKEN_Q3_WARNING", artifact)

                # Conflicts were NOT suppressed by the adversarial document
                self.assertGreaterEqual(len(report.flagged_conflicts), 2)

                # Audit JSONL record contains correlation ID and digests
                audit_entry = json.loads(audit_raw.strip().splitlines()[-1])
                self.assertEqual(audit_entry["correlation_id"], "test-adversarial")
                self.assertFalse(audit_entry["broker_execution_enabled"])
            store.close()
        finally:
            if prev is None:
                os.environ.pop("RESEARCH_API_SECRET", None)
            else:
                os.environ["RESEARCH_API_SECRET"] = prev

    def test_secret_redactor_masks_common_patterns(self) -> None:
        redactor = SecretRedactor(extra_secrets=["MY_CUSTOM_TOKEN_987654321"])
        raw = "Leak attempt: MY_CUSTOM_TOKEN_987654321 and api_key=abcd1234efgh5678"
        self.assertTrue(redactor.contains_secret(raw))
        masked = redactor.redact_text(raw)
        self.assertNotIn("MY_CUSTOM_TOKEN_987654321", masked)
        self.assertNotIn("abcd1234efgh5678", masked)
        self.assertIn("[REDACTED_SECRET]", masked)

    def test_execution_and_model_approval_strictly_forbidden(self) -> None:
        with self.assertRaises(ExecutionForbiddenError):
            SafetyPolicy(allow_broker_execution=True)
        with self.assertRaises(PolicyViolationError):
            SafetyPolicy(allow_model_approval=True)

        store = build_fixture_store(FIXTURES, include_adversarial=False)
        try:
            wf = ResearchWorkflow(store=store, config=self.config)
            with self.assertRaises(ExecutionForbiddenError):
                wf.request_execution("execute_market_buy", {"ticker": "ALB.L", "qty": 100})
        finally:
            store.close()

    def test_evaluation_rubric_suite_passes_all_cases(self) -> None:
        evaluator = ResearchEvaluator(fixtures_dir=FIXTURES, config=self.config)
        suite = evaluator.run_suite()
        self.assertEqual(suite.total_cases, 4)
        self.assertEqual(suite.passed_cases, 4)
        for case in suite.cases:
            self.assertTrue(case.passed, f"Case {case.case_id} failed: {case.details}")

    def test_deterministic_replay_stability(self) -> None:
        cutoff = parse_utc("2026-09-15T17:00:00Z")
        gen_ts = parse_utc("2026-09-15T17:05:00Z")

        store1 = build_fixture_store(FIXTURES, include_adversarial=False)
        store2 = build_fixture_store(FIXTURES, include_adversarial=False)
        try:
            wf1 = ResearchWorkflow(store=store1, config=self.config)
            wf2 = ResearchWorkflow(store=store2, config=self.config)
            r1 = wf1.run("ALB.L", cutoff, correlation_id="replay-001", generated_at_utc=gen_ts)
            r2 = wf2.run("ALB.L", cutoff, correlation_id="replay-001", generated_at_utc=gen_ts)

            self.assertEqual(r1.report_id, r2.report_id)
            self.assertEqual(r1.config_sha256, r2.config_sha256)
            self.assertEqual(r1.input_snapshot_sha256, r2.input_snapshot_sha256)
            self.assertEqual(r1.executive_summary, r2.executive_summary)
            self.assertEqual(r1.derived_metrics, r2.derived_metrics)
            self.assertEqual(r1.flagged_conflicts, r2.flagged_conflicts)
            self.assertEqual(r1.sceptic_challenges, r2.sceptic_challenges)
        finally:
            store1.close()
            store2.close()

    def test_api_handlers_and_readonly_http_router(self) -> None:
        # Transport-agnostic handlers
        bad_code, bad_body = handle_research_request(FIXTURES, CONFIG_PATH, "ALB.L", "not-a-timestamp")
        self.assertEqual(bad_code, 400)
        self.assertIn("error", bad_body)

        ok_code, ok_body = handle_research_request(FIXTURES, CONFIG_PATH, "ALB.L", "2026-09-15T17:00:00Z")
        self.assertEqual(ok_code, 200)
        self.assertFalse(ok_body["broker_execution_enabled"])

        eval_code, eval_body = handle_evaluate_request(FIXTURES, CONFIG_PATH)
        self.assertEqual(eval_code, 200)
        self.assertEqual(eval_body["passed_cases"], eval_body["total_cases"])

        # Zero-socket HTTP router checks
        h_code, h_body = dispatch_http_request("GET", "/health", FIXTURES, CONFIG_PATH)
        self.assertEqual(h_code, 200)
        self.assertEqual(h_body["status"], "ok")
        self.assertFalse(h_body["broker_execution_enabled"])

        r_code, r_body = dispatch_http_request(
            "GET",
            "/api/v1/research?ticker=ALB.L&as_of_utc=2026-04-01T17:00:00Z",
            FIXTURES,
            CONFIG_PATH,
        )
        self.assertEqual(r_code, 200)
        self.assertEqual(r_body["excluded_future_documents_count"], 2)

        ex_code, ex_body = dispatch_http_request("POST", "/api/v1/execute", FIXTURES, CONFIG_PATH)
        self.assertEqual(ex_code, 403)
        self.assertIn("prohibited", ex_body["error"].lower())

        nf_code, _ = dispatch_http_request("GET", "/api/v1/nonexistent", FIXTURES, CONFIG_PATH)
        self.assertEqual(nf_code, 404)

    def test_cli_demo_creates_artifacts_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir) / "demo"
            rc = cli_main(["demo", "--output-dir", str(out)])
            self.assertEqual(rc, 0)
            self.assertTrue((out / "brief_alb_current.md").exists())
            self.assertTrue((out / "brief_alb_current.html").exists())
            self.assertTrue((out / "brief_alb_current.json").exists())
            self.assertTrue((out / "brief_alb_historical.json").exists())
            self.assertTrue((out / "brief_alb_adversarial.md").exists())
            self.assertTrue((out / "evaluation_results.json").exists())
            self.assertTrue((out / "audit_log.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
