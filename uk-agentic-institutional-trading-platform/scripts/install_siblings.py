#!/usr/bin/env python3
"""Install the Python sibling projects as normal editable packages.

This is how adapters import sibling code: real package installs, no
``sys.path`` manipulation and no copied sources. The siblings declare zero
runtime dependencies, so the install works offline (``--no-deps
--no-build-isolation``). The only files written into a sibling are its
git-ignored ``*.egg-info`` metadata.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    from uk_trading.config import resolve_sibling_root

    sibling_root = resolve_sibling_root(sys.argv[1] if len(sys.argv) > 1 else None)
    (ROOT / ".trading-uk-root").write_text(str(sibling_root) + "\n", encoding="utf-8")
    registry = yaml.safe_load((ROOT / "configs" / "capability-registry.yaml").read_text(encoding="utf-8"))
    failures = []
    for entry in registry["projects"]:
        if entry["language"] != "python":
            continue
        project = sibling_root / entry["dir"]
        command = [
            sys.executable, "-m", "pip", "install", "--quiet", "--no-deps",
            "--no-build-isolation", "--editable", str(project),
        ]
        result = subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603
        status = "ok" if result.returncode == 0 else "FAILED"
        print(f"[{status}] {entry['number']:>2} {entry['dir']}")
        if result.returncode != 0:
            failures.append(entry["dir"])
            print(result.stderr[-1500:])
    if failures:
        print(f"{len(failures)} sibling install(s) failed: {failures}")
        return 1
    print(f"sibling root: {sibling_root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
