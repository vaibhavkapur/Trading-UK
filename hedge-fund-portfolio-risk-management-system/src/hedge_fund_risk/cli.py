"""Command-line interface for the Hedge Fund Portfolio Risk Management System."""

from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path
from typing import List, Optional

from .config import load_config
from .engine import RiskEngine, run_daily_risk
from .models import ReportStatus
from .report import render_terminal_summary, write_report_bundle
from .snapshot import load_market_payload, load_positions_payload
from .storage import RiskAuditStore
from .stress import load_stress_scenarios
from .var_es import load_historical_returns


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _cmd_daily_report(args: argparse.Namespace) -> int:
    report = run_daily_risk(
        config_path=Path(args.config),
        positions_path=Path(args.positions),
        market_path=Path(args.market),
        returns_path=Path(args.returns),
        stress_path=Path(args.stress),
        correlation_id=args.correlation_id,
    )
    print(render_terminal_summary(report))
    if args.output_dir:
        paths = write_report_bundle(report, Path(args.output_dir))
        print(f"Wrote JSON report: {paths['json']}")
        print(f"Wrote Markdown report: {paths['markdown']}")
    if args.db:
        store = RiskAuditStore(Path(args.db))
        store.save_report(report)
        print(f"Saved report & escalations to audit DB: {args.db}")
    return 0 if report.status != ReportStatus.BLOCKED else 2


def _cmd_ack_breach(args: argparse.Namespace) -> int:
    store = RiskAuditStore(Path(args.db))
    updated = store.record_breach_acknowledgement(
        breach_id=args.breach_id,
        acknowledged_by=args.by,
        rationale=args.rationale,
        action_plan=args.action_plan,
    )
    print(
        f"Acknowledged {updated.breach_id} [{updated.severity.value}] by "
        f"{updated.acknowledgement.acknowledged_by} at {updated.acknowledgement.acknowledged_at}"
    )
    return 0


def _cmd_list_breaches(args: argparse.Namespace) -> int:
    store = RiskAuditStore(Path(args.db))
    breaches = store.list_breaches(status=args.status)
    if not breaches:
        print("No matching breach records found.")
        return 0
    for br in breaches:
        ack_note = (
            f"ack_by={br.acknowledgement.acknowledged_by}" if br.acknowledgement else "unacknowledged"
        )
        print(
            f"{br.breach_id} | {br.as_of_date} | {br.severity.value:7s} | "
            f"{br.status.value:12s} | {br.limit_id} | obs={br.observed_value:.4f} | {ack_note}"
        )
    return 0


