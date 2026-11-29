# Operations & Failure-Recovery Runbook (Offline Prototype)

## 1. Quick Commands

| Task | Command |
| :--- | :--- |
| Run full Rust + Python test suite | `./scripts/test.sh` |
| Run offline portfolio demo + baseline evaluation + failure scenario | `./scripts/demo.sh` |
| Run throughput & latency benchmark | `./target/release/masor-cli bench --orders 5000 --iterations 5` |

No credentials, API keys, external network access, or brokerage accounts are required.

## 2. Failure Modes & Deterministic Controls

### A. Market Data Sequence Gap (`BookSyncState::Desynced`)
- **Detection**: `OrderBook::apply_delta` checks `seq == last_seq + 1`. Any gap marks the book `Desynced` and increments `gap_count`.
- **Router Response**: `RiskEngine::validate_venue_eligibility` immediately excludes the venue from routing.
- **Recovery**: An authoritative `BookSnapshot` resets L2 levels, updates `last_seq`, and transitions `sync_state` back to `Synced`.

### B. Stale Market Data or Stale FX Quotes
- **Detection**: Book age `(now_ns - last_update_ns) / 1000 > max_book_staleness_us` (default `2,000,000 us` = `2 s`) or FX age `> max_fx_staleness_us` (default `5,000,000 us` = `5 s`).
- **Router Response**: Affected venue or cross-currency quote is rejected cleanly with structured reason logged.

### C. Halted / Auction / Disconnected Venue
- **Detection**: `VenueStatusChange` updates `VenueRegistry`.
- **Router Response**: Only `VenueStatus::Open` venues can receive new child orders. In-flight child orders arriving at a halted venue receive `ExecType::Rejected` and may fail over to healthy venues.

### D. In-Flight Ack Timeout -> `Uncertain` Child Order & Reconciliation Gate
- **Detection**: `ChildAckTimeoutCheck` fires after `ack_timeout_us` (default `50 ms`, `25 ms` in `failure-demo`). If the child is still `PendingNew` or `PendingCancel`, it transitions to `ChildOrderState::Uncertain`.
- **Router Response**:
  1. Child `leaves_qty()` stays **reserved** (`filled + reserved <= target_qty`).
  2. Parent enters `ParentOrderState::PendingReconciliation` with `reconciliation_blocked = true`.
  3. Venue circuit breaker trips to `VenueHealth::CircuitOpen` (blocking further routing to the degraded venue).
  4. **Failover is disabled** even if backup venues have liquidity.
- **Recovery**: When an authoritative `ReconciliationReport` (drop-copy / order status query) arrives, the child moves to its confirmed terminal state (`Filled` or `Canceled` with exact confirmed partial fill). Once no uncertain children remain, `reconciliation_blocked` clears and the router safely routes ONLY the remaining unreserved quantity to healthy backup venues.

### E. Measured Failure-Demo Audit Excerpt (`./target/release/masor-cli failure-demo`)

```text
  +  3.00 ms | CORR-FAIL-001 | PARENT_ACCEPTED                   | mode=SMART_NET_PRICE inst=AZN.L side=BUY qty=7000 limit=Some("115.200000") arrival_mid=Some("114.980000")
  +  3.00 ms | CORR-FAIL-001 | WAVE_ROUTED                       | wave=1 mode=SMART_NET_PRICE children=2 total_qty=7000 skipped_venues=1
  +  3.86 ms | CORR-FAIL-001 | EXEC_REPORT                       | cl=CL-P-FAIL-001-W01-0002 venue=XLON type=Fill last_qty=3000 last_px=11502.000000 fee_rep=19.478300 leaves=0
  + 28.00 ms | CORR-FAIL-001 | CHILD_UNCERTAIN_FAILOVER_DISABLED | cl=CL-P-FAIL-001-W01-0001 venue=CHIX entered UNCERTAIN; failover disabled until reconciliation
  + 58.00 ms | CORR-FAIL-001 | RECONCILIATION_RESOLVED           | cl=CL-P-FAIL-001-W01-0001 venue=CHIX confirmed_qty=2000 terminal=CANCELED note=drop-copy confirmed 2000 / 4000 filled on CHIX, residual canceled
  + 58.00 ms | CORR-FAIL-001 | WAVE_ROUTED                       | wave=2 mode=SMART_NET_PRICE children=1 total_qty=2000 skipped_venues=2
  + 58.66 ms | CORR-FAIL-001 | EXEC_REPORT                       | cl=CL-P-FAIL-001-W02-0003 venue=TRQX type=Fill last_qty=2000 last_px=11501.000000 fee_rep=7.790660 leaves=0
```

Outcome: `P-FAIL-001` achieved `7000/7000` (`100.00%`) filled across `XLON:3000`, `CHIX:2000` (reconciled), and `TRQX:2000` (wave 2 failover after `TRQX` snapshot recovery and `CHIX` reconciliation), with **zero over-fill** and **zero orders sent to `XLON` after it halted at `+12 ms`**.
