# Operational Runbook & Failure/Recovery Procedures

## 1. Local Setup & Verification

No paid data subscription, brokerage credentials, or external packages are required.

```bash
# Run unit, anti-lookahead, accounting reconciliation, and integration tests
./scripts/run_tests.sh

# Run full offline synthetic demo (benchmarks, walk-forward, cost sensitivity, recovery demo)
./scripts/run_demo.sh

# Regenerate deterministic synthetic fixtures (seed=42)
python3 scripts/generate_fixtures.py
```

## 2. Configuration & Secret Handling

- Default operating mode is `offline_simulation` (configured in `configs/default_uk_base.json`).
- Never place API keys, tokens, or brokerage credentials inside `configs/`, Git history, or logs.
- `ftse_quant.config.redact_mapping()` recursively masks keys containing `secret`, `token`, `password`, `api_key`, `credential`, or `private_key` before writing experiment manifests.

## 3. Documented Failure & Recovery Scenarios

### Scenario A — Stale Market Data Detected Before Execution

- **Failure trigger:** A constituent's latest market bar is older than `risk_controls.max_stale_calendar_days` (default `5` calendar days), e.g., due to a delisting (`SYN_CARL`), trading halt, or upstream feed outage.
- **Control response:** `RiskControlEngine.validate_freshness()` emits a `STALE_DATA_GUARD` `ControlViolation` and blocks order generation/execution for the affected ticker while recording the violation in `SimulationOutput.violations`.
- **Recovery procedure:**
  1. Inspect `manifest.json` and the violation log using the run's `correlation_id`.
  2. Verify whether the security was halted, delisted, or missing from the vendor feed.
  3. Refresh and validate the fixture/store via `validate_dataset()`, confirm a new `dataset_hash`, and re-run from the last clean checkpoint.

### Scenario B — Transport Timeout & Ambiguous Order Retry

- **Failure trigger:** An order (`client_order_id`, linked to `correlation_id`) is submitted to an execution adapter, and the network/transport times out before an acknowledgement returns. The local engine cannot know whether the venue accepted and filled the order.
- **Control response:**
  1. `ExecutionReconciler.mark_ambiguous(client_order_id)` transitions the order to `AMBIGUOUS_PENDING_RECON`.
  2. Any blind retry via `register_submission(order)` is **blocked** (`AMBIGUOUS_PENDING_RECON`), preventing accidental double fills and double SDRT exposure.
- **Recovery procedure:**
  1. Query the execution venue's authoritative fill ledger for `client_order_id`.
  2. Invoke `ExecutionReconciler.reconcile_before_retry(order, venue_fills)`:
     - **If fill is found at venue:** Local ledger records the fill, returns `OrderStatus.DUPLICATE_SKIPPED` with `allow_retry=False`, and updates position/cash state cleanly.
     - **If confirmed absent at venue:** Transitions order back to `PENDING` with `allow_retry=True`, authorizing a single deterministic retry.
  3. Re-verify `EventFillSimulator.reconcile_accounting()` (`discrepancy_gbp == 0.00`).

### Scenario C — Pre-Trade Risk Limit Rejection

- **Failure trigger:** Proposed orders breach `NO_SHORTING_LIMIT`, `MAX_ORDER_NOTIONAL`, `MAX_POSITION_WEIGHT`, or `MAX_DAILY_TURNOVER`.
- **Control response:** `RiskControlEngine.validate_orders()` rejects the violating order(s) with structured `ControlViolation` entries while permitting mandatory `DELISTING_LIQUIDATION` and `INDEX_REMOVAL` exits.
- **Recovery procedure:** Review portfolio concentration parameters (`max_single_weight`, `max_sector_weight`, `top_n`) and turnover limits in `configs/`, adjust configuration version, and re-run with a new `config_hash`.
