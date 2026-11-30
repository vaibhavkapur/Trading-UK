#!/usr/bin/env bash
# One-command offline demo: the research-to-paper golden path on a fresh database.
# Installs the locked environment on first use (needs the network once); the demo
# itself runs offline on synthetic fixtures with no account, key or subscription.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${ROOT_DIR}"

if [ ! -x .venv/bin/python ]; then
  echo "First run: installing the locked environment (make setup)..." >&2
  make --no-print-directory setup
fi

.venv/bin/python -m uk_trading.cli demo "$@"
