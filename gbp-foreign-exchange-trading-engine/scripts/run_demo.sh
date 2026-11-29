#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if [ ! -f "fixtures/synth_gbp_fx/executable_candles.csv" ]; then
  python3 scripts/generate_fixtures.py
fi

PYTHONPATH=src python3 -m gbp_fx demo --config configs/default_gbp_fx.json
