#!/usr/bin/env python3
"""One-command test runner (uses pytest if available, else Python stdlib unittest)."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def main() -> int:
    try:
        import pytest  # type: ignore

        return int(pytest.main([str(ROOT / "tests"), "-v"]))
    except ImportError:
        loader = unittest.TestLoader()
        suite = loader.discover(start_dir=str(ROOT / "tests"), pattern="test_*.py")
        runner = unittest.TextTestRunner(verbosity=2)
        result = runner.run(suite)
        return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
