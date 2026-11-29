#!/usr/bin/env python3
"""Convenience script to run the offline FIX 4.4 Order Execution Gateway demo."""

from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from fix_gateway.cli import main

if __name__ == "__main__":
    raise SystemExit(main(["demo"]))
