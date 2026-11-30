#!/usr/bin/env bash
# One-command test suite: schema drift, unit, sibling contract, integration, scenario,
# security and replay tests, then the terminal's tests when it is installed.
#
#   ./scripts/run_tests.sh              # SQLite profile; PostgreSQL tests are reported as skipped
#   ./scripts/run_tests.sh --postgres   # also starts a throwaway PostgreSQL container for them
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${ROOT_DIR}"

if [ ! -x .venv/bin/python ]; then
  echo "First run: installing the locked environment (make setup)..." >&2
  make --no-print-directory setup
fi

make --no-print-directory test
if [ "${1:-}" = "--postgres" ]; then
  make --no-print-directory integration-test
else
  .venv/bin/python -m pytest tests/contract tests/integration tests/scenarios tests/security tests/replay
fi
if [ -d frontend/node_modules ]; then
  make --no-print-directory frontend-test
fi
