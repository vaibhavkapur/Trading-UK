#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

cd "${PROJECT_ROOT}"
PYTHONPATH="${PROJECT_ROOT}/src" python3 -m saxo_engine.cli demo --config configs/sim_config.json "$@"
