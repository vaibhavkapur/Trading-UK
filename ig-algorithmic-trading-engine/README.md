# IG Algorithmic Trading Engine

**Project:** 03/30 · **Repository:** `Trading-UK/ig-algorithmic-trading-engine`  
**Status:** Implemented (Offline Demo Prototype) · **Default mode:** Offline simulation / demo-only allowlist

A standalone, demo-only algorithmic execution service for IG derivatives (CFDs and spread bets) featuring strict demo endpoint allowlisting, Lightstreamer-compatible streaming health controls, two-step `dealReference` confirmation & reconciliation, and exact-decimal instrument exposure calculations.

> **Safety Notice:** This repository is a reproducible engineering prototype, not a production trading service. Live IG endpoints (`api.ig.com`, `apd.marketdatasystems.com`) are permanently blocked by `DemoAllowlist`. A clean checkout runs completely offline from synthetic local fixtures with zero secrets or brokerage accounts.

---

## Architecture

```mermaid
flowchart LR
    CFG["configs/engine.example.json<br/>DemoAllowlist + Risk Limits"] --> AUTH["SessionTokenManager<br/>OAuth v3 / CST v2 + Redaction"]
    FIX["fixtures/markets.json<br/>EPIC Catalogue & Dealing Rules"] --> CAT["InstrumentCatalogue"]
    STRAT["SMACrossoverStrategy<br/>Exact Decimal (tol 1e-8)"] --> EXEC["ExecutionService"]
    API["EngineAPIController /<br/>Optional FastAPI App"] --> EXEC
    LS["MockLightstreamerClient<br/>MARKET / ACCOUNT / TRADE<br/>Backoff Reconnect & Staleness"] --> CAT
    LS --> RISK["RiskGuard<br/>Status, Size, Stops, Exposure"]
    CAT --> EXP["ExposureCalculator<br/>CFD & Spread-Bet Decimal Math"]
    EXP --> RISK
    EXEC --> RISK
    EXEC --> BROKER["MockIGBroker<br/>2-Step dealReference + Confirms"]
    AUTH --> BROKER
    AUTH --> LS
    BROKER -- "TRADE:{account} / GET /confirms/{ref}" --> EXEC
    EXEC --> STORE["ExecutionStore (SQLite)<br/>PostgreSQL-Compatible DDL<br/>Audit Trail & Trace Export"]
```

### Project Layout

```text
ig-algorithmic-trading-engine/
├── plan.md                 # Implementation plan & completed acceptance checklist
├── README.md               # Setup, architecture, example output, and limitations
├── pyproject.toml          # Packaging metadata (zero mandatory runtime dependencies)
├── configs/
│   ├── engine.example.json # Safe demo configuration, risk caps, and FX rates
│   └── schema.sql          # PostgreSQL / SQLite compatible persistence DDL
├── fixtures/
│   ├── markets.json        # Synthetic EPIC metadata & IG dealing rules
│   ├── account.json        # Synthetic GBP demo account fixture
│   ├── gbpusd_ticks.json   # Synthetic GBP/USD Mini CFD tick stream
│   └── ftse_ticks.json     # Synthetic FTSE 100 Cash CFD tick stream
├── src/ig_engine/          # Domain logic, streaming, risk, broker simulator, API, CLI
├── tests/                  # Unit, integration, failure-injection, and replay tests
├── docs/
│   ├── architecture.md     # Module boundaries, exposure formulas, state machine
│   ├── implementation_notes.md
│   └── runbook.md          # Demo allowlist policy and failure/recovery playbooks
├── scripts/
│   ├── run_demo.sh         # One-command offline portfolio demo
│   └── run_tests.sh        # One-command full test suite
```

---

## Quickstart & Setup

Requires **Python 3.9+** (standard library only for the offline prototype; no `pip install` or secrets required).

### Run the Offline Portfolio Demo (One Command)

