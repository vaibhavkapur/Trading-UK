#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if command -v pytest >/dev/null 2>&1; then
  PYTHONPATH="$ROOT_DIR/src" pytest -v
else
  PYTHONPATH="$ROOT_DIR/src" python3 -m unittest discover -s tests -v
fi
