#!/usr/bin/env python3
"""Deterministically generate synthetic GBP FX fixtures (seed=42)."""
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from gbp_fx.data.synthetic import generate_synthetic_fx_fixtures


def main() -> int:
    out_dir = ROOT / "fixtures" / "synth_gbp_fx"
    meta = generate_synthetic_fx_fixtures(out_dir, seed=42)
    print(
        f"Generated synthetic FX fixtures in {out_dir}: "
        f"hash={meta['dataset_hash']}, exec_rows={meta['executable_rows']}, "
        f"missing_rows={meta['missing_rows']}, ref_rows={meta['reference_rows']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
