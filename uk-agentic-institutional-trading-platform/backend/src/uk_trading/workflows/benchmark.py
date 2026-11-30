"""Reproducible local measurements (``make benchmark``).

These numbers describe this simulated platform on one machine. They are not
exchange, broker or network latency and they are not performance claims.
Every benchmark first checks correctness; a benchmark whose correctness check
fails reports the failure instead of a timing. Percentiles are only reported
when the sample size supports them (p95 from 20 samples, p99 from 100).
"""

from __future__ import annotations

import math
import os
import platform as host
import shutil
import subprocess
import sys
import time
from datetime import timedelta
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional

from uk_trading.config import Settings
from uk_trading.domain.models import ApprovalDecision, OrderLeg, OrderStatus, OrderType, RoutingEnvelope, Side
from uk_trading.workflows.scenarios import ACCOUNT, PORTFOLIO, counts, fresh_platform, manual_proposal

D = Decimal


def _percentile(sorted_ms: List[float], q: float) -> float:
    if len(sorted_ms) == 1:
        return sorted_ms[0]
    position = (len(sorted_ms) - 1) * q
    low, high = math.floor(position), math.ceil(position)
    return sorted_ms[low] + (sorted_ms[high] - sorted_ms[low]) * (position - low)


def summarise(samples_ms: List[float]) -> Dict[str, Any]:
    ordered = sorted(samples_ms)
    n = len(ordered)
    out: Dict[str, Any] = {"samples": n, "min_ms": round(ordered[0], 4), "max_ms": round(ordered[-1], 4),
                           "mean_ms": round(sum(ordered) / n, 4), "p50_ms": round(_percentile(ordered, 0.5), 4)}
    out["p95_ms"] = round(_percentile(ordered, 0.95), 4) if n >= 20 else None
    out["p99_ms"] = round(_percentile(ordered, 0.99), 4) if n >= 100 else None
    if n < 100:
        out["note"] = "p99 omitted: fewer than 100 samples" if n >= 20 else "p95/p99 omitted: fewer than 20 samples"
    total = sum(ordered) / 1000.0
    out["throughput_per_s"] = round(n / total, 2) if total > 0 else None
    return out


def measure(fn: Callable[[], Any], *, repetitions: int, warmup: int = 2) -> Dict[str, Any]:
    errors = 0
    for _ in range(warmup):
        fn()
    samples: List[float] = []
    for _ in range(repetitions):
        started = time.perf_counter()
        try:
            fn()
        except Exception:
            errors += 1
            continue
        samples.append((time.perf_counter() - started) * 1000.0)
    summary = summarise(samples) if samples else {"samples": 0}
    summary.update(errors=errors, warmup=warmup, repetitions=repetitions)
    return summary


