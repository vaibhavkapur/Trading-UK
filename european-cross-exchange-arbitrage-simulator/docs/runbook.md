# Runbook

## 1. Local Offline Demo
Run the complete build, replay demo, latency sweep, and Python analytics pipeline:
```bash
./scripts/demo.sh
```
Artifacts are written to `target/demo_artifacts/`:
- `demo_report.json` — full replay metrics and cost attribution
- `sweep_report.json` — multi-latency sweep data
- `analytics_summary.json` — breakeven latency & capture ratios

## 2. Running Automated Tests
Run all Rust unit tests, integration/replay tests, and Python analytics unit tests:
```bash
./scripts/test.sh
```

## 3. Custom CLI Commands
After `cargo build --release`:

- **Replay second fixture (same-currency EUR `XETR` vs `CHIX`):**
  ```bash
  ./target/release/eu-arb-sim demo \
    --config configs/default_sim.json \
    --fixture fixtures/xetr_chix_fragmented.ndjson
  ```
- **Custom latency sweep:**
  ```bash
  ./target/release/eu-arb-sim sweep \
    --config configs/default_sim.json \
    --fixture fixtures/xlon_xams_dual_listing.ndjson \
    --latencies-us 0,100,250,500,1000,2500 \
    --out-json target/demo_artifacts/custom_sweep.json
  python3 scripts/analyze_sweep.py target/demo_artifacts/custom_sweep.json
  ```
- **Throughput & per-event latency benchmark:**
  ```bash
  ./target/release/eu-arb-sim bench --records 100000 --iterations 5 --out-json target/demo_artifacts/bench.json
  ```
- **Regenerate deterministic synthetic fixtures:**
  ```bash
  ./target/release/eu-arb-sim gen-fixtures --out-dir fixtures
  ```

## 4. Failure & Recovery Scenarios Verified
| Failure Mode | Trigger | Expected Control Behaviour | Verification Test |
|---|---|---|---|
| Feed Sequence Gap | `XLON` skips `seq 10` (`9 -> 11`) | Book enters `Invalidated`, drops deltas & blocks trading until `Snapshot` recovery | `sequence_gap_invalidates_book_until_snapshot_recovery` |
| Stale Venue / FX Quote | Quote age > `150 ms` or FX > `5000 ms` | Detector rejects with `QuoteStale` / `FxMissingOrStale` | `stale_quote_and_stale_fx_are_rejected` |
| Illusory Spread | Positive gross spread eroded by fees + FX + settlement | Detector rejects with `PositiveHeadlineNegativeNet` | `positive_headline_spread_becomes_negative_net_after_costs` |
| One-Leg Fill Exposure | One venue fills, counter-venue fades in flight | Bounded IOC unwind flattens residual within slippage cap | `one_leg_fill_triggers_bounded_recovery_and_flattens_inventory` |
| Unwind Liquidity Drought | Unwind venue bids vanish across all retries | Retry cap exhausted -> `RecoveryEscalated` -> kill switch halts entries | `exhausted_unwind_retries_triggers_kill_switch` |
| Ambiguous In-Flight Retry | New signal arrives while primary legs are in flight | Reconciliation gate blocks duplicate entry until acks arrive | `gross_notional_limit_and_reconciliation_gate_block_excess_risk` |
| Excessive Drawdown | Cumulative loss exceeds `max_drawdown_eur` (`250 EUR`) | Kill switch trips and stops further risk-taking | Observed in `sweep` at `1500 us` / `3000 us` |

## 5. Security & Operational Guardrails
- No API keys, credentials, or external network sockets exist in this repository.
- Always keep real brokerage/market-data credentials outside Git and logs if extending this prototype with live adapters.
