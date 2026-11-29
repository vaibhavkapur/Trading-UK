#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

echo "==> Running Rust unit and integration tests..."
cargo test

echo ""
echo "==> Running Python evaluation harness tests..."
python3 -m unittest discover -s tests -p "test_*.py" -v
