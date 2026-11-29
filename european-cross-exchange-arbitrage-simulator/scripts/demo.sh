#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

echo "[1/4] Building release binary (offline, zero external crates)..."
cargo build --release --quiet

OUT_DIR="${OUT_DIR:-$ROOT_DIR/target/demo_artifacts}"
mkdir -p "$OUT_DIR"

echo ""
echo "[2/4] Running offline two-venue replay demo (XLON GBX vs XAMS EUR)..."
./target/release/eu-arb-sim demo \
  --config configs/default_sim.json \
  --fixture fixtures/xlon_xams_dual_listing.ndjson \
  --out-json "$OUT_DIR/demo_report.json"

echo ""
echo "[3/4] Running latency sensitivity sweep (0 us -> 5000 us)..."
./target/release/eu-arb-sim sweep \
  --config configs/default_sim.json \
  --fixture fixtures/xlon_xams_dual_listing.ndjson \
  --latencies-us 0,50,150,350,750,1500,3000,5000 \
  --out-json "$OUT_DIR/sweep_report.json"

echo ""
echo "[4/4] Running Python analytics summary..."
python3 scripts/analyze_sweep.py "$OUT_DIR/sweep_report.json" --out-json "$OUT_DIR/analytics_summary.json"
