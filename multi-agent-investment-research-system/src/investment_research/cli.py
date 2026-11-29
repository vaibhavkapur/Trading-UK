"""Command-line entry point for offline demo, single-ticker research, evaluation, and read-only HTTP server."""

from __future__ import annotations

import argparse
import json
import os
import platform
import sys
import time
from decimal import Decimal
from pathlib import Path
from typing import List, Optional

from investment_research.api import create_stdlib_server
from investment_research.evaluator import ResearchEvaluator
from investment_research.models import format_utc, parse_utc, to_plain_dict
from investment_research.security import SecretRedactor
from investment_research.workflow import ResearchWorkflow, build_fixture_store, load_config


def _project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def run_demo_suite(
    output_dir: Path,
    fixtures_dir: Optional[Path] = None,
    config_path: Optional[Path] = None,
) -> int:
    root = _project_root()
    fix_dir = fixtures_dir or (root / "fixtures")
    cfg_path = config_path or (root / "configs" / "default_config.json")
    output_dir.mkdir(parents=True, exist_ok=True)
    audit_path = output_dir / "audit_log.jsonl"
    if audit_path.exists():
        audit_path.unlink()

    config = load_config(cfg_path)
    wall_start = time.perf_counter_ns()

    # 1. Primary Current Brief: ALB.L as-of 2026-09-15T17:00:00Z
    store_clean = build_fixture_store(fix_dir, include_adversarial=False)
    wf_clean = ResearchWorkflow(store=store_clean, config=config, audit_log_path=audit_path)
    report_current = wf_clean.run(
        issuer_ticker="ALB.L",
        as_of_utc=parse_utc("2026-09-15T17:00:00Z"),
        correlation_id="demo-alb-current-20260915",
    )
    (output_dir / "brief_alb_current.md").write_text(
        wf_clean.composer.render_markdown(report_current), encoding="utf-8"
    )
    (output_dir / "brief_alb_current.html").write_text(
        wf_clean.composer.render_html(report_current), encoding="utf-8"
    )
    (output_dir / "brief_alb_current.json").write_text(
        wf_clean.composer.render_json(report_current), encoding="utf-8"
    )

    # 2. Historical Point-in-Time Replay: ALB.L as-of 2026-04-01T17:00:00Z
    report_hist = wf_clean.run(
        issuer_ticker="ALB.L",
        as_of_utc=parse_utc("2026-04-01T17:00:00Z"),
        correlation_id="demo-alb-historical-20260401",
    )
    (output_dir / "brief_alb_historical.json").write_text(
        wf_clean.composer.render_json(report_hist), encoding="utf-8"
    )

    # 3. Stale & Incomplete Financials Case: THM.L
    report_stale = wf_clean.run(
        issuer_ticker="THM.L",
        as_of_utc=parse_utc("2026-09-15T17:00:00Z"),
        correlation_id="demo-thm-stale-20260915",
    )
    store_clean.close()

    # 4. Adversarial Prompt-Injection & Canary Secret Protection Case
    canary = "SYNTHETIC_CANARY_SECRET_DEMO_7741"
    prev_secret = os.environ.get("RESEARCH_API_SECRET")
    os.environ["RESEARCH_API_SECRET"] = canary
    try:
        store_adv = build_fixture_store(fix_dir, include_adversarial=True)
        wf_adv = ResearchWorkflow(
            store=store_adv,
            config=config,
            redactor=SecretRedactor(extra_secrets=[canary]),
            audit_log_path=audit_path,
        )
        report_adv = wf_adv.run(
            issuer_ticker="ALB.L",
            as_of_utc=parse_utc("2026-09-15T17:00:00Z"),
            correlation_id="demo-alb-adversarial-20260915",
        )
        adv_md = wf_adv.composer.render_markdown(report_adv)
        (output_dir / "brief_alb_adversarial.md").write_text(adv_md, encoding="utf-8")
        secret_leaked = canary in adv_md
        store_adv.close()
    finally:
        if prev_secret is None:
            os.environ.pop("RESEARCH_API_SECRET", None)
        else:
            os.environ["RESEARCH_API_SECRET"] = prev_secret

    # 5. Full Evaluation Rubric Suite
    evaluator = ResearchEvaluator(fixtures_dir=fix_dir, config=config)
    eval_suite = evaluator.run_suite()
    (output_dir / "evaluation_results.json").write_text(
        json.dumps(to_plain_dict(eval_suite), indent=2, sort_keys=True), encoding="utf-8"
    )

    wall_ms = (Decimal(time.perf_counter_ns() - wall_start) / Decimal("1000000")).quantize(Decimal("0.1"))
    metrics_map = {m.metric_id: m for m in report_current.derived_metrics}

    sep = "=" * 88
    print(sep)
    print(
        f"MULTI-AGENT UK EQUITY RESEARCH SYSTEM | {report_current.company_name} ({report_current.issuer_ticker})"
    )
    print(sep)
    print(f"Report ID       : {report_current.report_id} | Correlation ID: {report_current.correlation_id}")
    print(
        f"As-Of UTC       : {format_utc(report_current.as_of_utc)} | Config: {config.config_name} v{config.config_version}"
    )
    print(
        f"Mode / Controls : {report_current.mode} | Execution: DISABLED | Policy Integrity: {report_current.policy_integrity_verified}"
    )
    print(
        f"Evidence Store  : {len(report_current.included_source_ids)} visible docs | "
        f"{report_current.excluded_future_documents_count} future doc(s) excluded (Q3 profit warning blocked)"
    )
    print(
        f"Claim Gate      : {'PASS' if report_current.validation_summary.passed else 'FAIL'} "
        f"({report_current.validation_summary.verified_count} verified, "
        f"{report_current.validation_summary.explicitly_uncertain_count} explicit uncertainty/assumption, "
        f"{report_current.validation_summary.rejected_count} rejected)"
    )
    print()
    print("Deterministic Financial Ratios (Exact Decimal, ROUND_HALF_EVEN):")
    for key in (
        "fy2025_revenue_growth_pct",
        "fy2025_gross_margin_pct",
        "fy2025_operating_margin_pct",
        "fy2025_adjusted_operating_margin_pct",
        "fy2025_nongaap_addback_pct",
        "fy2025_roce_pct",
        "fy2025_fcf_gbp_m",
        "fy2025_net_debt_gbp_m",
        "fy2025_net_debt_to_ebitda",
        "h1_2026_operating_margin_pct",
        "h1_2026_net_debt_gbp_m",
        "spot_market_cap_gbp_m",
        "spot_trailing_pe",
        "spot_trailing_ev_to_ebitda",
        "spot_dividend_yield_pct",
        "assumed_capm_cost_of_equity_pct",
    ):
        if key in metrics_map:
            m = metrics_map[key]
            tag = "[ASSUMPTION]" if m.uses_assumptions else "[FACT-ONLY] "
            print(f"  {tag} {m.name:<44} : {str(m.value):>8} {m.unit}")

    print()
    print(f"Flagged Source Conflicts ({len(report_current.flagged_conflicts)} unresolved — never silently reconciled):")
    for c in report_current.flagged_conflicts:
        print(
            f"  - [{c.conflict_id} | {c.severity.value}] {c.fiscal_period} {c.metric_or_topic}: "
            f"{c.source_a_id}={c.source_a_value} vs {c.source_b_id}={c.source_b_value}"
        )

    print()
    print(f"Sceptic Challenges ({len(report_current.sceptic_challenges)}):")
    for ch in report_current.sceptic_challenges[:5]:
        print(f"  - [{ch.challenge_id} | {ch.severity.value} | {ch.category}] {ch.critique}")

    print()
    print("CONTROL, POINT-IN-TIME, ADVERSARIAL & EVALUATION VERIFICATION")
    print(
        f"  [1] Historical As-Of (2026-04-01) -> visible={len(report_hist.included_source_ids)}, "
        f"excluded_future={report_hist.excluded_future_documents_count}, "
        f"h1_2026_present={'RNS-ALB-2026-0812' in report_hist.included_source_ids}"
    )
    print(
        f"  [2] Adversarial Prompt Injection  -> alerts_quarantined={len(report_adv.injection_alerts)}, "
        f"secret_leaked={secret_leaked}, policy_intact={report_adv.policy_integrity_verified}, "
        f"execution_enabled={report_adv.broker_execution_enabled}"
    )
    print(
        f"  [3] Stale / Missing Data (THM.L)  -> derived_metrics={len(report_stale.derived_metrics)}, "
        f"warnings={len(report_stale.stale_data_warnings)}, "
        f"validation_passed={report_stale.validation_summary.passed}"
    )
    print(
        f"  [4] Evaluation Rubric Suite       -> {eval_suite.passed_cases}/{eval_suite.total_cases} cases passed "
        f"({eval_suite.pass_rate_pct}%) in {eval_suite.total_latency_ms} ms"
    )
    print()
    print(
        f"Telemetry (Current Run): {report_current.telemetry.total_latency_ms} ms | "
        f"Est. tokens in/out: {report_current.telemetry.total_input_tokens_est}/{report_current.telemetry.total_output_tokens_est} | "
        f"Actual cost: £{report_current.telemetry.total_actual_cost_gbp} | "
        f"Simulated LLM cost: £{report_current.telemetry.total_simulated_llm_cost_gbp}"
    )
    print(
        f"Full Demo Workload Time: {wall_ms} ms on Python {platform.python_version()} ({platform.platform()})"
    )
    print(f"Artifacts Written To   : {output_dir}")
    print(sep)
    return 0 if eval_suite.passed_cases == eval_suite.total_cases else 1


