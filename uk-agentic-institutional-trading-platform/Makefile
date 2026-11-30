# UK Agentic & Institutional Trading Platform -- developer commands.
# Everything here runs OFFLINE on synthetic fixtures. There is no live target.
#
# The 30 sibling projects are found via TRADING_UK_ROOT, the .trading-uk-root
# pointer written by `make setup`, or the parent directory (the target layout).

SHELL := /bin/bash
.DEFAULT_GOAL := help

PYTHON_BOOTSTRAP ?= python3
VENV := .venv
PY := $(VENV)/bin/python
PIP := $(VENV)/bin/pip
CLI := $(PY) -m uk_trading.cli
TRADING_UK_ROOT ?=
PG_PORT ?= 55471
PG_URL := postgresql+psycopg://ukt:ukt-test-only@127.0.0.1:$(PG_PORT)/ukt
API_PORT ?= 8031
UI_PORT ?= 5173

.PHONY: help setup setup-python setup-siblings setup-node setup-rust setup-frontend test integration-test \
        postgres-up postgres-down demo scenarios eval benchmark report lint typecheck schemas ci up down \
        reset baseline frontend-test e2e egress-check verify

help: ## Show this help
	@grep -E '^[a-zA-Z0-9_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-18s %s\n", $$1, $$2}'

setup: setup-python setup-siblings setup-rust setup-node setup-frontend schemas ## Install locked dependencies and build sibling artefacts (needs network once)
	@echo "setup complete; offline commands no longer need the network"

setup-python:
	@test -d $(VENV) || $(PYTHON_BOOTSTRAP) -m venv $(VENV)
	$(PIP) install --quiet --upgrade pip setuptools wheel
	$(PIP) install --quiet -r backend/requirements.lock
	$(PIP) install --quiet --no-deps --no-build-isolation -e backend

setup-siblings: ## Editable-install the Python siblings and record the Trading-UK root
	$(PY) scripts/install_siblings.py $(TRADING_UK_ROOT)

setup-rust: ## Build the two Rust sibling binaries if missing
	$(PY) scripts/build_sibling_artifacts.py rust

setup-node: ## Install/build the four TypeScript MCP servers if missing
	$(PY) scripts/build_sibling_artifacts.py node

setup-frontend:
	@if [ -f frontend/package.json ]; then cd frontend && npm ci --no-audit --no-fund; fi

schemas: ## Regenerate contracts/schemas from the Python models
	$(PY) scripts/export_schemas.py

test: ## Unit tests and schema drift check (no sibling code, no services)
	$(PY) scripts/export_schemas.py --check
	$(PY) -m pytest tests/unit -m "not postgres and not sibling"

integration-test: postgres-up ## Real sibling integrations + PostgreSQL transaction/concurrency tests
	UKT_TEST_POSTGRES_URL=$(PG_URL) $(PY) -m pytest tests/contract tests/integration tests/scenarios tests/security tests/replay; \
	status=$$?; $(MAKE) --no-print-directory postgres-down; exit $$status

postgres-up: ## Start the pinned throwaway PostgreSQL test container
	$(PY) scripts/test_postgres.py up --port $(PG_PORT)

postgres-down: ## Stop the throwaway PostgreSQL test container
	$(PY) scripts/test_postgres.py down

demo: ## Deterministic CLI research-to-paper golden path
	$(CLI) demo

scenarios: ## All specialised (DEMO-B*) and adversarial (C) scenarios
	$(CLI) scenarios

eval: ## Fixture agent and policy evaluation
	$(CLI) eval

benchmark: ## Reproducible local measurements (machine-specific)
	$(CLI) benchmark

report: ## Integration report from real adapter self-checks, plus the generated inventory
	$(CLI) report
	$(PY) scripts/collect_baseline.py
	$(PY) scripts/render_inventory.py

verify: ## Run every gate and write reports/verification-report.json (add POSTGRES=1 to include PostgreSQL)
	$(PY) scripts/verification_report.py --e2e $(if $(POSTGRES),--postgres-url $(PG_URL),)

baseline: ## Re-run sibling tests/demos and refresh reports/baseline.json
	$(PY) scripts/collect_baseline.py

lint: ## Ruff, compile check, schema drift, type check
	$(VENV)/bin/ruff check backend/src tests scripts benchmarks
	$(PY) -m compileall -q backend/src
	$(PY) scripts/export_schemas.py --check
	$(MAKE) --no-print-directory typecheck
	@if [ -d frontend/node_modules ]; then cd frontend && npm run --silent lint && npm run --silent typecheck; fi

typecheck:
	$(VENV)/bin/mypy --config-file backend/mypy.ini backend/src/uk_trading

frontend-test: ## Terminal component and API-agreement tests
	@if [ -d frontend/node_modules ]; then cd frontend && npm test --silent; else echo "frontend not installed; run make setup"; exit 1; fi

e2e: ## Browser tests against a locally started backend + terminal
	cd frontend && npm run --silent e2e

egress-check: ## Prove the offline runtime cannot reach outside hosts
	$(CLI) egress-check

ci: lint test integration-test frontend-test scenarios eval report ## Complete supported verification gates
	$(PY) scripts/check_release_bundle.py

up: ## Start the local backend and terminal
	$(PY) scripts/dev_up.py start --api-port $(API_PORT) --ui-port $(UI_PORT)

down: ## Stop local services started by `make up`
	$(PY) scripts/dev_up.py stop

reset: ## Delete LOCAL simulation state (requires CONFIRM=delete-local-state)
	$(CLI) reset --confirm "$(CONFIRM)"
