#!/usr/bin/env python3
"""Regenerate deterministic synthetic FTSE 250 fixtures."""

from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ftse250_statarb.data.synthetic import (  # noqa: E402
    generate_synthetic_ftse250_dataset,
    write_fixture_bundle,
)


def main() -> None:
    out_dir = ROOT / "fixtures" / "ftse250_synthetic_v1"
    bundle = generate_synthetic_ftse250_dataset(seed=20250250, num_days=420)
    checksums = write_fixture_bundle(bundle, out_dir)
    print(f"Wrote synthetic fixtures to {out_dir}")
    print(f"  Instruments      : {len(bundle.instruments)}")
    print(f"  Market bars      : {len(bundle.bars)}")
    print(f"  Borrow quotes    : {len(bundle.borrow_quotes)}")
    print(f"  Corporate actions: {len(bundle.corporate_actions)}")
    print(f"  Regime break date: {bundle.regime_break_date.isoformat()}")
    print(f"  Partial fill date: {bundle.partial_fill_stress_date.isoformat()}")
    for fname, digest in sorted(checksums.items()):
        print(f"  sha256 {fname}: {digest[:16]}...")


if __name__ == "__main__":
    main()
