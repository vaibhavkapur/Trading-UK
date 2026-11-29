# Operational Runbook — GBP Foreign Exchange Trading Engine

## 1. Local Offline Setup & Verification

No virtual environment, network access, or external secrets are required for the offline core engine (Python 3.9+ stdlib only).

```bash
# 1. Run full unit, replay, control, and integration test suite
./scripts/run_tests.sh

# 2. Run the full offline synthetic demo (replays, walk-forward, sensitivity, controls & report bundle)
./scripts/run_demo.sh

# 3. Regenerate deterministic synthetic fixtures (seed=42)
python3 scripts/generate_fixtures.py
```

### Targeted CLI Commands

```bash
# Single strategy backtest with custom config regime
PYTHONPATH=src python3 -m gbp_fx backtest --config configs/tight_institutional_fx.json --strategy trend_following

# Out-of-sample walk-forward evaluation
PYTHONPATH=src python3 -m gbp_fx walk-forward --config configs/default_gbp_fx.json --strategy hybrid_regime --folds 4

# Spread, slippage & financing sensitivity sweep
PYTHONPATH=src python3 -m gbp_fx sensitivity --config configs/default_gbp_fx.json --strategy hybrid_regime

# Read-only local HTTP API (/health, /summary, /exposure)
PYTHONPATH=src python3 -m gbp_fx api --config configs/default_gbp_fx.json --port 8088
```

---

## 2. Optional Permitted Reference Data Import

To load a permitted Bank of England daily spot fixing CSV for offline comparison/auditing (never execution):

```python
from pathlib import Path
from gbp_fx.data.store import FXQuoteStore
from gbp_fx.data.synthetic import load_boe_reference_csv

rates = load_boe_reference_csv(Path("path/to/boe_gbpusd.csv"), pair="GBP/USD")
store = FXQuoteStore()
store.insert_reference_rates(rates)  # Always tagged QuoteType.REFERENCE
```

---

## 3. Optional OANDA Practice Adapter (Strictly Non-Live)

The optional `OandaPracticeAdapter` enforces an explicit host allowlist (`api-fxpractice.oanda.com` over HTTPS only). Any attempt to configure `api-fxtrade.oanda.com` raises `PermissionError`.

- Never commit API tokens or account IDs into Git or JSON config files.
- Provide practice credentials strictly via environment variables:
  ```bash
  export OANDA_PRACTICE_ACCOUNT_ID="<your-practice-account-id>"
  export OANDA_PRACTICE_API_TOKEN="<your-practice-api-token>"
  ```
- All response/config logging passes through `gbp_fx.config.redact_secrets`.

---

## 4. Failure & Recovery Playbook

### Scenario A: Reference Rate or Missing/Stale Price Arrives on Execution Path
- **Symptom:** Pre-trade `RiskDecision` returns `allowed=False` with code `REFERENCE_RATE_NON_EXECUTABLE`, `MISSING_QUOTE`, `STALE_QUOTE_GUARD`, `WEEKEND_MARKET_CLOSED`, or `ROLLOVER_BLACKOUT_WINDOW`.
- **Behaviour:** No invalid fill is generated; existing positions remain unchanged and mark-to-market carries forward last valid quote with audit trail preserved.
- **Recovery:** Verify executable bid/ask feed health and UTC timestamp freshness; resume on next valid open-session executable quote.

### Scenario B: Drawdown Circuit Breaker Trips
- **Symptom:** `DRAWDOWN_CIRCUIT_BREAKER_TRIPPED` recorded when peak-to-trough equity drawdown reaches `risk.drawdown_circuit_breaker_pct` (default `10%`).
- **Behaviour:** All new risk-increasing orders are rejected (`CIRCUIT_BREAKER_ACTIVE`); risk-reducing exits (`reduce_only=True` or position-reducing delta) remain permitted so exposure can always be unwound safely.
- **Recovery:** Investigate strategy behaviour and cost attribution in `reports/<run_id>/report.md` and `trades.csv`, then call `risk_engine.reset_circuit_breaker(operator_note, now_utc, current_equity_gbp)` only after documented sign-off.

### Scenario C: Ambiguous Broker Timeout / Disconnect During Order Submission
- **Symptom:** Submission times out before an execution acknowledgement is received.
- **Behaviour:** `ExecutionReconciler.mark_ambiguous(client_order_id, now_utc)` transitions the order to `AMBIGUOUS_PENDING_RECON`. Blind retries return `can_submit_retry() == False` and are blocked to prevent duplicate spot FX fills.
- **Recovery:** Query venue order/transaction status by `client_order_id` (`clientExtensions.id` on OANDA practice) and pass the result to `reconciler.reconcile_with_venue(...)`:
  - If venue reports `FILLED`, record `venue_fill_id` and block retry (`allow_retry=False`).
  - If venue confirms `NOT_FOUND`, order transitions to `CANCELLED` and a replacement order may be submitted safely (`allow_retry=True`).
