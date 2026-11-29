from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import List, Optional, Tuple

from fca_control_engine.adapters.alerting import InMemoryAlertDispatcher
from fca_control_engine.adapters.audit_sink import HashChainedAuditSink
from fca_control_engine.adapters.execution_sim import OfflineExecutionSimulator
from fca_control_engine.adapters.http_api import create_http_server
from fca_control_engine.adapters.market_data import FixtureMarketDataProvider
from fca_control_engine.adapters.sqlite_risk_store import SQLiteRiskStore
from fca_control_engine.adapters.telemetry import OTelCompatibleTracer
from fca_control_engine.application.engine import ControlEngine
from fca_control_engine.application.evidence import (
    build_evidence_pack,
    export_evidence_pack,
    verify_evidence_pack_file,
)
from fca_control_engine.application.replay import run_incident_drill, run_order_replay
from fca_control_engine.domain.governance import (
    PolicyRegistry,
    StrategyRegistry,
    load_control_matrix,
    load_policy,
)


def default_project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def bootstrap_engine(
    project_root: Path,
    db_path: str = ":memory:",
    audit_jsonl: Optional[Path] = None,
    alerts_jsonl: Optional[Path] = None,
    active_policy_version: Optional[str] = None,
) -> Tuple[ControlEngine, FixtureMarketDataProvider, SQLiteRiskStore]:
    configs_dir = project_root / "configs"
    fixtures_dir = project_root / "fixtures"

    control_matrix = load_control_matrix(configs_dir / "control_matrix.json")
    policies = [load_policy(p) for p in sorted(configs_dir.glob("policy_v*.json"))]
    policy_registry = PolicyRegistry(policies, active_version=active_policy_version)
    strategy_registry = StrategyRegistry.from_file(configs_dir / "strategies.json")
    market_data = FixtureMarketDataProvider.from_file(fixtures_dir / "market_quotes.json")
    risk_store = SQLiteRiskStore(db_path=db_path)
    audit_sink = HashChainedAuditSink(jsonl_path=audit_jsonl)
    alert_dispatcher = InMemoryAlertDispatcher(jsonl_path=alerts_jsonl)
    tracer = OTelCompatibleTracer()
    execution_sim = OfflineExecutionSimulator()

    engine = ControlEngine(
        policy_registry=policy_registry,
        strategy_registry=strategy_registry,
        control_matrix=control_matrix,
        risk_store=risk_store,
        market_data=market_data,
        audit_sink=audit_sink,
        alert_dispatcher=alert_dispatcher,
        tracer=tracer,
        execution_simulator=execution_sim,
    )
    return engine, market_data, risk_store


