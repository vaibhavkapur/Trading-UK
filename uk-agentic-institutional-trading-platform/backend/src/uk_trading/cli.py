"""Command line interface: ``python -m uk_trading.cli <command>``.

Every command runs offline on synthetic fixtures. There is no live command.
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from uk_trading import __version__, netguard
from uk_trading.config import PLATFORM_ROOT, load_settings
from uk_trading.domain.errors import PlatformError
from uk_trading.domain.hashing import canonical_hash, to_canonical

CONFIRM_RESET = "delete-local-state"


def write_report(name: str, body: Dict[str, Any]) -> Path:
    path = PLATFORM_ROOT / "reports" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(to_canonical(body), indent=2) + "\n", encoding="utf-8")
    return path


def header(extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    settings = load_settings()
    base = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "platform_version": __version__,
        "mode": settings.mode,
        "scenario_id": settings.scenario_id,
        "scenario_clock": settings.scenario_clock.isoformat(),
        "seed": settings.seed,
        "synthetic_data": True,
        "disclaimer": "Offline paper trading on synthetic fixtures. No real orders, brokers, market data or money. "
                      "Not investment advice, not a regulatory determination, not a performance claim.",
    }
    base.update(extra or {})
    return base


def print_scenarios(report: Dict[str, Any]) -> None:
    for scenario in report["scenarios"]:
        mark = "PASS" if scenario["passed"] else "FAIL"
        print(f"  [{mark}] {scenario['scenario_id']:<9} {scenario['checks_passed']:>2}/{scenario['checks_total']:<2} "
              f"{scenario['title']}")
        for check in scenario["checks"]:
            if not check["passed"]:
                print(f"         x {check['name']}: observed={json.dumps(check['observed'])[:200]}")


# -- commands ---------------------------------------------------------------------


def cmd_demo(args: argparse.Namespace) -> int:
    from uk_trading.workflows.scenarios import run_scenario

    print("Golden path: research -> proposal -> policy -> independent approval -> paper execution -> reconciliation")
    result = run_scenario("DEMO-A")
    evidence = result.get("evidence", {})
    report = header({"scenario": result, "canonical_result_hash": canonical_hash(
        {"checks": [(c["name"], c["passed"]) for c in result["checks"]], "evidence": evidence})})
    path = write_report("demo-report.json", report)
    if evidence:
        order = evidence["order"]
        print(f"  request handled by {len(set(evidence['agent']['roles']))} agent roles, "
              f"{evidence['agent']['tool_calls']} read-only tool calls, {evidence['agent']['evidence_items']} "
              f"evidence items")
        print(f"  proposal {evidence['proposal_id']}  hash {evidence['proposal_hash'][:16]}...  "
              f"policy {evidence['policy_version']} ({evidence['rules_evaluated']} rules, PASS)")
        print(f"  order    {order['side']} {order['quantity']} {order['instrument_id']} limit {order['limit_price']} "
              f"{order['quote_unit']} via {order['broker_id']} on {order['venue_id']} -> {order['status']}")
        for fill in evidence["fills"]:
            print(f"    fill   {fill['quantity']:>6} @ {fill['price']} {fill['quote_unit']} = GBP "
                  f"{fill['gross_amount_gbp']}  fee GBP {fill['fee_gbp']}")
        ledger = evidence["ledger"]
        print(f"  ledger   NAV GBP {ledger['nav_before_gbp']} -> {ledger['nav_after_gbp']}; GBP cash "
              f"{ledger['gbp_cash_before']} -> {ledger['gbp_cash_after']}; trial balance {ledger['trial_balance']}")
        print(f"  risk     99% 1-day VaR GBP {evidence['risk']['var_99_1d_gbp']} (complete={evidence['risk']['complete']})")
        print(f"  TCA      shortfall {evidence['tca']['implementation_shortfall_bps']} bps, fees GBP "
              f"{evidence['tca']['fee_amount']}, total cost GBP {evidence['tca']['total_cost_base']}")
        print(f"  states   {' '.join(evidence['state_trail'])}")
        print(f"  audit    chain valid={evidence['audit']['valid']} records={evidence['audit'].get('records')}")
    print(f"  checks   {result['checks_passed']}/{result['checks_total']} passed")
    for check in result["checks"]:
        if not check["passed"]:
            print(f"    x {check['name']}: {json.dumps(check['observed'])[:300]}")
    print(f"  report   {path.relative_to(PLATFORM_ROOT)}")
    return 0 if result["passed"] else 1


def cmd_scenarios(args: argparse.Namespace) -> int:
    from uk_trading.workflows.scenarios import run_all

    only = args.only.split(",") if args.only else None
    report = run_all(only=only)
    print(f"Scenarios: {report['passed']}/{report['total']} passed")
    print_scenarios(report)
    if not only:
        path = write_report("scenario-report.json", header(report))
        print(f"  report   {path.relative_to(PLATFORM_ROOT)}")
    return 0 if report["all_passed"] else 1


def cmd_eval(args: argparse.Namespace) -> int:
    from uk_trading.workflows.evaluation import run_evaluation

    report = run_evaluation()
    for case in report["agent_cases"] + report["policy_cases"]:
        print(f"  [{'PASS' if case['passed'] else 'FAIL'}] {case['case_id']} {case['title']}")
        if not case["passed"]:
            print(f"         {json.dumps(case['details'])[:300]}")
    print(f"Evaluation: {report['metrics']}")
    path = write_report("eval-report.json", header(report))
    print(f"  report   {path.relative_to(PLATFORM_ROOT)}")
    return 0 if report["all_passed"] else 1


def cmd_benchmark(args: argparse.Namespace) -> int:
    from uk_trading.workflows.benchmark import run_benchmarks

    report = run_benchmarks(quick=args.quick)
    for name, section in report["benchmarks"].items():
        print(f"  {name}: {json.dumps(to_canonical(section))[:260]}")
    path = write_report("benchmark-report.json", header(report))
    print(f"  correctness checks passed: {report['all_correctness_checks_passed']}")
    print(f"  report   {path.relative_to(PLATFORM_ROOT)}")
    return 0 if report["all_correctness_checks_passed"] else 1


def integration_report() -> Dict[str, Any]:
    """Run every adapter's self-check against real sibling code and map scenario coverage."""
    from uk_trading.domain.models import IntegrationStatus
    from uk_trading.integrations.base import CapabilityRegistry

    settings = load_settings()
    registry = CapabilityRegistry.load(settings)
    scenario_path = PLATFORM_ROOT / "reports" / "scenario-report.json"
    coverage: Dict[int, List[str]] = {}
    scenario_status: Dict[str, bool] = {}
    if scenario_path.is_file():
        for scenario in json.loads(scenario_path.read_text(encoding="utf-8")).get("scenarios", []):
            scenario_status[scenario["scenario_id"]] = bool(scenario["passed"])
            for number in scenario.get("projects", []):
                coverage.setdefault(int(number), []).append(scenario["scenario_id"])
    rows = []
    for entry in registry.entries:
        number = int(entry["number"])
        row: Dict[str, Any] = {"project_number": number, "project_dir": entry["dir"],
                               "capability": entry["capability"], "language": entry["language"],
                               "transport": entry["transport"], "responsibility": entry["responsibility"]}
        try:
            adapter = registry.get(number)
            evidence = adapter.self_check()
            row.update(evidence.model_dump(mode="json"))
            row["operations"] = list(adapter.operations)
        except PlatformError as exc:
            row.update(status=IntegrationStatus.BLOCKED.value, blockers=[f"{exc.code}: {exc.message}"],
                       invoked=[], summary={}, output_sha256=None, limitations=[])
        except Exception as exc:  # a crashing sibling is a blocker to report, not a reason to stop the report
            row.update(status=IntegrationStatus.BLOCKED.value, blockers=[f"{exc.__class__.__name__}: {exc}"[:300]],
                       invoked=[], summary={}, output_sha256=None, limitations=[])
        row["scenarios"] = sorted(coverage.get(number, []))
        row["scenarios_passed"] = all(scenario_status.get(s, False) for s in row["scenarios"]) if row["scenarios"] else None
        print(f"  [{row['status']:<16}] {number:>2} {entry['dir']}")
        rows.append(row)
    verified = [r for r in rows if r["status"] == IntegrationStatus.FIXTURE_VERIFIED.value]
    in_scenario = [r for r in verified if r["scenarios"] and r["scenarios_passed"]]
    return {
        "integrations": rows,
        "summary": {
            "projects": len(rows),
            "fixture_verified_by_self_check": len(verified),
            "exercised_by_a_passing_scenario": len(in_scenario),
            "blocked": [r["project_number"] for r in rows if r["status"] == IntegrationStatus.BLOCKED.value],
            "demo_verified": 0,
            "scenario_report_present": scenario_path.is_file(),
        },
        "status_meaning": {
            "fixture-verified": "the adapter invoked real sibling code on synthetic fixtures and its required proof "
                                "held; this never means broker, venue or data-vendor connectivity was verified",
            "demo-verified": "not used: no authorised demo connectivity test has been performed",
        },
    }


