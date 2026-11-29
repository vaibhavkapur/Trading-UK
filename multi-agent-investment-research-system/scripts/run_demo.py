#!/usr/bin/env python3
"""Single-command offline demo runner for Multi-Agent Investment Research System."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from investment_research.cli import main  # noqa: E402


if __name__ == "__main__":
    sys.exit(main(["demo", *sys.argv[1:]]))
