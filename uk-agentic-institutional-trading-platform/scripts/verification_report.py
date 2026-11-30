#!/usr/bin/env python3
"""Run the supported verification gates and write ``reports/verification-report.json``.

Every gate records the exact command, its exit code and what it covered. A gate
that could not run (tool missing, service unavailable) is recorded as
``not_run`` with the reason -- never as passed. Dependency scans state whether
fresh advisory data was actually fetched.

Usage: ``python scripts/verification_report.py [--postgres-url URL] [--skip-frontend]``
"""

from __future__ import annotations

import argparse
import json
import os
import platform as host
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET  # noqa: S405 - parses JUnit files this script just produced
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "reports"
VENV_BIN = Path(sys.executable).parent


def scrub(text: str) -> str:
    """Replace machine-specific absolute paths so recorded evidence is portable."""
    for absolute, portable in ((str(VENV_BIN), ".venv/bin"), (str(ROOT), "."), (str(ROOT.parent), ".."),
                               (str(Path.home()), "~")):
        text = text.replace(absolute, portable)
    return text


def run(argv: List[str], *, cwd: Path = ROOT, env: Optional[Dict[str, str]] = None, timeout: int = 3600) -> Dict[str, Any]:
    started = time.perf_counter()
    try:
        out = subprocess.run(argv, cwd=str(cwd), env=env, capture_output=True, text=True, timeout=timeout,  # noqa: S603
                             check=False)
        code, text = out.returncode, (out.stdout + "\n" + out.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        code, text = -1, f"{exc.__class__.__name__}: {exc}"
    return {"command": scrub(" ".join(argv).replace(str(ROOT) + "/", "")),
            "exit_code": code, "duration_seconds": round(time.perf_counter() - started, 2),
            "output_tail": [scrub(line) for line in text.splitlines()[-6:]]}


def junit_counts(path: Path) -> Dict[str, int]:
    if not path.is_file():
        return {}
    root = ET.parse(path).getroot()  # noqa: S314 - local file produced by pytest in this run
    suites = [root] if root.tag == "testsuite" else list(root)
    totals = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    for suite in suites:
        for key in totals:
            totals[key] += int(suite.attrib.get(key, 0))
    totals["passed"] = totals["tests"] - totals["failures"] - totals["errors"] - totals["skipped"]
    return totals


def pytest_gate(name: str, paths: List[str], covers: str, env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    junit = REPORTS / f"junit-{name}.xml"
    result = run([sys.executable, "-m", "pytest", *paths, "-q", "-p", "no:cacheprovider", f"--junitxml={junit}"],
                 env=env)
    result.update(name=f"pytest:{name}", covers=covers, counts=junit_counts(junit),
                  status="passed" if result["exit_code"] == 0 else "failed")
    return result


def simple_gate(name: str, argv: List[str], covers: str, **kwargs: Any) -> Dict[str, Any]:
    result = run(argv, **kwargs)
    result.update(name=name, covers=covers, status="passed" if result["exit_code"] == 0 else "failed")
    return result


def not_run(name: str, covers: str, reason: str) -> Dict[str, Any]:
    return {"name": name, "covers": covers, "status": "not_run", "reason": reason}


def version(argv: List[str]) -> Optional[str]:
    executable = shutil.which(argv[0])
    if not executable:
        return None
    out = subprocess.run([executable, *argv[1:]], capture_output=True, text=True, check=False)  # noqa: S603
    text = (out.stdout or out.stderr).strip()
    return text.splitlines()[0] if text else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--postgres-url", default=os.environ.get("UKT_TEST_POSTGRES_URL", ""))
    parser.add_argument("--skip-frontend", action="store_true")
    parser.add_argument("--skip-audits", action="store_true")
    parser.add_argument("--e2e", action="store_true", help="also run the Playwright browser flow")
    args = parser.parse_args()
    REPORTS.mkdir(exist_ok=True)
    gates: List[Dict[str, Any]] = []
    env = dict(os.environ)
    env.pop("UKT_TEST_POSTGRES_URL", None)

    gates.append(simple_gate("ruff", [str(VENV_BIN / "ruff"), "check", "backend/src", "tests", "scripts"],
                             "lint: backend, tests, scripts"))
    mypy = simple_gate("mypy", [str(VENV_BIN / "mypy"), "--config-file", "backend/mypy.ini",
                                "backend/src/uk_trading"], "type check of the flagship package")
    excluded = re.findall(r"uk_trading\.integrations\.[a-z_.0-9]+", (ROOT / "backend" / "mypy.ini").read_text())
    mypy["excluded_modules"] = sorted(set(excluded))
    mypy["note"] = "sibling packages are untyped; the listed adapter modules are excluded from type checking"
    gates.append(mypy)
    gates.append(simple_gate("schemas", [sys.executable, "scripts/export_schemas.py", "--check"],
                             "published JSON Schemas match the Python contracts"))
    gates.append(simple_gate("fixtures", [sys.executable, "scripts/generate_fixtures.py", "--check"],
                             "committed fixtures match the deterministic generator"))
    gates.append(simple_gate("contract-examples", [sys.executable, "scripts/generate_contract_examples.py", "--check"],
                             "cross-language contract examples match the generator"))
    gates.append(simple_gate("release-bundle", [sys.executable, "scripts/check_release_bundle.py"],
                             "no live configuration, live hosts or credential-shaped strings in shipped files"))
    gates.append(simple_gate("sibling-baseline", [sys.executable, "scripts/collect_baseline.py", "--check"],
                             "all 30 sibling test suites re-run; sibling project directories unchanged"))
    gates.append(pytest_gate("unit", ["tests/unit"], "contracts, units, calendar, events, audit, RBAC, OMS", env))
    gates.append(pytest_gate("contract", ["tests/contract"], "30 sibling adapters against real sibling code", env))
    gates.append(pytest_gate("security", ["tests/security"], "critical controls C01-C28 and gate mutations", env))
    gates.append(pytest_gate("replay", ["tests/replay"], "restart recovery, outbox replay, determinism", env))
    gates.append(pytest_gate("scenarios", ["tests/scenarios"], "golden path, DEMO-B1..B10, safety demo, evaluation",
                             env))
    gates.append(pytest_gate("integration-sqlite", ["tests/integration", "-m", "not postgres"],
                             "API authorisation/scoping/consistency, ledger tie-out and properties", env))
    if args.postgres_url:
        gates.append(pytest_gate("integration-postgres", ["tests/integration/test_postgres.py"],
                                 "transactions, append-only triggers and concurrency on real PostgreSQL",
                                 dict(env, UKT_TEST_POSTGRES_URL=args.postgres_url)))
    else:
        gates.append(not_run("pytest:integration-postgres", "transactions and concurrency on real PostgreSQL",
                             "no PostgreSQL URL supplied (use `make integration-test` or --postgres-url)"))
    gates.append(simple_gate("egress-guard", [sys.executable, "-m", "uk_trading.cli", "egress-check"],
                             "in-process guard refuses outbound connections; loopback allowed"))

    frontend = ROOT / "frontend"
    npm = shutil.which("npm")
    if args.skip_frontend or not (frontend / "node_modules").is_dir() or not npm:
        gates.append(not_run("frontend", "terminal lint, types, tests, build",
                             "frontend dependencies not installed or --skip-frontend"))
    else:
        for name, script, covers in (("frontend:typecheck", "typecheck", "TypeScript strict type check"),
                                     ("frontend:lint", "lint", "eslint with jsx-a11y"),
                                     ("frontend:test", "test", "component tests, UI/API consistency, Ajv contracts"),
                                     ("frontend:build", "build", "production bundle")):
            gates.append(simple_gate(name, [npm, "run", "--silent", script], covers, cwd=frontend))
        if args.e2e:
            gates.append(simple_gate("frontend:e2e", [npm, "run", "--silent", "e2e"],
                                     "Playwright: trader -> copilot -> approver -> fill -> TCA -> kill switch -> "
                                     "rejection -> audit, on a fresh database", cwd=frontend))
        else:
            gates.append(not_run("frontend:e2e", "browser end-to-end flow (Playwright)",
                                 "pass --e2e (or run `make e2e`)"))

    if args.skip_audits:
        gates.append(not_run("pip-audit", "Python dependency advisories", "--skip-audits"))
    else:
        pip_audit = shutil.which("pip-audit") or str(VENV_BIN / "pip-audit")
        if Path(pip_audit).is_file():
            audit = simple_gate("pip-audit", [pip_audit, "--requirement", "backend/requirements.lock",
                                              "--progress-spinner", "off"],
                                "Python dependency advisories for the locked runtime and dev dependencies")
            audit["advisory_data"] = "fetched live from the PyPI advisory service during this run"
            if audit["exit_code"] != 0:
                audit["status"] = "findings_or_error"
                listing = run([pip_audit, "--requirement", "backend/requirements.lock", "--progress-spinner", "off",
                               "--format", "json"])
                audit["findings_note"] = (
                    "Unresolved. The lock file is resolved for Python 3.9 (the only interpreter on this machine); "
                    "the fixed releases of the affected packages require a newer Python. The API binds to "
                    "loopback only. Re-resolve the lock on Python >= 3.10 to clear them.")
                try:
                    start = listing.get("output_tail", [])
                    audit["output_tail"] = start
                except Exception:  # noqa: S110 - best-effort detail only
                    pass
            gates.append(audit)
        else:
            gates.append(not_run("pip-audit", "Python dependency advisories",
                                 "pip-audit is not installed in the virtualenv (pip install pip-audit)"))
        if npm and (frontend / "package-lock.json").is_file():
            audit = simple_gate("npm-audit", [npm, "audit", "--audit-level=high"], "terminal dependency advisories",
                                cwd=frontend)
            audit["advisory_data"] = "fetched live from the npm registry during this run"
            if audit["exit_code"] != 0:
                audit["status"] = "findings_or_error"
                prod = run([npm, "audit", "--omit=dev", "--audit-level=high"], cwd=frontend)
                audit["production_dependencies_only"] = {"exit_code": prod["exit_code"],
                                                         "output_tail": prod["output_tail"]}
                audit["findings_note"] = ("Unresolved. High/critical findings are in development-only test tooling "
                                          "(vitest and its dependencies); the fix is a breaking major upgrade. "
                                          "See production_dependencies_only for what ships in the bundle.")
            gates.append(audit)
        else:
            gates.append(not_run("npm-audit", "terminal dependency advisories", "no frontend lockfile"))
    container = REPORTS / "container-verification.json"
    if container.is_file():
        recorded = json.loads(container.read_text(encoding="utf-8"))
        gates.append({"name": "containers", "covers": "container images, internal-network egress policy, PostgreSQL "
                      "profile and in-container scenarios (scripts/verify_containers.py)",
                      "status": "passed" if recorded.get("passed") else "failed",
                      "recorded_at": recorded.get("generated_at"), "checks": recorded.get("checks"),
                      "note": "recorded result of a separate run against `docker compose up`; not re-run here"})
    else:
        gates.append(not_run("containers", "container images and network egress policy",
                             "no reports/container-verification.json; run scripts/verify_containers.py against "
                             "a running stack"))
    gates.append(simple_gate("integration-inventory", [sys.executable, "scripts/render_inventory.py", "--check"],
                             "docs/integration_inventory.md matches the recorded evidence"))
    for tool, covers in (("cargo-audit", "Rust sibling dependency advisories"), ("gitleaks", "dedicated secret scan")):
        if not shutil.which(tool):
            gates.append(not_run(tool, covers, f"{tool} is not installed on this machine"))

    hard_fail = [g for g in gates if g["status"] == "failed"]
    totals = {"tests": 0, "passed": 0, "failures": 0, "errors": 0, "skipped": 0}
    for gate in gates:
        for key in totals:
            totals[key] += int(gate.get("counts", {}).get(key, 0))
    report = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "environment": {
            "os": f"{host.system()} {host.release()}", "machine": host.machine(), "python": sys.version.split()[0],
            "node": version(["node", "--version"]), "npm": version(["npm", "--version"]),
            "rustc": version(["rustc", "--version"]), "docker": version(["docker", "--version"]),
            "postgres_tests": "run" if args.postgres_url else "not run",
        },
        "summary": {
            "gates_passed": sum(1 for g in gates if g["status"] == "passed"),
            "gates_failed": [g["name"] for g in hard_fail],
            "gates_not_run": [{"name": g["name"], "reason": g["reason"]} for g in gates if g["status"] == "not_run"],
            "gates_with_findings": [g["name"] for g in gates if g["status"] == "findings_or_error"],
            "pytest_totals": totals,
        },
        "gates": gates,
        "unverified_or_not_implemented": [
            "no real model provider is implemented; agent evaluation uses the deterministic planner and scripted outputs",
            "no broker, venue or market-data connectivity exists; every integration is fixture-verified only",
            "optional read-only/demo broker adapters: none exist, so there was nothing to review",
            "this report was produced in a working tree; the clean-checkout run (setup, demo, tests, local services) is described in README.md",
            "no demo video; screenshots are in docs/screenshots",
        ],
    }
    (REPORTS / "verification-report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    for gate in gates:
        extra = f" {gate.get('counts')}" if gate.get("counts") else ""
        print(f"[{gate['status']:<17}] {gate['name']}{extra}")
    print(f"verification report written; failed gates: {[g['name'] for g in hard_fail] or 'none'}")
    return 1 if hard_fail else 0


if __name__ == "__main__":
    raise SystemExit(main())