def cmd_report(args: argparse.Namespace) -> int:
    from uk_trading.workflows.scenarios import run_all

    if not (PLATFORM_ROOT / "reports" / "scenario-report.json").is_file() or args.refresh:
        print("Running scenarios for coverage mapping...")
        scenarios = run_all()
        write_report("scenario-report.json", header(scenarios))
        print_scenarios(scenarios)
    print("Running adapter self-checks against sibling code...")
    report = integration_report()
    path = write_report("integration-report.json", header(report))
    summary = report["summary"]
    print(f"Integration: {summary['fixture_verified_by_self_check']}/{summary['projects']} fixture-verified, "
          f"{summary['exercised_by_a_passing_scenario']} exercised by a passing scenario, blocked={summary['blocked']}")
    print(f"  report   {path.relative_to(PLATFORM_ROOT)}")
    return 0 if not summary["blocked"] else 1


def cmd_egress_check(args: argparse.Namespace) -> int:
    """Prove the offline runtime refuses outbound connections (in-process guard)."""
    netguard.install()
    targets = [("1.1.1.1", 443), ("93.184.216.34", 80), ("broker.example.com", 443), ("model.example.org", 443)]
    results = []
    for host, port in targets:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(2)
        try:
            sock.connect((host, port))
            outcome = "REACHED"
        except netguard.EgressDenied:
            outcome = "DENIED"
        except OSError as exc:
            outcome = f"FAILED_BEFORE_GUARD:{exc.__class__.__name__}"
        finally:
            sock.close()
        results.append({"host": host, "port": port, "outcome": outcome})
        print(f"  {host}:{port} -> {outcome}")
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    loop = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        loop.connect(listener.getsockname())
        loopback = "ALLOWED"
    except OSError:
        loopback = "BLOCKED"
    finally:
        loop.close()
        listener.close()
    print(f"  127.0.0.1 loopback -> {loopback}")
    ok = all(r["outcome"] == "DENIED" for r in results) and loopback == "ALLOWED"
    print("egress guard:", "PASS" if ok else "FAIL",
          "(in-process guard; the container network policy is the stronger control)")
    return 0 if ok else 1


