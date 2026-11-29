#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

if command -v pytest >/dev/null 2>&1; then
  PYTHONPATH="${PROJECT_DIR}/src" pytest -v "${PROJECT_DIR}/tests" "$@"
else
  PYTHONPATH="${PROJECT_DIR}/src" python3 -m unittest discover -s "${PROJECT_DIR}/tests" -p "test_*.py" -v
fi
