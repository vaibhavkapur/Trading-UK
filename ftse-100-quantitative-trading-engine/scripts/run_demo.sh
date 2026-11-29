#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

PYTHONPATH="$ROOT_DIR/src" python3 -m ftse_quant demo \
  --fixtures "$ROOT_DIR/fixtures/synth_ftse100" \
  --config "$ROOT_DIR/configs/default_uk_base.json" \
  --output-dir "$ROOT_DIR/reports"
