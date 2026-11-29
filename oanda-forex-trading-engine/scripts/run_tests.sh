#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PYTHONPATH="${ROOT_DIR}/src:${PYTHONPATH:-}"

if command -v pytest >/dev/null 2>&1; then
    pytest -v "${ROOT_DIR}/tests"
else
    python3 -m unittest discover -s "${ROOT_DIR}/tests" -p "test_*.py" -v
fi
