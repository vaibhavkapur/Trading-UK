#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

export PYTHONPATH="${PROJECT_ROOT}/src${PYTHONPATH:+:${PYTHONPATH}}"
if command -v pytest >/dev/null 2>&1; then
  pytest "${PROJECT_ROOT}/tests" -v
else
  python3 -m unittest discover -s "${PROJECT_ROOT}/tests" -p "test_*.py" -v
fi