```bash
./scripts/run_demo.sh
```

This runs all 5 deterministic scenarios (GBP/USD Mini CFD SMA crossover replay, pre-trade dealing-rule rejections, broker-rejected confirmation, FTSE 100 streaming outage + reconnect + partial/full close reconciliation, and ambiguous submission timeout reconciliation) and writes:
- `artifacts/deal_lifecycle_trace.json` — full correlation-ID audit trail, intents, confirmations, and positions
- `artifacts/demo_report.md` — concise Markdown summary report
- `artifacts/demo_engine.sqlite` — persisted SQLite execution ledger

### Run Automated Tests (One Command)

```bash
./scripts/run_tests.sh
```

Or with `pytest` if installed (`pip install -e '.[dev]'`):

```bash
pytest -v
```

### Optional FastAPI & External Demo Smoke Check

```bash
# Optional extras (not required for offline tests or demo)
pip install -e '.[api,postgres,dev]'

# Verify demo URL allowlist and optional IG_DEMO_* environment eligibility
PYTHONPATH=src python3 -m ig_engine.cli --root . smoke-demo
```

---

## Instrument-Specific Exposure Model

All monetary values use exact `decimal.Decimal` arithmetic quantized to `0.01` (`ROUND_HALF_UP`), UTC ISO-8601 timestamps, and explicit FX conversion rates to the account base currency (`GBP`):

| Instrument | Product Type | Quote Price | Pip Value | Size | Notional (GBP) | Margin (GBP) | 25–40pt Stop Risk (GBP) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `CS.D.GBPUSD.MINI.IP` | FX Mini CFD | `12751.0` (`1.2751`) | `$1.00 / pip` | `2.0` contracts | `£20,019.07` (at `0.785` USD/GBP) | `£666.64` (`3.33%`) | `£39.25` (`25` pips) |
| `IX.D.FTSE.CFD.IP` | Index Cash CFD | `8252.0` | `£10.00 / pt` | `2.0` contracts | `£165,040.00` | `£8,252.00` (`5.00%`) | `£800.00` (`40` pts) |
| `IX.D.FTSE.DAILY.IP` | Index Spread Bet | `8250.0` | `£1.00 / pt` | `2.0` (`£2/pt`) | `£16,500.00` | `£825.00` (`5.00%`) | `£80.00` (`40` pts) |

---

## Example Output & Measured Workload

Measured on Python `3.9.6` (`macOS-26.5.1-arm64-arm-64bit`) running `./scripts/run_demo.sh --output-dir /tmp/ig-demo-final` (16 replayed GBP/USD ticks + 4 synthetic fault/recovery scenarios, SQLite persistence on local disk, deterministic clock with zero sleep delays):

