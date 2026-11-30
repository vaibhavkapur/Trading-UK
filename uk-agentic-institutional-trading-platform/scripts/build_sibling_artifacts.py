#!/usr/bin/env python3
"""Build the non-Python sibling artefacts the adapters need, if missing.

* rust: ``cargo build --release --locked`` for the two Rust CLIs;
* node: ``npm ci`` + ``npm run build`` for the four TypeScript MCP servers.

Only git-ignored output (``target/``, ``node_modules/``, ``dist/``) is written
into the sibling trees. Network access may be needed the first time.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import List

from uk_trading.config import resolve_sibling_root

RUST = {
    "european-cross-exchange-arbitrage-simulator": "target/release/eu-arb-sim",
    "multi-asset-smart-order-router": "target/release/masor-cli",
}
NODE = ["trading-212-mcp-server", "ig-mcp-server", "saxo-mcp-server", "oanda-mcp-server"]


def run(command: List[str], cwd: Path) -> int:
    print(f"$ {' '.join(command)}  (in {cwd.name})")
    return subprocess.run(command, cwd=str(cwd), check=False).returncode  # noqa: S603 - fixed argv


def build_rust(root: Path) -> int:
    cargo = shutil.which("cargo")
    failures = 0
    for project, binary in RUST.items():
        if (root / project / binary).is_file():
            print(f"[ok] {project}: {binary} present")
            continue
        if not cargo:
            print(f"[missing] {project}: cargo not found; install Rust to build {binary}")
            failures += 1
            continue
        failures += 1 if run([cargo, "build", "--release", "--locked"], root / project) else 0
    return failures


def node_entry(project: Path) -> Path:
    main = json.loads((project / "package.json").read_text(encoding="utf-8")).get("main", "dist/index.js")
    return project / main


def build_node(root: Path) -> int:
    npm = shutil.which("npm")
    failures = 0
    for name in NODE:
        project = root / name
        if node_entry(project).is_file() and (project / "node_modules").is_dir():
            print(f"[ok] {name}: built entry present")
            continue
        if not npm:
            print(f"[missing] {name}: npm not found")
            failures += 1
            continue
        if not (project / "node_modules").is_dir() and run([npm, "ci", "--no-audit", "--no-fund"], project):
            failures += 1
            continue
        failures += 1 if run([npm, "run", "build"], project) else 0
    return failures


def main() -> int:
    kinds = sys.argv[1:] or ["rust", "node"]
    root = resolve_sibling_root()
    failures = 0
    if "rust" in kinds:
        failures += build_rust(root)
    if "node" in kinds:
        failures += build_node(root)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
