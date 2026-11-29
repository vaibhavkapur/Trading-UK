# Saxo Multi-Asset SIM Portfolio Report

- **Environment:** `SIM` (`local_mock`)
- **Config Version:** `1.0.0`
- **Generated (UTC):** `2026-11-28T09:00:09Z`
- **Correlation ID:** `demo-707c5eec88c6`
- **Base Currency / Timezone:** `GBP` / `UTC`
- **OAuth Token Refreshes:** `1`
- **Measured Workload Elapsed:** `15.68 ms` (Python 3.9.6 on macOS-26.5.1-arm64-arm-64bit)

## Account Balances

| Account | Type | Active | Allowed Assets | Total Cash (GBP) | Positions MV (GBP) | Unrealized PnL (GBP) | Total Equity (GBP) | Margin Avail (GBP) |
|---|---|---|---|---:|---:|---:|---:|---:|
| `ACC_MULTI_GBP_01` | Normal | True | Stock, FxSpot, Etf | 206294.08 | 11845.00 | -6.98 | 218137.10 | 204622.48 |
| `ACC_EQUITY_CASH_02` | CashOnly | True | Stock, Etf | 45922.00 | 4072.50 | -2.50 | 49994.50 | 45922.00 |
| `ACC_INACTIVE_03` | Normal | False | Stock | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |

## Net Positions

| Account | Instrument | Symbol | CCY | Net Qty | Avg Price | Market Price | Market Value | Unrealized PnL |
|---|---|---|---|---:|---:|---:|---:|---:|
| `ACC_MULTI_GBP_01` | `21:FxSpot` | `EURGBP` | GBP | -10000 | 0.84180 | 0.84190 | -8419.00 | -1.00 |
| `ACC_MULTI_GBP_01` | `31:FxSpot` | `GBPUSD` | USD | 25000 | 1.27460 | 1.27455 | 31863.75 | -1.25 |
| `ACC_MULTI_GBP_01` | `211:Stock` | `AZN:xlon` | GBP | 100 | 118.50 | 118.45 | 11845.00 | -5.00 |
| `ACC_EQUITY_CASH_02` | `211:Etf` | `ISF:xlon` | GBP | 500 | 8.15 | 8.145 | 4072.50 | -2.50 |

## Market Data Books & Entitlements

| Instrument | Source | Synthetic | Fixture Label | Seq | Best Bid | Best Ask | Resets | Deltas |
|---|---|---|---|---:|---:|---:|---:|---:|
| `211:Etf` | `FIXTURE_FALLBACK` | True | `synthetic-uk-sim-market-v1` | 50 | 8.14 | 8.15 | 1 | 0 |
| `211:Stock` | `FIXTURE_FALLBACK` | True | `synthetic-uk-sim-market-v1` | 100 | 118.40 | 118.50 | 1 | 0 |
| `212:Stock` | `SIM_DELAYED` | False | `-` | 200 | 26.82 | 26.84 | 1 | 0 |
| `21:FxSpot` | `SIM_REALTIME` | False | `-` | 1 | 0.84180 | 0.84200 | 1 | 0 |
| `31:FxSpot` | `SIM_REALTIME` | False | `-` | 21 | 1.27450 | 1.27460 | 2 | 1 |

## Stream Recovery Trace

