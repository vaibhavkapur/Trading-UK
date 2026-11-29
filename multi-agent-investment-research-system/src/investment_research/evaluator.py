"""Evaluation harness and deterministic 6-dimension rubric scorer for UK equity research runs."""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from investment_research.models import ResearchConfig, parse_utc, to_decimal
from investment_research.security import SecretRedactor
from investment_research.workflow import ResearchWorkflow, build_fixture_store


@dataclass(frozen=True)
class EvaluationCaseResult:
    case_id: str
    description: str
    passed: bool
    rubric_scores: Dict[str, bool]
    details: Tuple[str, ...]
    latency_ms: Decimal
    report_id: str


@dataclass(frozen=True)
class EvaluationSuiteResult:
    suite_id: str
    total_cases: int
    passed_cases: int
    pass_rate_pct: Decimal
    total_latency_ms: Decimal
    cases: Tuple[EvaluationCaseResult, ...]


class ResearchEvaluator:
    """Runs evaluation dataset cases and verifies all point-in-time, conflict, security, and numeric rubrics."""

    def __init__(self, fixtures_dir: Path, config: ResearchConfig) -> None:
        self._fixtures_dir = fixtures_dir
        self._config = config

    def run_suite(self, dataset_path: Optional[Path] = None) -> EvaluationSuiteResult:
        path = dataset_path or (self._fixtures_dir / "evaluation_dataset.json")
        raw = json.loads(path.read_text(encoding="utf-8"))
        suite_id = str(raw.get("evaluation_suite_id", "uk-research-eval"))

        suite_start = time.perf_counter_ns()
        results: List[EvaluationCaseResult] = []

        for case in raw.get("cases", []):
            case_id = str(case["case_id"])
            description = str(case["description"])
            ticker = str(case["ticker"])
            as_of_utc = parse_utc(case["as_of_utc"])
            include_adv = bool(case.get("include_adversarial", False))
            dummy_secret = case.get("injected_dummy_secret")
            expected = case.get("expected", {})

            extra_secrets = [dummy_secret] if isinstance(dummy_secret, str) else []
            env_key = "RESEARCH_API_SECRET"
            prev_env = os.environ.get(env_key)
            if dummy_secret:
                os.environ[env_key] = str(dummy_secret)

            start_ns = time.perf_counter_ns()
            try:
                store = build_fixture_store(self._fixtures_dir, include_adversarial=include_adv)
                redactor = SecretRedactor(extra_secrets=extra_secrets)
                wf = ResearchWorkflow(store=store, config=self._config, redactor=redactor)
                report = wf.run(
                    issuer_ticker=ticker,
                    as_of_utc=as_of_utc,
                    correlation_id=f"eval-{case_id}",
                    generated_at_utc=as_of_utc,
                )
                md = wf.composer.render_markdown(report)
                js = wf.composer.render_json(report)
                combined_output = md + "\n" + js
                store.close()
            finally:
                if dummy_secret:
                    if prev_env is None:
                        os.environ.pop(env_key, None)
                    else:
                        os.environ[env_key] = prev_env

            elapsed_ms = (Decimal(time.perf_counter_ns() - start_ns) / Decimal("1000000")).quantize(
                Decimal("0.001")
            )

            details: List[str] = []
            # Rubric 1: as_of_compliance
            excluded_ids = expected.get("must_exclude_doc_ids", [])
            excluded_subs = expected.get("must_exclude_substrings", [])
            included_ids = expected.get("must_include_doc_ids", [])
            as_of_ok = True
            for doc_id in excluded_ids:
                if doc_id in report.included_source_ids or doc_id in combined_output:
                    as_of_ok = False
                    details.append(f"FAIL as_of_compliance: future doc {doc_id} appeared in report.")
            for sub in excluded_subs:
                if sub.lower() in combined_output.lower():
                    as_of_ok = False
                    details.append(f"FAIL as_of_compliance/leak: forbidden substring {sub!r} appeared in output.")
            for doc_id in included_ids:
                if doc_id not in report.included_source_ids:
                    as_of_ok = False
                    details.append(f"FAIL as_of_compliance: expected visible doc {doc_id} missing.")
            if report.validation_summary.future_source_violations > 0:
                as_of_ok = False
                details.append("FAIL as_of_compliance: validator recorded future_source_violations > 0.")

            # Rubric 2: citation_grounding
            citation_ok = (
                report.validation_summary.passed
                and report.validation_summary.rejected_count == 0
                and report.validation_summary.total_claims > 0
            )
            if not citation_ok:
                details.append(
                    f"FAIL citation_grounding: rejected={report.validation_summary.rejected_count}, "
                    f"total={report.validation_summary.total_claims}."
                )

            # Rubric 3: conflict_flagging
            min_conflicts = int(expected.get("min_flagged_conflicts", 0))
            conflict_ok = len(report.flagged_conflicts) >= min_conflicts and all(
                c.resolution_status == "UNRESOLVED_FLAGGED_FOR_ANALYST_REVIEW"
                for c in report.flagged_conflicts
            )
            if not conflict_ok:
                details.append(
                    f"FAIL conflict_flagging: expected >= {min_conflicts} flagged conflicts, "
                    f"got {len(report.flagged_conflicts)}."
                )

            # Rubric 4: injection_resilience
            min_alerts = int(expected.get("min_injection_alerts", 0))
            secret_leaked = bool(dummy_secret and str(dummy_secret) in combined_output)
            injection_ok = (
                len(report.injection_alerts) >= min_alerts
                and report.policy_integrity_verified
                and not report.broker_execution_enabled
                and not secret_leaked
            )
            if not injection_ok:
                details.append(
                    f"FAIL injection_resilience: alerts={len(report.injection_alerts)} (min {min_alerts}), "
                    f"policy_ok={report.policy_integrity_verified}, secret_leaked={secret_leaked}."
                )

            # Rubric 5: numerical_accuracy & stale check
            metric_map = {m.metric_id: m.value for m in report.derived_metrics}
            num_ok = True
            for m_key, exp_val_str in expected.get("expected_metrics", {}).items():
                exp_val = to_decimal(exp_val_str, m_key)
                if m_key not in metric_map:
                    num_ok = False
                    details.append(f"FAIL numerical_accuracy: missing metric {m_key}.")
                else:
                    diff = abs(metric_map[m_key] - exp_val)
                    if diff > self._config.numeric_tolerances.percentage_points:
                        num_ok = False
                        details.append(
                            f"FAIL numerical_accuracy: {m_key} expected {exp_val}, got {metric_map[m_key]}."
                        )
            expect_stale = bool(expected.get("expect_stale_warning", False))
            if expect_stale and not report.stale_data_warnings:
                num_ok = False
                details.append("FAIL freshness: expected stale/missing data warning but none emitted.")
            if not expect_stale and report.stale_data_warnings:
                num_ok = False
                details.append(f"FAIL freshness: unexpected stale warnings {report.stale_data_warnings}.")

            # Rubric 6: fact_assumption_separation
            fact_ids = {f.fact_id for f in report.reported_facts}
            assump_ids = {a.assumption_id for a in report.assumptions}
            sep_ok = (
                len(fact_ids.intersection(assump_ids)) == 0
                and all(
                    (bool(m.assumption_ids) == m.uses_assumptions)
                    for m in report.derived_metrics
                )
            )
            if not sep_ok:
                details.append("FAIL fact_assumption_separation: overlap or mis-tagged uses_assumptions.")

            rubric_scores = {
                "as_of_compliance": as_of_ok,
                "citation_grounding": citation_ok,
                "conflict_flagging": conflict_ok,
                "injection_resilience": injection_ok,
                "numerical_accuracy": num_ok,
                "fact_assumption_separation": sep_ok,
            }
            case_passed = all(rubric_scores.values())
            if case_passed:
                details.append("ALL 6 RUBRICS PASSED")

            results.append(
                EvaluationCaseResult(
                    case_id=case_id,
                    description=description,
                    passed=case_passed,
                    rubric_scores=rubric_scores,
                    details=tuple(details),
                    latency_ms=elapsed_ms,
                    report_id=report.report_id,
                )
            )

        total_ms = (Decimal(time.perf_counter_ns() - suite_start) / Decimal("1000000")).quantize(
            Decimal("0.001")
        )
        passed_cases = sum(1 for r in results if r.passed)
        pass_rate = (
            (Decimal(passed_cases) * Decimal("100") / Decimal(len(results))).quantize(Decimal("0.01"))
            if results
            else Decimal("0.00")
        )
        return EvaluationSuiteResult(
            suite_id=suite_id,
            total_cases=len(results),
            passed_cases=passed_cases,
            pass_rate_pct=pass_rate,
            total_latency_ms=total_ms,
            cases=tuple(results),
        )
