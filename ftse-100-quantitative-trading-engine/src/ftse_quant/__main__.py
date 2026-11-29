"""Allow running the package via ``python3 -m ftse_quant``."""

from __future__ import annotations

import sys

from ftse_quant.cli import main

if __name__ == "__main__":
    sys.exit(main())
