#!/usr/bin/env python3
"""Regenerate deterministic synthetic FTSE-like fixtures in fixtures/synth_ftse100."""

from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from ftse_quant.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(
        main(
            [
                "generate-fixtures",
                "--seed",
                "42",
                "--output",
                str(ROOT / "fixtures/synth_ftse100"),
            ]
        )
    )
