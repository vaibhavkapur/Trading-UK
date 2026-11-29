#!/usr/bin/env python3
"""Single-command offline portfolio demonstration runner (no secrets or external account required)."""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from ib_engine.cli import main


if __name__ == "__main__":
    raise SystemExit(main(["--config", str(ROOT / "configs" / "offline_sim.json"), "demo"]))