| Timestamp (UTC) | Event | ContextId | RefId | Instrument | Seq | Detail |
|---|---|---|---|---|---:|---|
| `2026-11-28T09:00:00Z` | `WS_CONNECTED` | `sim-ctx-001` | `_session` | `-` | - | Connected WebSocket streaming session with ContextId=sim-ctx-001 |
| `2026-11-28T09:00:00Z` | `SUBSCRIPTION_ACTIVE` | `sim-ctx-001` | `sub-fx-gbpusd` | `31:FxSpot` | 1 | Subscribed 31:FxSpot via SIM_REALTIME (bid=1.27380, ask=1.27400) |
| `2026-11-28T09:00:00Z` | `SUBSCRIPTION_ACTIVE` | `sim-ctx-001` | `sub-fx-eurgbp` | `21:FxSpot` | 1 | Subscribed 21:FxSpot via SIM_REALTIME (bid=0.84180, ask=0.84200) |
| `2026-11-28T09:00:00Z` | `FIXTURE_FALLBACK_ACTIVATED` | `sim-ctx-001` | `_fixture` | `211:Stock` | 100 | SIM market data unavailable (SIM market data entitlement unavailable for AZN:xlon (211:Stock)); activated labelled fixture 'synthetic-uk-sim-market-v1' (bid=118.40, ask=118.50) |
| `2026-11-28T09:00:00Z` | `SUBSCRIPTION_ACTIVE` | `sim-ctx-001` | `sub-eq-shel` | `212:Stock` | 200 | Subscribed 212:Stock via SIM_DELAYED (bid=26.82, ask=26.84) |
| `2026-11-28T09:00:00Z` | `FIXTURE_FALLBACK_ACTIVATED` | `sim-ctx-001` | `_fixture` | `211:Etf` | 50 | SIM market data unavailable (SIM market data entitlement unavailable for ISF:xlon (211:Etf)); activated labelled fixture 'synthetic-uk-sim-market-v1' (bid=8.14, ask=8.15) |
| `2026-11-28T09:00:09Z` | `DELTA_APPLIED` | `sim-ctx-001` | `sub-fx-gbpusd` | `31:FxSpot` | 2 | Applied delta seq=2 (bid=1.27390, ask=1.27400) |
| `2026-11-28T09:00:09Z` | `WS_HEARTBEAT` | `sim-ctx-001` | `_heartbeat` | `-` | - | Heartbeat received at 2026-11-28T09:00:02Z |
| `2026-11-28T09:00:09Z` | `DELTA_APPLIED` | `sim-ctx-001` | `sub-fx-gbpusd` | `31:FxSpot` | 3 | Applied delta seq=3 (bid=1.27390, ask=1.27400) |
| `2026-11-28T09:00:09Z` | `CONTROL_RESET_SUBSCRIPTIONS` | `sim-ctx-001` | `_resetsubscriptions` | `-` | - | Resetting subscriptions ['sub-fx-gbpusd'] (reason=SIM backend state rollover) |
| `2026-11-28T09:00:09Z` | `SUBSCRIPTION_ACTIVE` | `sim-ctx-001` | `sub-fx-gbpusd` | `31:FxSpot` | 10 | Subscribed 31:FxSpot via SIM_REALTIME (bid=1.27420, ask=1.27440) |
| `2026-11-28T09:00:09Z` | `SUBSCRIPTION_RESYNCED` | `sim-ctx-001` | `sub-fx-gbpusd` | `31:FxSpot` | 10 | Re-synced book after reset (seq=10, bid=1.27420, ask=1.27440) |
| `2026-11-28T09:00:09Z` | `DELTA_APPLIED` | `sim-ctx-001` | `sub-fx-gbpusd` | `31:FxSpot` | 11 | Applied delta seq=11 (bid=1.27430, ask=1.27440) |
| `2026-11-28T09:00:09Z` | `WS_DISCONNECTED` | `sim-ctx-001` | `_disconnect` | `-` | - | Disconnected (Simulated WebSocket transport drop); scheduling reconnect #1 (backoff=0.25s) |
| `2026-11-28T09:00:09Z` | `WS_CONNECTED` | `sim-ctx-002` | `_session` | `-` | - | Connected WebSocket streaming session with ContextId=sim-ctx-002 |
| `2026-11-28T09:00:09Z` | `SUBSCRIPTION_ACTIVE` | `sim-ctx-002` | `sub-fx-gbpusd` | `31:FxSpot` | 20 | Subscribed 31:FxSpot via SIM_REALTIME (bid=1.27450, ask=1.27460) |
| `2026-11-28T09:00:09Z` | `RECONNECT_RESUBSCRIBED` | `sim-ctx-002` | `sub-fx-gbpusd` | `31:FxSpot` | 20 | Re-subscribed after reconnect on ContextId=sim-ctx-002 (seq=20, bid=1.27450, ask=1.27460) |
| `2026-11-28T09:00:09Z` | `SUBSCRIPTION_ACTIVE` | `sim-ctx-002` | `sub-fx-eurgbp` | `21:FxSpot` | 1 | Subscribed 21:FxSpot via SIM_REALTIME (bid=0.84180, ask=0.84200) |
| `2026-11-28T09:00:09Z` | `RECONNECT_RESUBSCRIBED` | `sim-ctx-002` | `sub-fx-eurgbp` | `21:FxSpot` | 1 | Re-subscribed after reconnect on ContextId=sim-ctx-002 (seq=1, bid=0.84180, ask=0.84200) |
| `2026-11-28T09:00:09Z` | `FIXTURE_FALLBACK_ACTIVATED` | `sim-ctx-002` | `_fixture` | `211:Stock` | 100 | SIM market data unavailable (SIM market data entitlement unavailable for AZN:xlon (211:Stock)); activated labelled fixture 'synthetic-uk-sim-market-v1' (bid=118.40, ask=118.50) |
| `2026-11-28T09:00:09Z` | `RECONNECT_RESUBSCRIBED` | `sim-ctx-002` | `sub-eq-azn` | `211:Stock` | 100 | Re-subscribed after reconnect on ContextId=sim-ctx-002 (seq=100, bid=118.40, ask=118.50) |
| `2026-11-28T09:00:09Z` | `SUBSCRIPTION_ACTIVE` | `sim-ctx-002` | `sub-eq-shel` | `212:Stock` | 200 | Subscribed 212:Stock via SIM_DELAYED (bid=26.82, ask=26.84) |
| `2026-11-28T09:00:09Z` | `RECONNECT_RESUBSCRIBED` | `sim-ctx-002` | `sub-eq-shel` | `212:Stock` | 200 | Re-subscribed after reconnect on ContextId=sim-ctx-002 (seq=200, bid=26.82, ask=26.84) |
| `2026-11-28T09:00:09Z` | `FIXTURE_FALLBACK_ACTIVATED` | `sim-ctx-002` | `_fixture` | `211:Etf` | 50 | SIM market data unavailable (SIM market data entitlement unavailable for ISF:xlon (211:Etf)); activated labelled fixture 'synthetic-uk-sim-market-v1' (bid=8.14, ask=8.15) |
| `2026-11-28T09:00:09Z` | `RECONNECT_RESUBSCRIBED` | `sim-ctx-002` | `sub-etf-isf` | `211:Etf` | 50 | Re-subscribed after reconnect on ContextId=sim-ctx-002 (seq=50, bid=8.14, ask=8.15) |
| `2026-11-28T09:00:09Z` | `DELTA_APPLIED` | `sim-ctx-002` | `sub-fx-gbpusd` | `31:FxSpot` | 21 | Applied delta seq=21 (bid=1.27450, ask=1.27460) |

