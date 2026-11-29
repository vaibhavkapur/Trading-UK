#!/usr/bin/env python3
"""Single-command test runner (uses pytest when installed, otherwise unittest discovery)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
TESTS_DIR = PROJECT_ROOT / "tests"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def main() -> int:
    try:
        import pytest  # type: ignore

        return int(pytest.main(["-v", str(TESTS_DIR)]))
    except ImportError:
        loader = unittest.TestLoader()
        suite = loader.discover(start_dir=str(TESTS_DIR), pattern="test_*.py")
        runner = unittest.TextTestRunner(verbosity=2)
        result = runner.run(suite)
        return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
