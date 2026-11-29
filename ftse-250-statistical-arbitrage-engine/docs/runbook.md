# Operational Runbook — Offline Research & Simulation

## 1. Standard Offline Demo

```bash
python3 scripts/run_demo.py
```

Export structured JSON and Markdown reports to a local (gitignored) directory:

```bash
python3 scripts/run_demo.py --config configs/default.json demo \
  --json-out outputs/demo_report.json \
  --md-out outputs/demo_report.md
```

## 2. Running the Test Suite

```bash
python3 scripts/run_tests.py
```

With optional `pytest`, `statsmodels`, and `duckdb` installed:

```bash
pytest -v
```

## 3. Running Stress & Regime-Break Scenarios

Compare uncontrolled vs risk-controlled execution on `CRFT/DRVN`:

```bash
python3 scripts/run_demo.py --config configs/default.json stress --pair CRFT/DRVN
python3 scripts/run_demo.py --config configs/stress_regime_break.json demo
```

## 4. Regenerating Synthetic Fixtures

```bash
python3 scripts/generate_fixtures.py
```

Verify checksums in `fixtures/ftse250_synthetic_v1/provenance.json` remain unchanged for identical seeds.

## 5. Incident Triage & Control Semantics

| Audit Event | Severity | Meaning & Deterministic System Action |
|---|---|---|
| `PAIR_OPEN_BLOCKED` | `WARN` | Pre-trade gate blocked entry (stale data, missing borrow locate, fee cap, illiquid leg, or exposure limit). No orders sent. |
| `LEG_RISK_ALERT` | `ALERT` | Two-leg fill ratio mismatch exceeded `max_leg_imbalance_ratio`. Simulator reconciles actual fills before taking recovery action. |
| `LEG_RISK_RECOVERED` | `INFO` | Deterministic recovery (`unwind_excess` or `retry_then_unwind`) restored a hedged ratio or flattened unhedged exposure; cooldown applied. |
| `REGIME_BREAK_PAIR_HALTED` | `ALERT` | Following a `z_stop_loss` exit, causal trailing cointegration check failed (`p > 0.15`). Pair is moved to `HALTED` to stop repeated re-entry. |
| `DRAWDOWN_CIRCUIT_BREAKER` | `ALERT` | Portfolio drawdown breached `max_drawdown_pct`. All open pairs schedule liquidation on the next bar and new opens are blocked. |

## 6. Secret & Safety Hygiene

- Never commit `.env` files, API keys, or brokerage credentials. `load_config()` rejects any key matching `api_key`, `secret`, `password`, `token`, or `private_key`, and `AuditLogger` redacts secret-like detail keys automatically.
- `mode` is restricted to `offline_simulation` or `read_only_research`; any attempt to configure live trading raises `ValueError`.
