#!/usr/bin/env python3
"""Run the offline OANDA Forex Trading Engine portfolio & disconnect/recovery demo."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from oanda_engine.replay import format_demo_summary, run_portfolio_demo  # noqa: E402


def main() -> int:
    emit_json = "--json" in sys.argv[1:]
    out_path = None
    if "--out" in sys.argv[1:]:
        idx = sys.argv.index("--out")
        if idx + 1 < len(sys.argv):
            out_path = Path(sys.argv[idx + 1])

    report = asyncio.run(run_portfolio_demo(base_dir=ROOT, write_report_path=out_path))
    if emit_json:
        print(json.dumps(report, indent=2))
    else:
        print(format_demo_summary(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
