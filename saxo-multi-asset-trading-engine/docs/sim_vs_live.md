# Saxo OpenAPI SIM vs Live Differences

This engine is strictly restricted to Saxo SIM (`environment="SIM"`) and local mock simulation. Before designing or migrating any workload toward a live brokerage integration, engineers must account for the operational and semantic differences between Saxo SIM and Saxo Live.

| Dimension | Saxo OpenAPI SIM (and Local Mock) | Saxo OpenAPI Live |
|---|---|---|
| **Base REST URL** | `https://gateway.saxobank.com/sim/openapi` | `https://gateway.saxobank.com/openapi` *(blocked by this engine)* |
| **Streaming WebSocket URL** | `wss://streaming.saxobank.com/sim/openapi/streamingws/connect` | `wss://streaming.saxobank.com/openapi/streamingws/connect` *(blocked)* |
| **OAuth Token Endpoint** | `https://sim.logonvalidation.net/token` | `https://live.logonvalidation.net/token` *(blocked)* |
| **OAuth Flow & Lifetime** | Developer 24-hour tokens or SIM OAuth2 PKCE/code flow; frequent expiry testing required | Strict OAuth2 authorization code / PKCE with refresh rotation, app approval, and IP/redirect restrictions |
| **Market Data Entitlements** | Many exchange-listed equities/ETFs return `NoAccess` / delayed / synthetic quotes unless specifically enabled; FX spot is generally available | Requires paid exchange subscriptions and signed market data agreements per exchange (e.g., LSE, NASDAQ) |
| **Asset Class Availability** | Subset enabled per SIM account (`Stock`, `FxSpot`, `Etf` enabled in this prototype; `StockOption`, `Bond`, `ContractFutures` disabled) | Subject to client appropriateness/suitability tests, jurisdiction (e.g., UK FCA retail restrictions), and account permissions |
| **Execution & Liquidity** | Simulated matching against top-of-book quotes without real exchange queue priority, auction halts, or market impact | Live exchange/LP routing with partial fills, slippage, auction collars, circuit breakers, and venue rejections |
| **Order Types & Durations** | Subset of order types simulated; some conditional/algo legs behave differently | Venue-specific order type and TIF rules; exchange tick-size tables change dynamically by price band |
| **Corporate Actions & Settlement** | Simplified or absent; synthetic cash/margin updates | Real T+1/T+2 settlement cycles, UK SDRT (0.5% stamp duty reserve tax on eligible UK equities), PTM levy, dividends, splits, FX funding swaps |
| **Streaming Control Events** | Periodic `_resetsubscriptions` and disconnects; lower message rates | High-throughput bursts during market opens/news, strict rate/subscription quotas, and mandatory `ContextId` management |
| **Audit & Compliance** | Engineering audit trail with correlation IDs and secret redaction | Regulatory record-keeping, best-execution monitoring, MiFID II / FCA clock synchronization, and kill-switch obligations |

## Engine Design Choices Addressing SIM Limitations

1. **Never assume market data is enabled:** When SIM returns `UNAVAILABLE` / `NoAccess` for an instrument (such as LSE equities `AZN:xlon` or ETF `ISF:xlon`), `StreamingSubscriptionManager` activates an explicitly labelled synthetic fixture (`source="FIXTURE_FALLBACK"`, `is_synthetic=True`, `fixture_label="synthetic-uk-sim-market-v1"`) and logs an audit event.
2. **Never assume all asset classes are enabled:** `configs/sim_config.json` declares `sim_capabilities.enabled_asset_types` and `disabled_asset_types`. Orders for disabled products (`StockOption`) or restricted accounts (`FxSpot` on `ACC_EQUITY_CASH_02`) fail deterministically before any broker request is sent.
3. **Always key by `(UIC, AssetType)`:** Prevents cross-asset collisions across SIM and live reference data.
