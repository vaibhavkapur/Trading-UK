"""CLI entry point for offline TCA demo, analysis, golden-case checks, and failure-recovery drills."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import List, Optional

from .adapters.analytics_backends import backend_capabilities
from .adapters.sqlite_store import SQLiteTCAStore
from .application.service import TCAPipelineService
from .domain.config import TCAConfig
from .domain.simulator import generate_portfolio_demo_dataset


def _resolve_root(raw_root: Optional[str]) -> Path:
    if raw_root:
        return Path(raw_root).resolve()
    return Path.cwd().resolve()


def _print_schedule_comparison(report_dict: dict) -> None:
    sc = report_dict.get("schedule_comparison")
    if not sc:
        return
    sa = sc["schedule_a"]
    sb = sc["schedule_b"]
    delta = sc["delta_b_minus_a"]
    print("\n=== Execution Schedule Cost Decomposition (Basis Points) ===")
    print(f"{'Metric':<34} {sa['bucket_value']:>24} {sb['bucket_value']:>24} {'Delta (B-A)':>14}")
    print("-" * 100)
    rows = [
        ("Valid IS Orders", f"{sa['valid_is_count']}/{sa['order_count']}", f"{sb['valid_is_count']}/{sb['order_count']}", "-"),
        ("Avg Fill Rate (%)", sa["avg_fill_rate_pct"] or "N/A", sb["avg_fill_rate_pct"] or "N/A", "-"),
        ("Delay Cost (bps)", sa["weighted_delay_bps"] or "N/A", sb["weighted_delay_bps"] or "N/A", delta["delay_bps"] or "N/A"),
        ("Execution / Impact (bps)", sa["weighted_execution_bps"] or "N/A", sb["weighted_execution_bps"] or "N/A", delta["execution_bps"] or "N/A"),
        ("Explicit Fees & Taxes (bps)", sa["weighted_fees_bps"] or "N/A", sb["weighted_fees_bps"] or "N/A", delta["fees_bps"] or "N/A"),
        ("Opportunity Cost (bps)", sa["weighted_opportunity_bps"] or "N/A", sb["weighted_opportunity_bps"] or "N/A", delta["opportunity_bps"] or "N/A"),
        ("Total IS (bps)", sa["weighted_total_is_bps"] or "N/A", sb["weighted_total_is_bps"] or "N/A", delta["total_is_bps"] or "N/A"),
        ("Interval VWAP Slippage (bps)", sa["weighted_vwap_slippage_bps"] or "N/A", sb["weighted_vwap_slippage_bps"] or "N/A", delta["vwap_slippage_bps"] or "N/A"),
        ("Total IS Cost (GBP)", sa["total_is_cost_reporting"] or "N/A", sb["total_is_cost_reporting"] or "N/A", delta["total_cost_reporting"] or "N/A"),
    ]
    for label, va, vb, vd in rows:
        print(f"{label:<34} {str(va):>24} {str(vb):>24} {str(vd):>14}")
    print("-" * 100)
    print(f"Lower Total IS Schedule: {sc['lower_cost_schedule']}")


def cmd_demo(args: argparse.Namespace, root: Path) -> int:
    config_path = Path(args.config) if args.config else root / "configs" / "default_config.json"
    config = TCAConfig.from_json_file(config_path) if config_path.exists() else TCAConfig()
    output_dir = Path(args.output_dir) if args.output_dir else root / "artifacts" / "demo"
    output_dir.mkdir(parents=True, exist_ok=True)

    store = SQLiteTCAStore(output_dir / "tca_store.sqlite3")
    service = TCAPipelineService(config=config, store=store)

    dataset_path = root / "fixtures" / "schedule_comparison_dataset.json"
    if dataset_path.exists():
        report = service.run_from_json_file(
            dataset_path,
            schedule_a_id="SCHEDULE_A_AGGRESSIVE_IS",
            schedule_b_id="SCHEDULE_B_PASSIVE_VWAP",
        )
    else:
        payload = generate_portfolio_demo_dataset()
        report = service.run_from_payload(
            payload,
            schedule_a_id="SCHEDULE_A_AGGRESSIVE_IS",
            schedule_b_id="SCHEDULE_B_PASSIVE_VWAP",
        )

    exported = service.export_report_bundle(report, output_dir)

    golden_path = root / "fixtures" / "golden_cases.json"
    golden_summary = None
    if golden_path.exists():
        golden_summary = service.verify_golden_cases(golden_path)
        (output_dir / "golden_verification.json").write_text(
            json.dumps(
                {k: v for k, v in golden_summary.items() if k != "report"},
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )

    drill_summary = service.run_failure_and_recovery_drill(output_dir)

    print("Institutional Transaction Cost Analysis Platform — Offline Portfolio Demo")
    print(f"Run ID:           {report.run_id}")
    print(f"Correlation ID:   {report.correlation_id}")
    print(f"Config Version:   {report.config_version} (hash={report.config_fingerprint})")
    print(f"Input Hash:       {report.input_fingerprint}")
    print(f"Reporting CCY:    {report.reporting_currency}")
    print(f"Backends:         {backend_capabilities()}")
    print(f"Order Summary:    {report.summary_counts}")

    _print_schedule_comparison(report.to_dict())

    if golden_summary is not None:
        status_str = "PASS" if golden_summary["passed"] else "FAIL"
        print(f"\nGolden-Case Verification: {status_str} ({golden_summary['checked_orders']} hand-calculated cases)")
        if not golden_summary["passed"]:
            for chk in golden_summary["checks"]:
                if not chk["passed"]:
                    print(f"  FAILED {chk['order_id']}: {chk['mismatches']}")
            return 2

    print(
        "\nFailure & Recovery Drill:"
        f"\n  Phase 1 (Degraded):   {drill_summary['phase1_degraded']['summary_counts']}"
        f"\n  Phase 2 (Remediated): {drill_summary['phase2_remediated']['summary_counts']}"
    )

    print("\nGenerated Artifacts:")
    for key, path in sorted(exported.items()):
        print(f"  - {key}: {path}")
    print(f"  - sqlite_store: {store.db_path}")
    print(f"  - failure_recovery_drill: {drill_summary['artifact_path']}")
    return 0


def cmd_analyze(args: argparse.Namespace, root: Path) -> int:
    config_path = Path(args.config) if args.config else root / "configs" / "default_config.json"
    config = TCAConfig.from_json_file(config_path) if config_path.exists() else TCAConfig()
    output_dir = Path(args.output_dir)
    store = SQLiteTCAStore(output_dir / "tca_store.sqlite3")
    service = TCAPipelineService(config=config, store=store)
    report = service.run_from_json_file(Path(args.input))
    exported = service.export_report_bundle(report, output_dir)
    print(json.dumps({"run_id": report.run_id, "summary": report.summary_counts, "exports": {k: str(v) for k, v in exported.items()}}, indent=2))
    return 0


def cmd_golden_check(args: argparse.Namespace, root: Path) -> int:
    config_path = Path(args.config) if args.config else root / "configs" / "default_config.json"
    config = TCAConfig.from_json_file(config_path) if config_path.exists() else TCAConfig()
    service = TCAPipelineService(config=config)
    golden_path = Path(args.fixture) if args.fixture else root / "fixtures" / "golden_cases.json"
    res = service.verify_golden_cases(golden_path)
    printable = {k: v for k, v in res.items() if k != "report"}
    print(json.dumps(printable, indent=2, sort_keys=True))
    return 0 if res["passed"] else 1


def cmd_generate_fixtures(args: argparse.Namespace, root: Path) -> int:
    out = Path(args.output) if args.output else root / "fixtures" / "schedule_comparison_dataset.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    dataset = generate_portfolio_demo_dataset(seed=args.seed)
    out.write_text(json.dumps(dataset, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote synthetic dataset to {out} ({len(dataset['parent_orders'])} parent orders, {len(dataset['child_fills'])} child fills)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tca-platform",
        description="Institutional Transaction Cost Analysis (TCA) Platform CLI",
    )
    parser.add_argument("--root", default=None, help="Project root directory")
    parser.add_argument("--config", default=None, help="Path to JSON configuration file")

    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="Run the offline portfolio demonstration and export all reports")
    p_demo.add_argument("--output-dir", default=None, help="Directory for exported artifacts")

    p_analyze = sub.add_parser("analyze", help="Analyze a JSON dataset file and write reports")
    p_analyze.add_argument("--input", required=True, help="Path to input dataset JSON")
    p_analyze.add_argument("--output-dir", required=True, help="Directory for exported artifacts")

    p_golden = sub.add_parser("golden-check", help="Run hand-calculated golden-case verification")
    p_golden.add_argument("--fixture", default=None, help="Path to golden cases fixture JSON")

    p_gen = sub.add_parser("generate-fixtures", help="Regenerate deterministic synthetic demo dataset")
    p_gen.add_argument("--seed", type=int, default=20261128, help="PRNG seed")
    p_gen.add_argument("--output", default=None, help="Output JSON path")

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    root = _resolve_root(args.root)

    if args.command == "demo":
        return cmd_demo(args, root)
    if args.command == "analyze":
        return cmd_analyze(args, root)
    if args.command == "golden-check":
        return cmd_golden_check(args, root)
    if args.command == "generate-fixtures":
        return cmd_generate_fixtures(args, root)
    parser.error(f"Unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
