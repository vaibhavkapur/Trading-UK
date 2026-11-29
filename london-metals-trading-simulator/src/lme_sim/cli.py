"""CLI entrypoint for offline demo, fixture validation, replay, and stress analysis."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import List, Optional

from .analytics import compute_curve_risk, run_stress_scenarios
from .calendar import PromptCalendar
from .contracts import ContractRegistry
from .engine import DiscreteEventSimulator
from .reporting import build_json_report, render_terminal_report, summary_to_dict
from .storage import AnalyticsStore
from .types import parse_iso_date


def _default_project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def run_replay_pipeline(
    project_root: Path,
    config_path: Path,
    replay_path: Path,
    stress_path: Path,
    output_json: Optional[Path] = None,
    db_path: Optional[str] = None,
    backend: str = "auto",
) -> int:
    t0 = time.perf_counter()
    config = json.loads(config_path.read_text(encoding="utf-8"))
    replay = json.loads(replay_path.read_text(encoding="utf-8"))
    stress_cfg = json.loads(stress_path.read_text(encoding="utf-8"))

    fixtures_dir = project_root / "fixtures"
    contracts = ContractRegistry.from_json_file(fixtures_dir / "contracts.json")
    calendar = PromptCalendar.from_json_file(fixtures_dir / "holidays.json")

    run_id = str(replay.get("replay_name", "demo-run"))
    val_date = parse_iso_date(replay.get("valuation_date", config.get("valuation_date", "2026-06-15")))

    sim = DiscreteEventSimulator(
        contracts=contracts,
        calendar=calendar,
        config=config,
        run_id=run_id,
    )
    sim.schedule_events(replay["events"])
    summary = sim.run_all(valuation_date=val_date)
    assert sim.current_snapshot is not None

    risk_profiles = compute_curve_risk(sim.ledger, sim.current_snapshot)
    stress_results = run_stress_scenarios(
        ledger=sim.ledger,
        base_snapshot=sim.current_snapshot,
        market_gen=sim.market_gen,
        scenarios=stress_cfg.get("scenarios", []),
        max_margin_utilization=sim.risk_cfg.max_margin_utilization_ratio,
    )

    store_cfg = config.get("storage", {})
    chosen_backend = backend if backend != "auto" else str(store_cfg.get("backend", "auto"))
    chosen_path = db_path if db_path is not None else str(store_cfg.get("path", ":memory:"))

    store = AnalyticsStore(backend=chosen_backend, path=chosen_path)
    try:
        store.persist_simulation(
            run_id=run_id,
            config_version=sim.config_version,
            valuation_date=val_date.isoformat(),
            summary_dict=summary_to_dict(summary),
            reports=sim.reports,
            fills=sim.ledger.fills,
            positions=sim.ledger.open_positions(),
            alerts=sim.alerts,
            scenarios=stress_results,
        )
        counts = store.table_counts(run_id)
        active_backend = store.backend
    finally:
        store.close()

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    terminal_text = render_terminal_report(
        run_id=run_id,
        config_version=sim.config_version,
        valuation_date=val_date.isoformat(),
        storage_backend=f"{active_backend} ({counts['fills']} fills, {counts['alerts']} alerts stored)",
        summary=summary,
        reports=sim.reports,
        alerts=sim.alerts,
        risk_profiles=risk_profiles,
        stress_results=stress_results,
    )
    print(terminal_text)
    print(f"Elapsed wall time: {elapsed_ms:.2f} ms")

    if output_json is not None:
        output_json.parent.mkdir(parents=True, exist_ok=True)
        json_text = build_json_report(
            run_id=run_id,
            config_version=sim.config_version,
            valuation_date=val_date.isoformat(),
            storage_backend=active_backend,
            summary=summary,
            reports=sim.reports,
            alerts=sim.alerts,
            risk_profiles=risk_profiles,
            stress_results=stress_results,
        )
        output_json.write_text(json_text + "\n", encoding="utf-8")
        print(f"JSON report written to: {output_json}")

    return 0


def validate_fixtures(project_root: Path) -> int:
    fixtures_dir = project_root / "fixtures"
    manifest = json.loads((fixtures_dir / "manifest.json").read_text(encoding="utf-8"))
    contracts = ContractRegistry.from_json_file(fixtures_dir / "contracts.json")
    calendar = PromptCalendar.from_json_file(fixtures_dir / "holidays.json")
    replay = json.loads((fixtures_dir / "copper_spread_replay.json").read_text(encoding="utf-8"))

    for fname in manifest.get("files", []):
        if not (fixtures_dir / fname).exists():
            print(f"ERROR: Missing fixture listed in manifest: {fname}", file=sys.stderr)
            return 1

    print(
        f"Fixtures valid: {len(contracts.all())} contracts ({', '.join(contracts.symbols())}), "
        f"{len(calendar.holidays)} holidays ({calendar.calendar_name}), "
        f"{len(replay.get('events', []))} replay events, "
        f"revision={manifest.get('revision')}"
    )
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    root = _default_project_root()
    parser = argparse.ArgumentParser(
        prog="lme-sim",
        description="London Metals Trading Simulator (offline synthetic LME-inspired prototype)",
    )
    sub = parser.add_subparsers(dest="command")

    demo_p = sub.add_parser("demo", help="Run the offline copper forward spread replay & stress demo")
    demo_p.add_argument("--config", type=Path, default=root / "configs" / "default.json")
    demo_p.add_argument("--replay", type=Path, default=root / "fixtures" / "copper_spread_replay.json")
    demo_p.add_argument("--stress", type=Path, default=root / "configs" / "stress_scenarios.json")
    demo_p.add_argument("--output-json", type=Path, default=None)
    demo_p.add_argument("--db", type=str, default=None)
    demo_p.add_argument("--backend", choices=["auto", "sqlite", "duckdb"], default="auto")

    sub.add_parser("validate-fixtures", help="Validate fixture manifest, contracts, and calendar")

    args = parser.parse_args(argv)
    if args.command in (None, "demo"):
        cfg = getattr(args, "config", root / "configs" / "default.json")
        rep = getattr(args, "replay", root / "fixtures" / "copper_spread_replay.json")
        st = getattr(args, "stress", root / "configs" / "stress_scenarios.json")
        out_json = getattr(args, "output_json", None)
        db = getattr(args, "db", None)
        backend = getattr(args, "backend", "auto")
        return run_replay_pipeline(root, cfg, rep, st, out_json, db, backend)
    if args.command == "validate-fixtures":
        return validate_fixtures(root)
    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
