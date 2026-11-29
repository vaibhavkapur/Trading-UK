#!/usr/bin/env python3
"""Single-command offline demo runner (works directly from a clean checkout with zero installs)."""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from ibkr_mcp_client.cli import main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(main(["demo", *sys.argv[1:]]))
