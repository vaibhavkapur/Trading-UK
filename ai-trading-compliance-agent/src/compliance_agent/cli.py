"""Command-line interface for offline demo replay, evidence export, and local API server."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import List, Optional

from compliance_agent.api.http_server import create_stdlib_server
from compliance_agent.services.evidence_pack import (
    build_default_service,
    export_evidence_pack,
    run_synthetic_replay,
)


def _default_project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="compliance-agent",
        description="AI Trading Compliance Agent — Offline Demo, Replay, and Local API",
    )
    parser.add_argument(
        "--project-root",
        type=Path,
        default=_default_project_root(),
        help="Path to ai-trading-compliance-agent directory",
    )
    parser.add_argument(
        "--db-path",
        default=":memory:",
        help="SQLite database path (default: in-memory for clean offline demo)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Directory to export exceptions_report.md and compliance_evidence_pack.json",
    )
    parser.add_argument(
        "--serve",
        action="store_true",
        help="Start local HTTP server after loading fixtures (127.0.0.1:8015)",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8015)

    args = parser.parse_args(argv)
    project_root: Path = args.project_root.resolve()
    output_dir = args.output_dir or (project_root / "artifacts" / "demo_output")

    service = build_default_service(project_root=project_root, db_path=args.db_path)

    if args.serve:
        server = create_stdlib_server(service, host=args.host, port=args.port)
        print(f"Serving AI Trading Compliance Agent on http://{args.host}:{args.port} (offline fixtures)")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            server.shutdown()
        return 0

    orders_path = project_root / "fixtures" / "synthetic_orders.json"
    report = run_synthetic_replay(
        service=service,
        orders_path=orders_path,
        include_reviewer_demo=True,
        include_failure_recovery_drill=True,
    )
    md_path, json_path = export_evidence_pack(service, report, output_dir)

    print("=== AI Trading Compliance Agent — Offline Replay Demo ===")
    print(f"Policy Version : {report.policy_version} (hash={report.policy_hash})")
    print(f"Total Orders   : {report.total_orders}")
    print(
        f"Decisions      : PASS={report.counts_by_decision['PASS']}, "
        f"REVIEW={report.counts_by_decision['REVIEW']}, "
        f"BLOCK={report.counts_by_decision['BLOCK']}"
    )
    print(f"Expected Match : {report.expected_match_count}/{report.total_orders}")
    print(f"Audit Integrity: {'VERIFIED' if report.audit_integrity_verified else 'FAILED'}")
    print(f"Failure Drill  : {'PASSED' if report.failure_recovery_drill.get('passed') else 'FAILED'}")
    print(f"Elapsed (ms)   : {report.elapsed_ms:.2f}")
    print()
    print("Order Outcomes:")
    for b in report.cases:
        ev = b.evaluation
        rules = ", ".join(r.rule_id for r in ev.triggered_rules) or "ALL_PASS"
        flag = " [INJECTION_FLAGGED]" if ev.injection_detected else ""
        print(
            f"  {ev.client_order_id} | {ev.strategy_id:17s} | {ev.instrument:12s} | "
            f"{ev.decision.value:6s} | {rules}{flag}"
        )
    print()
    print(f"Exceptions Report (Markdown): {md_path}")
    print(f"Evidence Pack (JSON)        : {json_path}")
    print()
    print(f"NOTICE: {report.regulatory_scope_limitations}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