```text
=== IG Algorithmic Trading Engine — Offline Portfolio Demo ===
Elapsed: 17.62 ms
Trace:   /private/tmp/ig-demo-final/deal_lifecycle_trace.json
Report:  /private/tmp/ig-demo-final/demo_report.md
{
  "scenario_1_gbpusd_sma_replay": {
    "ticks_replayed": 16,
    "events": [
      {
        "seq": 8,
        "event": "OPEN_LONG",
        "deal_reference": "IGDEMOOPN1D21E7B943FD",
        "deal_id": "DIAAAA00000001",
        "fill_level": "12751.0",
        "stop_level": "12726.0000",
        "limit_level": "12801.0000",
        "notional_gbp": "20019.07",
        "margin_gbp": "666.64",
        "stop_risk_gbp": "39.25"
      },
      {
        "seq": 15,
        "event": "CLOSE_LONG",
        "deal_reference": "IGDEMOCLSC4BAE98A5A9D",
        "deal_id": "DIAAAA00000001",
        "close_level": "12760.0",
        "realized_pnl_gbp": "14.13",
        "remaining_notional_gbp": "0.00",
        "remaining_open_positions": 0
      }
    ],
    "final_open_positions": 0,
    "final_notional_gbp": "0.00"
  },
  "scenario_2_pretrade_rejections": {
    "tight_stop_reasons": ["STOP_DISTANCE_BELOW_MINIMUM:2.0000<6.0"],
    "below_min_size_reasons": ["SIZE_BELOW_MINIMUM:0.2<0.5"],
    "closed_market_reasons": ["MARKET_NOT_TRADEABLE:CLOSED"],
    "open_positions_after": 0
  },
  "scenario_3_rejected_confirmation": {
    "deal_reference": "IGDEMOOPN981FEE207D95",
    "confirmation_status": "REJECTED",
    "confirmation_reason": "INSUFFICIENT_FUNDS",
    "local_position_created": false,
    "open_positions_after": 0
  },
  "scenario_4_stream_loss_and_close_reconciliation": {
    "ftse_deal_id": "DIAAAA00000002",
    "exposure_after_open_gbp": "165040.00",
    "blocked_during_outage": true,
    "blocked_reasons": ["STREAM_UNAVAILABLE:DISCONNECTED"],
    "reconnected": true,
    "reconnect_backoffs_seconds": [0.5, 1.0],
    "partial_close_status": "AMENDED",
    "exposure_after_partial_close_gbp": "82520.00",
    "final_close_status": "CLOSED",
    "exposure_after_final_close_gbp": "0.00",
    "open_positions_after_final_close": 0
  },
  "scenario_5_ambiguous_timeout_reconciliation": {
    "reconciled": true,
    "deal_id": "DIAAAA00000003",
    "deal_reference": "IGDEMOOPNDF450942E5B3",
    "confirmation_status": "ACCEPTED",
    "final_open_positions": 0
  }
}
```

---

## Documented Failure & Recovery Scenarios

1. **Rejected Broker Confirmation (`INSUFFICIENT_FUNDS`):** Broker returns `dealStatus=REJECTED` for the submitted `dealReference`. `ExecutionService` persists the confirmation and audit event and **never creates a local position** (exposure remains `£0.00`).
2. **Streaming Outage & Reconnection (`IX.D.FTSE.CFD.IP`):** After opening `2.0` contracts (`£165,040.00` notional), a simulated network drop transitions the Lightstreamer client to `DISCONNECTED`. A new open intent is immediately blocked (`STREAM_UNAVAILABLE:DISCONNECTED`). Reconnection retries with exponential backoff (`[0.5, 1.0]` s), preserves channel subscriptions, receives a fresh tick, executes a `1.0`-contract partial close (`AMENDED`, reconciling exposure to `£82,520.00`), and closes the remaining `1.0` contract (`CLOSED`, reconciling exposure to `£0.00`).
3. **Ambiguous Submission Timeout:** The broker accepts the open order while the HTTP call raises `TransportTimeoutError` and drops the streaming confirm. Rather than blindly retrying (which would double-open), `ExecutionService` records `SUBMISSION_TIMEOUT_RECONCILING` and polls `GET /confirms/{dealReference}` to recover the authoritative `dealId` idempotently.

See [docs/runbook.md](docs/runbook.md) and [docs/architecture.md](docs/architecture.md) for full details.

---

## Limitations

- **Demo/offline prototype only:** External live IG endpoints are explicitly prohibited and no live REST/Lightstreamer transport is enabled.
- **Simplified risk/margin model:** Stepped margin deposit tiers for large notional sizes, guaranteed-stop trigger premiums, overnight financing/swap charges, and execution slippage are not modeled.
- **External API volatility:** IG REST API schemas, OAuth v3 token lifetimes, Lightstreamer TLCP revisions, and regional FCA/broker rules can change; re-verify against official IG Labs documentation before integrating any authorised demo transport.

## Documentation

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [Implementation Notes](docs/implementation_notes.md)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/ig-algorithmic-trading-engine.yml)
