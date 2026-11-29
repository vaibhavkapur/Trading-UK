"""Command-line interface for the Institutional Market Surveillance Engine."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import platform
import sys
import time
from typing import Any, Dict, List, Optional

from surveillance_engine.adapters.fixtures_loader import (
    load_json_file,
    load_jsonl_events,
    load_market_snapshots,
)
from surveillance_engine.adapters.sqlite_store import JsonlAuditSink, SqliteCaseRepository
from surveillance_engine.application.engine import SurveillanceEngine
from surveillance_engine.domain.models import (
    INDICATOR_DISCLAIMER,
    ReviewDisposition,
)
from surveillance_engine.fixtures_generator import generate_all_fixtures


def _default_root() -> Path:
    return Path(__file__).resolve().parents[2]


def run_demo(project_root: Path, output_dir: Path) -> Dict[str, Any]:
    t0 = time.perf_counter()
    output_dir.mkdir(parents=True, exist_ok=True)

    config_path = project_root / "configs" / "surveillance_config_v1.json"
    fixtures_dir = project_root / "fixtures"

    config = load_json_file(config_path)
    snapshots = load_market_snapshots(fixtures_dir / "market_context.json")
    training_events = load_jsonl_events(fixtures_dir / "training_events.jsonl")
    heldout_events = load_jsonl_events(fixtures_dir / "heldout_events.jsonl")
    failure_events = load_jsonl_events(fixtures_dir / "failure_recovery_events.jsonl")
    ground_truth = load_json_file(fixtures_dir / "ground_truth.json")

    db_path = output_dir / "surveillance_store.sqlite3"
    if db_path.exists():
        db_path.unlink()
    audit_path = output_dir / "audit_trail.jsonl"
    if audit_path.exists():
        audit_path.unlink()

    repo = SqliteCaseRepository(db_path)
    audit = JsonlAuditSink(audit_path)
    engine = SurveillanceEngine(config=config, repository=repo, audit_sink=audit)

    # 1. Replay training/demo synthetic order stream
    demo_replay = engine.replay(
        raw_events=training_events,
        market_snapshots=snapshots,
        dataset_name="training_demo_stream",
        correlation_id="CORR-DEMO-REPLAY-001",
    )

    # 2. Record human reviewer dispositions on generated cases with supporting evidence timelines
    recorded_actions: List[Dict[str, Any]] = []
    if demo_replay.cases:
        first_case = demo_replay.cases[0]
        act1 = engine.record_disposition(
            case=first_case,
            reviewer_id="REV-LDN-COMPLIANCE-01",
            disposition=ReviewDisposition.ESCALATED_FOR_COMPLIANCE_REVIEW,
            rationale=(
                f"Reviewed {len(first_case.evidence_timeline)} normalized timeline events and "
                f"contemporaneous market context for {first_case.alert.indicator_type.value} on "
                f"{first_case.alert.instrument}. Escalating indicator for senior compliance review "
                f"(not a determination of confirmed misconduct)."
            ),
            recorded_ts_utc=datetime(2026, 3, 10, 9, 45, 0, tzinfo=timezone.utc),
            correlation_id="CORR-DEMO-REVIEW-001",
        )
        recorded_actions.append(act1.to_dict())

    if len(demo_replay.cases) > 1:
        second_case = demo_replay.cases[1]
        act2 = engine.record_disposition(
            case=second_case,
            reviewer_id="REV-LDN-COMPLIANCE-02",
            disposition=ReviewDisposition.NEEDS_ADDITIONAL_CONTEXT,
            rationale=(
                f"Indicator {second_case.alert.indicator_type.value} flagged on {second_case.alert.instrument}; "
                "requesting desk trading-mandate confirmation and venue L3 book depth before closing."
            ),
            recorded_ts_utc=datetime(2026, 3, 10, 9, 50, 0, tzinfo=timezone.utc),
            correlation_id="CORR-DEMO-REVIEW-002",
        )
        recorded_actions.append(act2.to_dict())

    # 3. Held-out precision / recall / benign high-cancel evaluation (separate in-memory engine so demo queue stays clean)
    eval_engine = SurveillanceEngine(config=config, repository=None, audit_sink=audit)
    heldout_replay, heldout_report = eval_engine.evaluate(
        raw_events=heldout_events,
        market_snapshots=snapshots,
        ground_truth_scenarios=ground_truth["heldout"],
        dataset_name="heldout_evaluation",
        correlation_id="CORR-DEMO-EVAL-001",
    )

    # 4. Failure & recovery drill (malformed/PII/GBX/naive-TS/duplicate/out-of-order resilience)
    fail_replay = eval_engine.replay(
        raw_events=failure_events,
        market_snapshots=snapshots,
        dataset_name="failure_recovery_drill",
        correlation_id="CORR-DEMO-FAILREC-001",
    )

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    persisted_queue = engine.get_reviewer_queue()
    cases_export = [c.to_dict() for c in repo.list_cases()]

    demo_summary: Dict[str, Any] = {
        "disclaimer": INDICATOR_DISCLAIMER,
        "config_version": engine.config_version,
        "runtime_environment": {
            "python_version": platform.python_version(),
            "platform": platform.platform(),
            "elapsed_ms": elapsed_ms,
        },
        "demo_replay": demo_replay.summary_dict(),
        "reviewer_queue": persisted_queue,
        "recorded_dispositions": recorded_actions,
        "heldout_evaluation": heldout_report.to_dict(),
        "failure_recovery_drill": fail_replay.summary_dict(),
    }

    (output_dir / "demo_summary.json").write_text(
        json.dumps(demo_summary, indent=2) + "\n", encoding="utf-8"
    )
    (output_dir / "cases_export.json").write_text(
        json.dumps(cases_export, indent=2) + "\n", encoding="utf-8"
    )
    (output_dir / "heldout_evaluation.json").write_text(
        json.dumps(heldout_report.to_dict(), indent=2) + "\n", encoding="utf-8"
    )
    (output_dir / "failure_recovery_report.json").write_text(
        json.dumps(fail_replay.summary_dict(), indent=2) + "\n", encoding="utf-8"
    )

    return demo_summary


def run_evaluation(project_root: Path, output_dir: Path) -> Dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    config = load_json_file(project_root / "configs" / "surveillance_config_v1.json")
    fixtures_dir = project_root / "fixtures"
    snapshots = load_market_snapshots(fixtures_dir / "market_context.json")
    heldout_events = load_jsonl_events(fixtures_dir / "heldout_events.jsonl")
    ground_truth = load_json_file(fixtures_dir / "ground_truth.json")

    engine = SurveillanceEngine(config=config)
    _, report = engine.evaluate(
        raw_events=heldout_events,
        market_snapshots=snapshots,
        ground_truth_scenarios=ground_truth["heldout"],
        dataset_name="heldout_evaluation",
        correlation_id="CORR-CLI-EVAL-001",
    )
    out_path = output_dir / "heldout_evaluation.json"
    out_path.write_text(json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8")
    return report.to_dict()


def _print_demo_summary(summary: Dict[str, Any], output_dir: Path) -> None:
    replay = summary["demo_replay"]
    ing = replay["ingestion_stats"]
    ev = summary["heldout_evaluation"]
    ev_m = ev["metrics"]
    fr = summary["failure_recovery_drill"]
    fr_ing = fr["ingestion_stats"]

    print("=" * 78)
    print("INSTITUTIONAL MARKET SURVEILLANCE ENGINE — OFFLINE PORTFOLIO DEMO")
    print("=" * 78)
    print(f"Notice: {summary['disclaimer']}")
    print(f"Config Version : {summary['config_version']}")
    print(
        f"Environment    : Python {summary['runtime_environment']['python_version']} | "
        f"Elapsed: {summary['runtime_environment']['elapsed_ms']} ms"
    )
    print("-" * 78)
    print("[1] Demo Stream Replay & Deduplication")
    print(
        f"    Raw events: {ing['raw_events_received']} | Accepted: {ing['canonical_events_accepted']} | "
        f"Duplicates dropped: {ing['duplicates_dropped']} | Reordered: {ing['out_of_order_reordered']}"
    )
    print(
        f"    Alerts generated: {replay['alerts_generated']} | "
        f"Suppressed duplicate findings: {replay['suppressed_duplicate_alerts']} | "
        f"Benign high-cancel suppressions: {replay['benign_suppressions_count']}"
    )
    print(f"    Alerts by indicator: {replay['alerts_by_indicator']}")
    print("-" * 78)
    print("[2] Reviewer Queue & Recorded Dispositions")
    for item in summary["reviewer_queue"]:
        print(
            f"    {item['case_id']} | {item['indicator_type']} | {item['severity']:6s} | "
            f"score={item['score']} | {item['instrument']:6s} | status={item['status']:9s} | "
            f"disp={item['disposition']} | evidence_events={item['evidence_event_count']}"
        )
    print("-" * 78)
    print("[3] Held-Out Evaluation (Unseen Fixtures)")
    print(
        f"    Scenarios: {ev['total_scenarios']} (anomalous={ev['anomalous_scenarios']}, "
        f"benign={ev['benign_scenarios']}, benign_high_cancel={ev['benign_high_cancel_scenarios']})"
    )
    print(
        f"    Precision: {ev_m['precision']:.4f} | Recall: {ev_m['recall']:.4f} | "
        f"F1: {ev_m['f1_score']:.4f} | FPR: {ev_m['false_positive_rate']:.4f} | "
        f"Benign High-Cancel FPR: {ev_m['benign_high_cancel_fpr']:.4f}"
    )
    print("-" * 78)
    print("[4] Failure & Recovery Drill (Malformed, PII, GBX, Naive-TS, Duplicates, Out-of-Order)")
    print(
        f"    Raw: {fr_ing['raw_events_received']} | Accepted: {fr_ing['canonical_events_accepted']} | "
        f"Rejected malformed: {fr_ing['malformed_events_rejected']} (PII={fr_ing['pii_violations_rejected']}) | "
        f"Duplicates dropped: {fr_ing['duplicates_dropped']} | Alerts recovered: {fr['alerts_generated']}"
    )
    print("-" * 78)
    print(f"Artifacts written to: {output_dir}")
    print("=" * 78)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="surveillance-engine",
        description="Institutional Market Surveillance Engine (Offline Research Prototype)",
    )
    parser.add_argument("--root", type=Path, default=_default_root(), help="Project root directory")
    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="Run offline portfolio demonstration")
    p_demo.add_argument("--output-dir", type=Path, default=None, help="Output artifact directory")

    p_eval = sub.add_parser("evaluate", help="Run held-out precision/recall evaluation")
    p_eval.add_argument("--output-dir", type=Path, default=None, help="Output directory")

    p_gen = sub.add_parser("generate-fixtures", help="Regenerate deterministic synthetic fixtures")
    p_gen.add_argument("--fixtures-dir", type=Path, default=None, help="Target fixtures directory")

    p_replay = sub.add_parser("replay", help="Replay a JSONL event stream")
    p_replay.add_argument("--events", type=Path, required=True, help="Path to events JSONL/JSON")
    p_replay.add_argument("--market-context", type=Path, required=True, help="Path to market context JSON")
    p_replay.add_argument("--config", type=Path, default=None, help="Path to config JSON")

    args = parser.parse_args(argv)
    root = args.root.resolve()

    if args.command == "demo":
        out_dir = args.output_dir.resolve() if args.output_dir else (root / "artifacts" / "demo")
        summary = run_demo(root, out_dir)
        _print_demo_summary(summary, out_dir)
        return 0

    if args.command == "evaluate":
        out_dir = args.output_dir.resolve() if args.output_dir else (root / "artifacts" / "evaluation")
        report = run_evaluation(root, out_dir)
        print(json.dumps(report, indent=2))
        return 0

    if args.command == "generate-fixtures":
        fdir = args.fixtures_dir.resolve() if args.fixtures_dir else (root / "fixtures")
        counts = generate_all_fixtures(fdir)
        print(json.dumps(counts, indent=2))
        return 0

    if args.command == "replay":
        cfg_path = args.config or (root / "configs" / "surveillance_config_v1.json")
        config = load_json_file(cfg_path)
        snapshots = load_market_snapshots(args.market_context)
        events = load_jsonl_events(args.events)
        engine = SurveillanceEngine(config=config)
        res = engine.replay(events, snapshots, dataset_name=args.events.stem)
        print(json.dumps(res.summary_dict(), indent=2))
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
