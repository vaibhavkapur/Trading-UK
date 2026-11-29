#!/usr/bin/env python3
"""Single-command offline portfolio demonstration for the Unified UK Broker Gateway."""

from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from uk_broker_gateway.demo import run_portfolio_demo  # noqa: E402


if __name__ == "__main__":
    run_portfolio_demo(ROOT / "configs" / "offline_gateway.json")