def run_demo_command(project_root: Path, output_dir: Path) -> int:
    output_dir.mkdir(parents=True, exist_ok=True)
    db_file = output_dir / "demo_risk_store.sqlite3"
    audit_file = output_dir / "audit_trail.jsonl"
    alerts_file = output_dir / "alerts.jsonl"
    evidence_file = output_dir / "evidence_pack.json"

    for stale in (db_file, audit_file, alerts_file, evidence_file):
        if stale.exists():
            stale.unlink()

    engine, market_data, risk_store = bootstrap_engine(
        project_root=project_root,
        db_path=str(db_file),
        audit_jsonl=audit_file,
        alerts_jsonl=alerts_file,
    )

    try:
        print("=" * 78)
        print("FCA-ORIENTED ALGORITHMIC TRADING CONTROL ENGINE — OFFLINE PORTFOLIO DEMO")
        print("Mode: OFFLINE SIMULATION (Synthetic Fixtures Only; Not Live Trading)")
        print("=" * 78)
        print(
            f"Active Policy: {engine.policy_registry.active_policy.policy_version} "
            f"(sha256={engine.policy_registry.active_policy.checksum_sha256[:16]}...)"
        )
        print(f"Control Matrix: v{engine.control_matrix.matrix_version} ({len(engine.control_matrix.controls)} controls)")
        print("-" * 78)
        print("1) Replaying synthetic order stream (valid, oversized, collar, restricted, stale, rapid-fire):")
        replay = run_order_replay(engine, project_root / "fixtures" / "synthetic_orders.json")
        for row in replay["results"]:
            codes = ",".join(row["failed_codes"]) if row["failed_codes"] else "ALL_CHECKS_PASSED"
            print(
                f"  [{row['status']:<19}] {row['intent_id']} | {row['strategy_id']:<13} | "
                f"{row['instrument']:<9} | {row['scenario']:<34} | {codes}"
            )
        print(
            f"  -> Replay completed: {replay['total_orders']} orders in {replay['elapsed_ms']} ms | "
            f"counts={replay['status_counts']}"
        )

        print("-" * 78)
        print("2) Running kill-switch & dual-control restart incident drill:")
        drill = run_incident_drill(
            engine=engine,
            drill_path=project_root / "fixtures" / "incident_drill.json",
            market_data=market_data,
        )
        for step in drill["transcript"]:
            badge = "PASS" if step["passed"] else "FAIL"
            detail = (
                step.get("actual_outcome")
                or step.get("message")
                or (step.get("details", {}).get("scope", "") + " HALTED")
            )
            print(f"  [{badge}] Step {step['step_index']}: {step['step']:<36} -> {detail}")
        print(f"  -> Incident drill all_expectations_met={drill['all_expectations_met']}")

        print("-" * 78)
        print("3) Exporting and verifying tamper-evident operational evidence pack:")
        pack = build_evidence_pack(
            engine=engine,
            replay_summary=replay,
            incident_drill=drill,
        )
        export_evidence_pack(pack, evidence_file)
        ok, verify_msg = verify_evidence_pack_file(evidence_file)
        print(f"  -> Exported: {evidence_file}")
        print(f"  -> Verification: {'PASS' if ok else 'FAIL'} — {verify_msg}")
        print(
            f"  -> Exposure Summary: global_gross_notional_gbp="
            f"{pack['engine_status_snapshot']['exposure']['global_gross_notional_gbp']} GBP"
        )
        print(
            f"  -> Audit Events: {pack['audit_integrity']['event_count']} | "
            f"Alerts Emitted: {len(pack['alerts'])} | "
            f"Telemetry Spans: {pack['telemetry_spans_count']}"
        )
        print("=" * 78)
        return 0 if (ok and drill["all_expectations_met"]) else 1
    finally:
        risk_store.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fca-control-engine",
        description="Offline FCA-oriented algorithmic trading pre-trade control engine prototype.",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=default_project_root(),
        help="Path to project root containing configs/ and fixtures/.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    demo_p = sub.add_parser("demo", help="Run offline replay, incident drill, and evidence pack export.")
    demo_p.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Directory for generated demo artifacts (default: <root>/artifacts/demo).",
    )

    verify_p = sub.add_parser("verify-evidence", help="Verify an exported evidence_pack.json file.")
    verify_p.add_argument("evidence_path", type=Path, help="Path to evidence_pack.json.")

    serve_p = sub.add_parser("serve", help="Run local offline JSON HTTP API server (default 127.0.0.1:8080).")
    serve_p.add_argument("--host", default="127.0.0.1")
    serve_p.add_argument("--port", type=int, default=8080)
    serve_p.add_argument("--db-path", default=":memory:")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    project_root: Path = args.root.resolve()

    if args.command == "demo":
        out_dir = args.output_dir or (project_root / "artifacts" / "demo")
        return run_demo_command(project_root=project_root, output_dir=out_dir)

    if args.command == "verify-evidence":
        ok, msg = verify_evidence_pack_file(args.evidence_path)
        print(f"{'PASS' if ok else 'FAIL'}: {msg}")
        return 0 if ok else 1

    if args.command == "serve":
        engine, _, risk_store = bootstrap_engine(project_root=project_root, db_path=args.db_path)
        server = create_http_server(engine, host=args.host, port=args.port)
        print(f"Serving FCA Control Engine (OFFLINE SIMULATION) on http://{args.host}:{args.port}")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
            risk_store.close()
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
