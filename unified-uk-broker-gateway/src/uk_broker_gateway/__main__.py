"""Module entry point (`python3 -m uk_broker_gateway`)."""

from __future__ import annotations

import sys

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