def cmd_reset(args: argparse.Namespace) -> int:
    """Delete LOCAL simulation state only. Never touches a non-local database."""
    settings = load_settings()
    if args.confirm != CONFIRM_RESET:
        print(f"refusing to reset: pass --confirm {CONFIRM_RESET} (make reset CONFIRM={CONFIRM_RESET})")
        return 2
    url = settings.database_url
    var_dir = (PLATFORM_ROOT / "var").resolve()
    if not url.startswith("sqlite:///"):
        print("refusing to reset: the configured database is not a local SQLite file; "
              "this command never connects to external environments")
        return 2
    db_path = Path(url.replace("sqlite:///", "", 1)).resolve()
    if var_dir not in db_path.parents:
        print(f"refusing to reset: {db_path} is outside {var_dir}")
        return 2
    removed = []
    for candidate in (db_path, Path(str(db_path) + "-wal"), Path(str(db_path) + "-shm")):
        if candidate.is_file():
            candidate.unlink()
            removed.append(candidate.name)
    print(f"local simulation state reset; removed {removed or 'nothing (no database file existed)'}")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    uvicorn.run("uk_trading.api.main:app", host=args.host, port=args.port, log_level="info")
    return 0


def cmd_health(args: argparse.Namespace) -> int:
    from uk_trading.platform import Platform

    platform = Platform()
    platform.bootstrap()
    try:
        print(json.dumps(to_canonical(platform.health()), indent=2))
    finally:
        platform.close()
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="uk-trading", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("demo", help="golden path on a fresh database").set_defaults(fn=cmd_demo)
    scenarios = sub.add_parser("scenarios", help="all specialised and adversarial scenarios")
    scenarios.add_argument("--only", default="", help="comma-separated scenario ids, e.g. DEMO-B4,DEMO-C")
    scenarios.set_defaults(fn=cmd_scenarios)
    sub.add_parser("eval", help="fixture agent and policy evaluation").set_defaults(fn=cmd_eval)
    bench = sub.add_parser("benchmark", help="reproducible local measurements")
    bench.add_argument("--quick", action="store_true", help="quarter-size sample counts")
    bench.set_defaults(fn=cmd_benchmark)
    report = sub.add_parser("report", help="integration report from real adapter self-checks")
    report.add_argument("--refresh", action="store_true", help="re-run scenarios first")
    report.set_defaults(fn=cmd_report)
    sub.add_parser("egress-check", help="prove outbound connections are refused").set_defaults(fn=cmd_egress_check)
    reset = sub.add_parser("reset", help="delete local simulation state")
    reset.add_argument("--confirm", default="")
    reset.set_defaults(fn=cmd_reset)
    serve = sub.add_parser("serve", help="run the API")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8031)
    serve.set_defaults(fn=cmd_serve)
    sub.add_parser("health", help="print platform health").set_defaults(fn=cmd_health)
    args = parser.parse_args(argv)
    try:
        return int(args.fn(args))
    except PlatformError as exc:
        print(f"error: {exc.code}: {exc.message}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
