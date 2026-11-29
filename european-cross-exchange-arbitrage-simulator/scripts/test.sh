#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

echo "[1/2] Running Rust unit and integration tests..."
cargo test

echo ""
echo "[2/2] Running Python analytics unit tests..."
python3 -m unittest discover -s tests -p "test_*.py" -v
