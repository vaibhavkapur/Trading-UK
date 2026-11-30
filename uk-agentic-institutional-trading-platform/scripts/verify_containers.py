#!/usr/bin/env python3
"""Verify the running container stack (``docker compose up -d``) and record the result.

Checks, against the real containers:

* the backend container cannot open outbound connections or resolve external
  names (internal-only network) but can reach PostgreSQL;
* the backend port is not published to the host;
* the API answers through the gateway, on the PostgreSQL profile, in OFFLINE_SIMULATION;
* three scenarios (golden path, MCP adapters, Rust router/simulator) pass inside the container.

Writes ``reports/container-verification.json``. Exit status is non-zero on any failed check.
Usage: ``UI_PORT=8080 python scripts/verify_containers.py``
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
PROBE = r"""
import json, socket
out = {}
for host, port in (("1.1.1.1", 443), ("93.184.216.34", 80), ("8.8.8.8", 53)):
    s = socket.socket(); s.settimeout(4)
    try:
        s.connect((host, port)); out[f"{host}:{port}"] = "REACHED"
    except OSError as exc:
        out[f"{host}:{port}"] = "BLOCKED " + type(exc).__name__
    finally:
        s.close()
try:
    socket.gethostbyname("example.com"); out["dns:example.com"] = "RESOLVED"
except OSError as exc:
    out["dns:example.com"] = "BLOCKED " + type(exc).__name__
s = socket.socket(); s.settimeout(4)
try:
    s.connect(("postgres", 5432)); out["postgres:5432"] = "REACHED"
except OSError as exc:
    out["postgres:5432"] = "BLOCKED " + type(exc).__name__
finally:
    s.close()
print(json.dumps(out))
"""


def compose(*args: str, stdin: str = "") -> subprocess.CompletedProcess:
    docker = shutil.which("docker")
    if not docker:
        raise SystemExit("docker is not installed")
    return subprocess.run([docker, "compose", *args], cwd=str(ROOT), input=stdin or None, capture_output=True,  # noqa: S603
                          text=True, check=False, timeout=900)


def main() -> int:
    port = os.environ.get("UI_PORT", "8080")
    checks: List[Dict[str, Any]] = []

    def check(name: str, passed: bool, observed: Any) -> None:
        checks.append({"name": name, "passed": bool(passed), "observed": observed})
        print(f"[{'ok' if passed else 'FAIL'}] {name}: {str(observed)[:160]}")

    probe = compose("exec", "-T", "backend", "python", "-c", PROBE)
    try:
        egress = json.loads(probe.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        egress = {"error": (probe.stdout + probe.stderr)[-300:]}
    external = {k: v for k, v in egress.items() if not k.startswith("postgres")}
    check("backend container has no outbound route", bool(external) and all(
        str(v).startswith("BLOCKED") for v in external.values()), external)
    check("backend reaches PostgreSQL on the internal network", egress.get("postgres:5432") == "REACHED",
          egress.get("postgres:5432"))
    published = compose("port", "backend", "8031")
    check("backend port is not published to the host", published.returncode != 0 or ":0" in published.stdout
          or not published.stdout.strip(), (published.stdout + published.stderr).strip()[:120])
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/health", timeout=10) as response:  # noqa: S310
            health = json.loads(response.read())
    except OSError as exc:
        health = {"error": str(exc)}
    check("API healthy through the gateway on PostgreSQL in OFFLINE_SIMULATION",
          health.get("mode") == "OFFLINE_SIMULATION" and health.get("database") == "postgresql"
          and health.get("policy_version") is not None,
          {k: health.get(k) for k in ("status", "mode", "database", "policy_version", "error")})
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10) as response:  # noqa: S310
            index = response.status == 200 and "text/html" in response.headers.get("content-type", "")
    except OSError:
        index = False
    check("terminal is served by the gateway", index, index)
    scenarios = compose("exec", "-T", "backend", "python", "-m", "uk_trading.cli", "scenarios", "--only",
                        "DEMO-A,DEMO-B4,DEMO-B8")
    tail = scenarios.stdout.strip().splitlines()[-4:]
    check("golden path, MCP adapters and Rust tools pass inside the container",
          scenarios.returncode == 0 and "3/3 passed" in scenarios.stdout, tail)
    versions = compose("exec", "-T", "backend", "python", "-c",
                       "import sys, subprocess; print(sys.version.split()[0]); "
                       "print(subprocess.run(['node','--version'],capture_output=True,text=True).stdout.strip())")
    report = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "stack": "docker-compose.yml (postgres, backend on internal-only network; gateway publishes one loopback port)",
        "container_runtime": versions.stdout.strip().splitlines(),
        "checks": checks,
        "passed": all(c["passed"] for c in checks),
        "limits": ["verified on one machine with Docker Desktop; base images pinned by tag, not digest",
                   "the image installs backend/requirements.lock, which was resolved on Python 3.9"],
    }
    (ROOT / "reports" / "container-verification.json").write_text(json.dumps(report, indent=2) + "\n",
                                                                   encoding="utf-8")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