def _cmd_demo(args: argparse.Namespace) -> int:
    root = _default_repo_root()
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    db_path = out_dir / "risk_audit.sqlite"

    config_path = root / "configs" / "default_risk_config.json"
    positions_path = root / "fixtures" / "positions.json"
    market_path = root / "fixtures" / "market_snapshot.json"
    returns_path = root / "fixtures" / "historical_returns.csv"
    stress_path = root / "fixtures" / "stress_scenarios.json"

    print("\n>>> STEP 1: Daily Multi-Asset Portfolio Risk Report (Equity, GBP & Rate Shocks)")
    report = run_daily_risk(
        config_path=config_path,
        positions_path=positions_path,
        market_path=market_path,
        returns_path=returns_path,
        stress_path=stress_path,
        correlation_id="DEMO-20260615-DAILY",
    )
    print(render_terminal_summary(report))
    paths = write_report_bundle(report, out_dir, prefix="daily_risk_report")
    store = RiskAuditStore(db_path)
    store.save_report(report)
    print(f"Saved baseline report bundle: {paths['markdown']} & {paths['json']}")

    print("\n>>> STEP 2: Breach Escalation & Separate Acknowledgement Workflow")
    if report.breaches:
        hard_breaches = [b for b in report.breaches if b.severity.value == "BREACH"]
        first_breach = hard_breaches[0] if hard_breaches else report.breaches[0]
        print(
            f"Open escalation detected: {first_breach.breach_id} ({first_breach.limit_name}, "
            f"severity={first_breach.severity.value}, owner={first_breach.escalation_owner})"
        )
        acked = store.record_breach_acknowledgement(
            breach_id=first_breach.breach_id,
            acknowledged_by="J. Patel (Chief Risk Officer)",
            rationale="Historical COVID-2020 shock exceeds 12% NAV stress limit; partial FTSE put hedge active.",
            action_plan="Add incremental FTSE/S&P downside put spread and reduce gross equity beta by 10% within 2 sessions.",
        )
        print(
            f"Separately acknowledged: {acked.breach_id} -> status={acked.status.value} "
            f"by {acked.acknowledgement.acknowledged_by}"
        )
    else:
        print("No warnings or breaches triggered in baseline run.")

    print("\n>>> STEP 3: Failure & Recovery Drill (Missing USD/GBP FX Rate Blocks Report)")
    cfg = load_config(config_path)
    pos_payload, pos_hash = load_positions_payload(positions_path)
    mkt_payload, mkt_hash = load_market_payload(market_path)
    ret_dates, ret_series, ret_hash = load_historical_returns(returns_path)
    scenarios, stress_hash = load_stress_scenarios(stress_path)

    broken_mkt = copy.deepcopy(mkt_payload)
    broken_mkt["fx_rates_to_gbp"].pop("USD", None)
    engine = RiskEngine(cfg)
    blocked_report = engine.run_from_payloads(
        positions_payload=pos_payload,
        market_payload=broken_mkt,
        return_dates=ret_dates,
        return_series=ret_series,
        stress_scenarios=scenarios,
        input_hashes={
            "positions": pos_hash,
            "market_snapshot": "FAULT_INJECTED_NO_USD_FX",
            "historical_returns": ret_hash,
            "stress_scenarios": stress_hash,
        },
        correlation_id="DEMO-20260615-FAULT-FX",
    )
    print(render_terminal_summary(blocked_report))
    store.save_report(blocked_report)
    write_report_bundle(blocked_report, out_dir, prefix="blocked_missing_fx_report")

    print("\n>>> STEP 4: Recovery Verification (Restored USD/GBP FX Rate -> COMPLETE)")
    recovered_report = engine.run_from_payloads(
        positions_payload=pos_payload,
        market_payload=mkt_payload,
        return_dates=ret_dates,
        return_series=ret_series,
        stress_scenarios=scenarios,
        input_hashes={
            "positions": pos_hash,
            "market_snapshot": mkt_hash,
            "historical_returns": ret_hash,
            "stress_scenarios": stress_hash,
        },
        correlation_id="DEMO-20260615-RECOVERY",
    )
    store.save_report(recovered_report)
    print(
        f"Recovery run {recovered_report.correlation_id}: status={recovered_report.status.value} | "
        f"NAV=£{float(recovered_report.snapshot.nav_gbp):,.2f} | "
        f"reconciled={recovered_report.reconciliation_checks.get('nav_reconciled')}"
    )
    summary_manifest = {
        "demo_output_dir": str(out_dir),
        "audit_db": str(db_path),
        "reports_saved": store.list_reports(limit=10),
        "open_breaches": [b.breach_id for b in store.list_breaches(status="OPEN")],
        "acknowledged_breaches": [b.breach_id for b in store.list_breaches(status="ACKNOWLEDGED")],
    }
    (out_dir / "demo_manifest.json").write_text(
        json.dumps(summary_manifest, indent=2) + "\n", encoding="utf-8"
    )
    print(f"Demo complete. Artifacts written to: {out_dir}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    root = _default_repo_root()
    parser = argparse.ArgumentParser(
        prog="hf-risk",
        description="Hedge Fund Portfolio Risk Management System (Offline-First Prototype)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_daily = sub.add_parser("daily-report", help="Generate a daily portfolio risk report")
    p_daily.add_argument("--config", default=str(root / "configs" / "default_risk_config.json"))
    p_daily.add_argument("--positions", default=str(root / "fixtures" / "positions.json"))
    p_daily.add_argument("--market", default=str(root / "fixtures" / "market_snapshot.json"))
    p_daily.add_argument("--returns", default=str(root / "fixtures" / "historical_returns.csv"))
    p_daily.add_argument("--stress", default=str(root / "fixtures" / "stress_scenarios.json"))
    p_daily.add_argument("--correlation-id", default=None)
    p_daily.add_argument("--output-dir", default=None)
    p_daily.add_argument("--db", default=None)
    p_daily.set_defaults(func=_cmd_daily_report)

    p_ack = sub.add_parser("ack-breach", help="Separately acknowledge an open risk breach")
    p_ack.add_argument("--db", required=True)
    p_ack.add_argument("--breach-id", required=True)
    p_ack.add_argument("--by", required=True)
    p_ack.add_argument("--rationale", required=True)
    p_ack.add_argument("--action-plan", required=True)
    p_ack.set_defaults(func=_cmd_ack_breach)

    p_list = sub.add_parser("list-breaches", help="List persisted risk breaches")
    p_list.add_argument("--db", required=True)
    p_list.add_argument("--status", choices=["OPEN", "ACKNOWLEDGED", "RESOLVED"], default=None)
    p_list.set_defaults(func=_cmd_list_breaches)

    p_demo = sub.add_parser("demo", help="Run offline end-to-end portfolio risk & failure/recovery demo")
    p_demo.add_argument("--output-dir", default=str(root / "artifacts" / "demo_output"))
    p_demo.set_defaults(func=_cmd_demo)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