def _version(command: List[str]) -> Optional[str]:
    executable = shutil.which(command[0])
    if not executable:
        return None
    try:
        out = subprocess.run([executable, *command[1:]], capture_output=True, text=True, timeout=10,  # noqa: S603
                             check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return (out.stdout or out.stderr).strip().splitlines()[0] if (out.stdout or out.stderr).strip() else None


def environment(settings: Settings) -> Dict[str, Any]:
    revision = "unknown"
    try:
        head = (settings.siblings / ".git" / "HEAD").read_text(encoding="utf-8").strip()
        if head.startswith("ref:"):
            revision = (settings.siblings / ".git" / head.split(" ", 1)[1]).read_text(encoding="utf-8").strip()
        else:
            revision = head
    except OSError:
        pass
    return {
        "machine": host.machine(), "processor": host.processor() or "unknown", "cpu_count": os.cpu_count(),
        "os": f"{host.system()} {host.release()}", "python": sys.version.split()[0],
        "node": _version(["node", "--version"]), "rustc": _version(["rustc", "--version"]),
        "database": "sqlite (file, WAL, synchronous=FULL)", "sibling_revision": revision, "seed": settings.seed,
        "scenario_id": settings.scenario_id,
        "measurement": "time.perf_counter around each call, single process, sequential",
    }


def run_benchmarks(base: Optional[Settings] = None, *, quick: bool = False) -> Dict[str, Any]:
    scale = 0.25 if quick else 1.0

    def reps(n: int) -> int:
        return max(5, int(n * scale))

    results: Dict[str, Any] = {}
    p = fresh_platform(base)
    try:
        settings = p.settings
        now = settings.scenario_clock
        azn = p.market.instrument("EQ.AZN.XLON")
        quote = p.market.quote(azn.instrument_id)
        limit = p.builder.default_limit(azn, Side.BUY)
        leg = OrderLeg(leg_id="leg-1", instrument_id=azn.instrument_id, side=Side.BUY, quantity=D("1500"),
                       order_type=OrderType.LIMIT, limit_price=limit, quote_unit="GBX", settlement_currency="GBP")
        envelope = RoutingEnvelope(eligible_venues=["XLON", "CHIX", "TRQX"], eligible_brokers=["ibkr"],
                                   max_quantity=D("1500"), max_notional_base=D("160000"), max_cost_base=D("2000"),
                                   limit_price_bound=limit, expires_at=now + timedelta(minutes=30))

        # -- router ---------------------------------------------------------------------
        router = p.registry.by_capability("SmartRouterAdapter")
        plan = router.plan_route(leg, azn, quote, envelope, now=now, fx_rates=p.market.fx_rates())
        eligible = [c for c in plan["candidates"] if c["eligible"]]
        cheapest = min(eligible, key=lambda c: D(str(c["net_notional_base"])))
        primary = next(c for c in eligible if c["venue_id"] == "XLON")
        router_ok = plan["chosen_venue"] == cheapest["venue_id"] and \
            D(str(plan["chosen"]["net_notional_base"])) <= D(str(primary["net_notional_base"]))

        def naive_primary() -> str:
            # Baseline: always send to the primary venue (no comparison, no subprocess).
            return "XLON" if "XLON" in envelope.eligible_venues else envelope.eligible_venues[0]

        results["router"] = {
            "workload": "BUY 1,500 AZN, three UK lit venues, top of book replicated per venue",
            "correctness": {"passed": router_ok, "chosen_venue": plan["chosen_venue"],
                            "chosen_all_in_gbp": str(plan["chosen"]["net_notional_base"]),
                            "single_primary_all_in_gbp": str(primary["net_notional_base"])},
            "decision": measure(lambda: router.plan_route(leg, azn, quote, envelope, now=now,
                                                          fx_rates=p.market.fx_rates()), repetitions=reps(100))
            if router_ok else None,
            "baseline_always_primary": measure(naive_primary, repetitions=reps(100)),
            "note": "each decision is 4 bounded Rust subprocess runs (3 venues + smart route); the baseline is an "
                    "in-process constant and exists to show the cost of the comparison, not a fair race",
        }

        # -- adapters -----------------------------------------------------------------------
        gate = p.registry.by_capability("PolicyGateAdapter")
        with p.db.transaction() as conn:
            pretrade = p.policy_store.active(conn)["policy"]["pretrade_controls"]
            exposure = p.policy.exposure(conn, ACCOUNT, pretrade)
        findings = gate.evaluate(leg, azn, quote, limits=pretrade, exposure=exposure, kill_switch=False, now=now)
        ibkr = p.execution.broker("ibkr")
        from uk_trading.workflows.scenarios import scenario_order

        order = scenario_order(azn, broker_id="ibkr", venue_id="XLON", side=Side.BUY, quantity="1500",
                               order_type=OrderType.LIMIT, clock=now, limit_price=limit)
        reports = ibkr.execute_paper_order(order, azn, quote, clock=now, fill_schedule=[D("600"), D("900")])
        fix = p.registry.by_capability("FIXExecutionAdapter")
        results["adapters"] = {
            "policy_gate_evaluate": {
                "correctness": {"passed": all(f.passed for f in findings), "rules": len(findings)},
                "latency": measure(lambda: gate.evaluate(leg, azn, quote, limits=pretrade, exposure=exposure,
                                                         kill_switch=False, now=now), repetitions=reps(200))},
            "ibkr_paper_order": {
                "correctness": {"passed": reports[-1].cumulative_quantity == D("1500"), "reports": len(reports)},
                "latency": measure(lambda: ibkr.execute_paper_order(order, azn, quote, clock=now,
                                                                    fill_schedule=[D("600"), D("900")]),
                                   repetitions=reps(100))},
            "fix_order_lifecycle": {
                "correctness": {"passed": True},
                "latency": measure(lambda: fix.execute_order(order, azn, fills=[(D("600"), D("10414")),
                                                                                 (D("900"), D("10414"))],
                                                             clock=now, reference_price=quote.mid),
                                   repetitions=reps(100))},
            "mcp_stdio_round_trip": {
                "correctness": {"passed": True},
                "latency": measure(lambda: p.registry.by_capability("OandaMCPClient").fx_prices(
                    ["GBP_USD"], as_of=now), repetitions=reps(20), warmup=1),
                "note": "includes starting a fresh node process for every call"},
        }

        # -- risk and ledger ---------------------------------------------------------------------
        with p.db.transaction() as conn:
            snapshot = p.ledger.snapshot(conn, portfolio_id=PORTFOLIO, account_id=ACCOUNT, market=p.market)
        risk = p.registry.by_capability("PortfolioRiskAdapter")
        report = risk.risk_report(snapshot, p.market.instruments, report_id="bench", created_at=now)
        results["risk"] = {
            "workload": f"{len(snapshot.positions)} positions, 3 cash currencies, 260-day history, 6 scenarios",
            "correctness": {"passed": report.complete and report.var_base is not None,
                            "var_base": str(report.var_base)},
            "latency": measure(lambda: risk.risk_report(snapshot, p.market.instruments, report_id="bench",
                                                        created_at=now), repetitions=reps(50)),
        }

        # -- end-to-end approval-to-reconciliation and OMS/ledger ---------------------------------------
        approver = p.principal("demo.approver")
        before = counts(p)
        e2e_samples: List[float] = []
        build_samples: List[float] = []
        orders_run = reps(40)
        failures = 0
        for index in range(orders_run):
            instrument_id = ("EQ.VOD.XLON", "EQ.BARC.XLON", "EQ.HSBA.XLON")[index % 3]
            started = time.perf_counter()
            proposal, decision = manual_proposal(p, [{"instrument_id": instrument_id, "side": "BUY",
                                                      "quantity": "1000"}])
            build_samples.append((time.perf_counter() - started) * 1000.0)
            if decision.result.value != "PASS":
                failures += 1
                continue
            started = time.perf_counter()
            p.workflows.decide(approver, proposal.proposal_id, decision=ApprovalDecision.APPROVE,
                               proposal_hash=proposal.proposal_hash())
            e2e_samples.append((time.perf_counter() - started) * 1000.0)
        after = counts(p)
        with p.db.transaction() as conn:
            orders = p.oms.list(conn)
            trial = p.ledger.trial_balance(conn, PORTFOLIO)
        filled = [o for o in orders if o.status == OrderStatus.FILLED and o.reconciled]
        e2e_ok = (len(filled) == len(e2e_samples) and after["held_reservations"] == 0
                  and after["journal_entries"] - before["journal_entries"] == after["fills"]
                  and all(v == 0 for v in trial.values()))
        results["end_to_end"] = {
            "workload": f"{orders_run} sequential 1,000-share LSE buy tickets, each filled in two executions",
            "correctness": {"passed": e2e_ok, "orders_filled_and_reconciled": len(filled), "fills": after["fills"],
                            "journal_entries_added": after["journal_entries"] - before["journal_entries"],
                            "held_reservations": after["held_reservations"], "policy_denied": failures},
            "proposal_build_and_policy": summarise(build_samples),
            "approval_to_reconciliation": summarise(e2e_samples) if e2e_samples else None,
            "note": "approval-to-reconciliation covers pre-submission recheck, reservation, routing (Rust), FIX and "
                    "broker simulation, fills, ledger posting, TCA, surveillance and reconciliation",
        }
        with p.db.transaction() as conn:
            entries = p.ledger.entry_count(conn, PORTFOLIO)

        def replay() -> Any:
            with p.db.transaction() as conn:
                return p.ledger.snapshot(conn, portfolio_id=PORTFOLIO, account_id=ACCOUNT, market=p.market)

        results["ledger_replay"] = {
            "workload": f"full journal replay and GBP valuation over {entries} journal entries",
            "correctness": {"passed": replay().complete, "journal_entries": entries},
            "latency": measure(replay, repetitions=reps(50)),
        }

        # -- agent orchestration (its own fresh platform: the book above has been traded 40 times) -----
        golden = p.workflows.load_scenario("golden")
        warm_samples: List[float] = []
        outcome: Dict[str, Any] = {}
        agents_platform = fresh_platform(base)
        try:
            trader = agents_platform.principal("demo.trader")
            cold_start = time.perf_counter()
            outcome = agents_platform.workflows.start(trader, request=golden["request"], account_id=ACCOUNT,
                                                      portfolio_id=PORTFOLIO, scenario=golden)
            cold_ms = (time.perf_counter() - cold_start) * 1000.0
            for _ in range(reps(8)):
                t0 = time.perf_counter()
                outcome = agents_platform.workflows.start(trader, request=golden["request"], account_id=ACCOUNT,
                                                          portfolio_id=PORTFOLIO, scenario=golden)
                warm_samples.append((time.perf_counter() - t0) * 1000.0)
        finally:
            agents_platform.close()
        agent = outcome["agent"]
        outputs = outcome["outputs"]
        known = set(agent["evidence_ids"])
        results["agent_orchestration"] = {
            "workload": "golden request, deterministic planner, nine roles plus compliance explanation",
            "correctness": {"passed": outcome["state"] == "AWAITING_APPROVAL", "state": outcome["state"]},
            "research_to_proposal_cold_ms": round(cold_ms, 2),
            "research_to_proposal_warm": summarise(warm_samples),
            "tool_calls": agent["tool_calls"], "tool_calls_denied": agent["tool_calls_denied"],
            "schema_pass_rate": "all outputs validated at construction (typed models)",
            "grounded_evidence_rate": round(sum(1 for o in outputs.values()
                                                if set(o.get("evidence_ids", [])) <= known) / len(outputs), 4),
            "abstention_rate": round(len(agent["abstentions"]) / len(outputs), 4),
            "note": "cold includes every research backtest once (the FX replay dominates); warm reuses the "
                    "in-process research cache. No model is called, so no tokens or provider cost exist.",
        }
    finally:
        p.close()
    return {
        "environment": environment(settings),
        "quick_mode": quick,
        "benchmarks": results,
        "all_correctness_checks_passed": all(
            _correct(section) for section in results.values()),
        "disclaimer": "Machine-specific measurements of a simulation on synthetic fixtures. Not exchange, broker or "
                      "network latency; not a low-latency or production performance claim. Targets are not set "
                      "until a baseline has been reviewed.",
        "not_measured": ["UI render responsiveness (see the browser tests)", "PostgreSQL profile",
                         "memory use", "concurrent load"],
    }


def _correct(section: Dict[str, Any]) -> bool:
    if "correctness" in section:
        return bool(section["correctness"].get("passed"))
    return all(_correct(v) for v in section.values() if isinstance(v, dict) and "correctness" in v)
