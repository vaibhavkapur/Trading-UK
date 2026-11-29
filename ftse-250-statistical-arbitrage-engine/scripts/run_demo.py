#!/usr/bin/env python3
"""One-command offline portfolio demonstration for FTSE 250 Statistical Arbitrage Engine."""

from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ftse250_statarb.cli import main  # noqa: E402


if __name__ == "__main__":
    default_cfg = ROOT / "configs" / "default.json"
    extra_args = sys.argv[1:]
    if not extra_args:
        extra_args = ["--config", str(default_cfg), "demo"]
    sys.exit(main(extra_args))
