#!/usr/bin/env python3
"""Start/stop the throwaway PostgreSQL container used by integration tests.

The container is named, bound to 127.0.0.1 only, holds no data worth keeping
and uses a fixed test-only password. It is never used for anything but tests.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import time

CONTAINER = "ukt-test-postgres"
IMAGE = "postgres:16.6-alpine"
USER = "ukt"
PASSWORD = "ukt-test-only"  # noqa: S105 - throwaway local test container
DATABASE = "ukt"


def docker(*args: str, quiet: bool = False) -> subprocess.CompletedProcess:
    executable = shutil.which("docker")
    if not executable:
        print("docker is not installed; PostgreSQL tests will be skipped")
        raise SystemExit(2)
    return subprocess.run(  # noqa: S603 - fixed argv
        [executable, *args], capture_output=quiet, text=True, check=False
    )


def url(port: int) -> str:
    return f"postgresql+psycopg://{USER}:{PASSWORD}@127.0.0.1:{port}/{DATABASE}"


def stop() -> None:
    # Removes only the named throwaway test container, if it exists.
    docker("container", "rm", "--force", CONTAINER, quiet=True)


def start(port: int) -> int:
    stop()
    started = docker(
        "run", "--detach", "--name", CONTAINER,
        "--env", f"POSTGRES_USER={USER}", "--env", f"POSTGRES_PASSWORD={PASSWORD}",
        "--env", f"POSTGRES_DB={DATABASE}", "--publish", f"127.0.0.1:{port}:5432", IMAGE,
        quiet=True,
    )
    if started.returncode != 0:
        print(started.stderr.strip())
        return 1
    for _ in range(120):
        ready = docker("exec", CONTAINER, "pg_isready", "--username", USER, "--dbname", DATABASE, quiet=True)
        if ready.returncode == 0:
            # pg_isready can succeed during the init restart; confirm with a query.
            probe = docker("exec", CONTAINER, "psql", "--username", USER, "--dbname", DATABASE,
                           "--command", "SELECT 1", quiet=True)
            if probe.returncode == 0:
                print(f"postgres ready: {url(port)}")
                return 0
        time.sleep(0.5)
    print("postgres did not become ready")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["up", "down", "url"])
    parser.add_argument("--port", type=int, default=55471)
    args = parser.parse_args()
    if args.action == "up":
        return start(args.port)
    if args.action == "down":
        stop()
        return 0
    print(url(args.port))
    return 0


if __name__ == "__main__":
    sys.exit(main())
