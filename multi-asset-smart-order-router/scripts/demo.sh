#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

echo "==> Building release binary (offline, zero external crates)..."
cargo build --release --quiet

mkdir -p out

echo ""
./target/release/masor-cli demo \
  --config configs/default_router.json \
  --fixtures fixtures \
  --json-out out/demo_report.json

echo ""
python3 scripts/evaluate_baselines.py out/demo_report.json

echo ""
./target/release/masor-cli failure-demo --json-out out/failure_report.json
