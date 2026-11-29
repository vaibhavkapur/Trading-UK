#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

cd "${PROJECT_ROOT}"
if command -v pytest >/dev/null 2>&1; then
    PYTHONPATH="${PROJECT_ROOT}/src" pytest -v tests
else
    PYTHONPATH="${PROJECT_ROOT}/src" python3 -m unittest discover -s tests -p "test_*.py" -v
fi