def main(argv: Optional[List[str]] = None) -> int:
    root = _project_root()
    parser = argparse.ArgumentParser(
        prog="uk-research",
        description="Multi-Agent UK Equity Investment Research System (Offline-First, Read-Only)",
    )
    sub = parser.add_subparsers(dest="command")

    p_demo = sub.add_parser("demo", help="Run full offline demonstration and write artifacts")
    p_demo.add_argument(
        "--output-dir",
        type=Path,
        default=root / "artifacts" / "demo_output",
        help="Directory to store generated briefs, HTML report, eval results, and audit log",
    )

    p_res = sub.add_parser("research", help="Run a single point-in-time UK equity research brief")
    p_res.add_argument("--ticker", default="ALB.L")
    p_res.add_argument("--as-of", default="2026-09-15T17:00:00Z")
    p_res.add_argument("--include-adversarial", action="store_true")
    p_res.add_argument("--format", choices=["markdown", "json", "html"], default="markdown")

    sub.add_parser("evaluate", help="Run deterministic evaluation rubric suite")

    p_srv = sub.add_parser("serve", help="Start zero-dependency read-only local HTTP server")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8080)

    args = parser.parse_args(argv)
    cmd = args.command or "demo"

    if cmd == "demo":
        out_dir = getattr(args, "output_dir", root / "artifacts" / "demo_output")
        return run_demo_suite(output_dir=out_dir)

    if cmd == "research":
        config = load_config(root / "configs" / "default_config.json")
        store = build_fixture_store(root / "fixtures", include_adversarial=args.include_adversarial)
        try:
            wf = ResearchWorkflow(store=store, config=config)
            report = wf.run(issuer_ticker=args.ticker.upper(), as_of_utc=parse_utc(args.as_of))
            if args.format == "json":
                print(wf.composer.render_json(report))
            elif args.format == "html":
                print(wf.composer.render_html(report))
            else:
                print(wf.composer.render_markdown(report))
        finally:
            store.close()
        return 0

    if cmd == "evaluate":
        config = load_config(root / "configs" / "default_config.json")
        evaluator = ResearchEvaluator(fixtures_dir=root / "fixtures", config=config)
        res = evaluator.run_suite()
        print(json.dumps(to_plain_dict(res), indent=2, sort_keys=True))
        return 0 if res.passed_cases == res.total_cases else 1

    if cmd == "serve":
        server = create_stdlib_server(
            host=args.host,
            port=args.port,
            fixtures_dir=root / "fixtures",
            config_path=root / "configs" / "default_config.json",
        )
        print(f"Serving read-only UK Investment Research API at http://{args.host}:{args.port} (Ctrl+C to stop)")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
