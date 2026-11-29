# Runbook — Operations, Verification & Failure/Recovery Scenario

## 1. Quick Commands

All commands run offline from a clean checkout with no credentials or paid market data:

```bash
# Validate synthetic fixtures & provenance manifest
python3 scripts/generate_fixtures.py

# Run unit, integration, and replay test suite
bash scripts/run_tests.sh

# Run offline copper forward spread replay & stress demo
bash scripts/run_demo.sh

# Run demo and export structured JSON report + SQLite/DuckDB database
bash scripts/run_demo.sh --output-json /tmp/lme_demo_report.json --db /tmp/lme_demo.db
```

## 2. Documented Failure & Recovery Scenario

The default replay (`fixtures/copper_spread_replay.json`) walks through a realistic partial-fill legging failure, duplicate-retry safeguard, holiday prompt rejection, and recovery hedge:

1. **Initial state (`evt-001`, `evt-002`):** Market opens in contango (`CU_SYN` Cash `9400.00`, 3M `9527.00`, spread `+127.00 USD/t`). Book establishes `+8 lots` (`200t`) outright long `CU_SYN` on `2026-09-15`.
2. **Failure — Partial spread legging (`evt-003`):** Operator submits a 10-lot `CU_SYN` `BORROW` calendar spread (Buy `2026-06-17` Cash / Sell `2026-09-15` 3M) with far limit `9525.00`. Because top-of-book bid depth on `2026-09-15` only offers 4 lots at `9525.00`, the near leg fills `10/10` lots while the far leg fills `4/10` lots.
   - **System response:** Ledger records separate maturity exposures (`+10` on Cash, net `+4` on 3M after partial close of the prior `+8`) and emits `ALT-00001` (`PARTIAL_SPREAD_LEG_IMBALANCE`, `corr=corr-demo-002`) flagging `6 unhedged NEAR lots (150t)`.
3. **Failure — Ambiguous retry (`evt-004`):** Upstream client retries the exact `client_order_id="ord-cu-spread-1"` 30 seconds later after an ambiguous timeout.
   - **System response:** `PreTradeController` reconciles `ord-cu-spread-1` against `ORD-00002` (`PARTIALLY_FILLED`), blocks double-execution (`DUPLICATE_RECONCILED`), and raises `ALT-00002`.
4. **Failure — Invalid prompt date (`evt-005`):** An order targets `2026-08-31` (London Summer Bank Holiday).
   - **System response:** Rejected pre-trade (`INVALID_PROMPT_DATE`, `ALT-00003`) before touching the order book or ledger.
5. **Regime shift & recovery hedge (`evt-007`, `evt-008`, `evt-009`):** Market flips into backwardation (`CU_SYN` 3M–Cash spread `-266.50 USD/t`). Operator submits a fresh, explicitly correlated recovery hedge (`ord-cu-recovery-hedge`, `corr-demo-005`) selling `6 lots` on `2026-09-15` to restore target curve exposure, followed by end-of-day carry accrual (`evt-009`) and full cash reconciliation (`diff=$0.00`).

## 3. Troubleshooting Controls

| Alert Code | Meaning | Action |
|---|---|---|
| `PARTIAL_SPREAD_LEG_IMBALANCE` | Spread legs filled unevenly across prompt dates | Inspect open maturity buckets; submit a new correlated hedge order for the residual unhedged leg rather than retrying the original spread ID. |
| `DUPLICATE_ORDER_RECONCILED` | Duplicate `client_order_id` detected | Check prior order status in audit log/SQL store before issuing any follow-up order with a fresh `client_order_id`. |
| `STALE_MARKET_DATA` | Snapshot age exceeded `max_market_data_age_seconds` | Refresh market snapshot before allowing execution. |
| `INVALID_PROMPT_DATE` | Weekend, bank holiday, < Cash T+2, or non-prompt rule date | Select a valid daily (≤3M), weekly Wednesday (3M–6M), or 3rd-Wednesday (6M–15M) prompt date. |
| `PROMPT_NET_LIMIT_EXCEEDED` / `PROMPT_CONCENTRATION_LIMIT_EXCEEDED` | Pre-trade exposure limit breached | Reduce order size or diversify exposure across valid prompt dates. |
| `MARGIN_UTILIZATION_BREACH` | Initial margin exceeds `max_margin_utilization_ratio` of net equity | Reduce outright exposure, increase calendar-spread offsets, or inject collateral in scenario config. |
