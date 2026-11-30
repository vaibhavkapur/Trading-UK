#!/usr/bin/env python3
"""Start/stop the local backend and web terminal (``make up`` / ``make down``).

Both processes bind to 127.0.0.1 only. PID files and logs live under ``var/``.
``stop`` only signals processes this script started and that still look like
the backend or the terminal dev server.
"""

from __future__ import annotations

import argparse
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import List, Optional

ROOT = Path(__file__).resolve().parents[1]
VAR = ROOT / "var"
# Markers that must appear in the recorded process's command line before it is signalled. The terminal is
# started through npm, so the recorded process is `npm run dev ...` and Vite is its child in the same group.
SERVICES = {"backend": ("uk_trading.api.main",), "frontend": ("run dev", "vite")}


def pid_file(name: str) -> Path:
    return VAR / f"{name}.pid"


def command_of(pid: int) -> str:
    ps = shutil.which("ps")
    if not ps:
        return ""
    out = subprocess.run([ps, "-p", str(pid), "-o", "command="], capture_output=True, text=True,  # noqa: S603
                         check=False)
    return out.stdout.strip()


def running(name: str) -> Optional[int]:
    path = pid_file(name)
    if not path.is_file():
        return None
    try:
        pid = int(path.read_text(encoding="utf-8").strip())
    except ValueError:
        return None
    command = command_of(pid)
    return pid if any(marker in command for marker in SERVICES[name]) else None


def spawn(name: str, argv: List[str], cwd: Path, env: dict) -> int:
    VAR.mkdir(exist_ok=True)
    log = (VAR / f"{name}.log").open("ab")
    proc = subprocess.Popen(argv, cwd=str(cwd), env=env, stdout=log, stderr=subprocess.STDOUT,  # noqa: S603
                            start_new_session=True)
    pid_file(name).write_text(str(proc.pid), encoding="utf-8")
    return proc.pid


def wait_http(url: str, seconds: float = 60.0) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as response:  # noqa: S310 - fixed loopback URL
                if response.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            time.sleep(0.5)
    return False


def start(api_port: int, ui_port: int) -> int:
    env = dict(os.environ, UKT_MODE="OFFLINE_SIMULATION")
    if running("backend"):
        print("backend already running")
    else:
        spawn("backend", [sys.executable, "-m", "uvicorn", "uk_trading.api.main:app", "--host", "127.0.0.1",
                          "--port", str(api_port)], ROOT, env)
    if not wait_http(f"http://127.0.0.1:{api_port}/v1/health"):
        print(f"backend did not become healthy; see {VAR / 'backend.log'}")
        return 1
    print(f"backend   http://127.0.0.1:{api_port}  (OpenAPI at /docs)  log: var/backend.log")
    frontend = ROOT / "frontend"
    npm = shutil.which("npm")
    if not (frontend / "node_modules").is_dir() or not npm:
        print("terminal not installed (run `make setup`); backend only")
        return 0
    if running("frontend"):
        print("terminal already running")
    else:
        spawn("frontend", [npm, "run", "dev", "--", "--host", "127.0.0.1", "--port", str(ui_port), "--strictPort"],
              frontend, dict(env, VITE_API_TARGET=f"http://127.0.0.1:{api_port}"))
    if not wait_http(f"http://127.0.0.1:{ui_port}/", seconds=45):
        print(f"terminal did not start; see {VAR / 'frontend.log'}")
        return 1
    print(f"terminal  http://127.0.0.1:{ui_port}  log: var/frontend.log")
    print("OFFLINE SIMULATION: synthetic data only. Stop with `make down`.")
    return 0


def stop() -> int:
    for name in SERVICES:
        pid = running(name)
        if pid is None:
            print(f"{name}: not running")
        else:
            try:
                os.killpg(os.getpgid(pid), signal.SIGTERM)
                print(f"{name}: stopped (pid {pid})")
            except (ProcessLookupError, PermissionError) as exc:
                print(f"{name}: could not stop pid {pid}: {exc}")
        path = pid_file(name)
        if path.is_file():
            path.unlink()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["start", "stop", "status"])
    parser.add_argument("--api-port", type=int, default=8031)
    parser.add_argument("--ui-port", type=int, default=5173)
    args = parser.parse_args()
    if args.action == "start":
        return start(args.api_port, args.ui_port)
    if args.action == "stop":
        return stop()
    for name in SERVICES:
        print(f"{name}: {'running pid ' + str(running(name)) if running(name) else 'not running'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