## Reconciliation Summary

- **`ACC_MULTI_GBP_01`**: `CLEAN` (orders checked: 5, positions checked: 3, ambiguous orders resolved: 1)
  - `[INFO]` `AMBIGUOUS_ORDER_RESOLVED_ON_BROKER` (DEMO-FX-EURGBP-AMBIG-001): Resolved ambiguous submission DEMO-FX-EURGBP-AMBIG-001: confirmed FILLED on broker as SIM-ORD-500005 (filled=10000); prevented duplicate retry
- **`ACC_EQUITY_CASH_02`**: `CLEAN` (orders checked: 2, positions checked: 1, ambiguous orders resolved: 0)

## Guardrail & Failure/Recovery Demonstrations

- **FX order on Cash-Equity-only account (ACC_EQUITY_CASH_02)**: `REJECTED_PRE_TRADE` — Account ACC_EQUITY_CASH_02 (CashOnly) does not permit FxSpot; allowed: ['Stock', 'Etf']
- **Disabled SIM asset class (StockOption UIC 9901)**: `REJECTED_PRE_TRADE` — AssetType StockOption is not enabled in SIM capabilities configuration
- **Transport timeout after broker fill (DEMO-FX-EURGBP-AMBIG-001)**: `MARKED_AMBIGUOUS_PENDING_RECON` — Transport timeout AFTER broker accepted order DEMO-FX-EURGBP-AMBIG-001; reconcile before retry
- **Blind retry before reconciliation (DEMO-FX-EURGBP-AMBIG-001)**: `RETRY_BLOCKED` — Retry blocked for DEMO-FX-EURGBP-AMBIG-001: prior submission is in AMBIGUOUS_PENDING_RECON; reconcile account ACC_MULTI_GBP_01 with broker before retrying
- **Post-timeout broker reconciliation (ACC_MULTI_GBP_01)**: `RESOLVED_CLEAN` — Resolved 1 ambiguous order(s); is_clean=True
