# Architecture & Design Assumptions

## 1. Design Philosophy

The **Unified UK Broker Gateway** exposes a single consistent contract for instrument lookup, capability discovery, order submission, cancellation, reconciliation, and multi-broker portfolio aggregation across **IBKR**, **Trading 212**, **IG**, **Saxo**, and **OANDA** **without hiding product or execution differences**.

Key architectural invariants:

1. **No Hidden Product Equivalences:** `CASH_EQUITY` (unlevered ownership, UK 0.5% SDRT on buys, `GBX` pence quoting -> `GBP` settlement), `CFD` (leveraged OTC derivative, margin requirement, overnight funding, no SDRT, guaranteed stop support), and `FX` (margin spot FX pairs) are first-class `ProductClass` values that are validated on every order and separated in portfolio aggregation.
2. **Explicit Broker Routing Only:** Every `OrderIntent` MUST declare `target_broker`. There is no "best broker" heuristic and **zero silent cross-broker failover** when a broker rejects, times out, or opens its circuit breaker.
3. **Fail-Closed Pre-Trade & Reliability Pipeline:**
   - Idempotency check `(client_id, idempotency_key)` + canonical SHA-256 payload fingerprint
   - Explicit broker routing & instrument resolution
   - Credential validity / TTL check
   - Broker capability validation (product class, asset class, account type, order type, TIF, fractional qty, shorting, guaranteed stop)
   - Market-data entitlement and staleness gate (`age_seconds <= max_quote_age_seconds`, `DELAYED_15M` and `UNENTITLED` blocked)
   - Exact `Decimal` tick-size, lot-size, quantity, price-collar, and GBP notional limits
   - Per-broker circuit breaker (`CLOSED -> OPEN -> HALF_OPEN -> CLOSED`)
4. **Transactional Outbox & Ambiguity Preservation:**
   - The gateway atomically records `(idempotency_ledger, orders, outbox)` before dispatching to the target broker.
   - Any ambiguous transport failure (`DROP_AFTER_ACCEPT`, `TIMEOUT_BEFORE_ACCEPT`) transitions the order to `UNKNOWN` and blocks replay or cancellation until the `ReconciliationWorker` resolves ground truth from the broker.

## 2. System Diagram

```mermaid
flowchart LR
    CLIENT["Client / CLI / HTTP API / Dashboard"] --> ROUTER["GatewayHTTPRouter / Optional FastAPI"]
    ROUTER --> GW["UnifiedBrokerGateway"]
    GW --> IDEM["Idempotency Ledger + Transactional Outbox (SQLite / PostgreSQL)"]
    GW --> PRE["PreTradeControlEngine (Routing, Creds, CapabilityRegistry, Stale Data, Risk)"]
    GW --> CB["Per-Broker CircuitBreakerRegistry (No Cross-Broker Failover)"]
    GW --> AUD["Audit Log (Correlation ID, Config Version, Secret Redaction)"]
    GW --> PORT["PortfolioAggregator (CASH_EQUITY vs CFD vs FX)"]
    GW --> RECON["ReconciliationWorker (UNKNOWN Resolution & Fill Dedup)"]
    GW --> ADPT["BrokerAdapter Port"]
    ADPT --> IBKR["IBKRFixtureAdapter (conId, GBX->GBP, SDRT)"]
    ADPT --> T212["Trading212FixtureAdapter (ticker, ISA, Fractional)"]
    ADPT --> IG["IGFixtureAdapter (epic, CFD Margin, G-Stop)"]
    ADPT --> SAXO["SaxoFixtureAdapter (Uic+AssetType, Multi-Asset)"]
    ADPT --> OANDA["OandaFixtureAdapter (instrument, Spot FX)"]
```

## 3. Numerical, Currency, and Timestamp Semantics

- **Monetary & Quantity Types:** All amounts, quantities, prices, fees, and FX rates use Python `decimal.Decimal`. Binary `float` and `bool` inputs are explicitly rejected (`InvalidDecimalError`).
- **Rounding Policy:** Money values round with `ROUND_HALF_EVEN` to currency minor-unit precision (`2` decimal places for `GBP`, `GBX`, `USD`, `EUR`, `CHF`; `0` decimal places for `JPY`).
- **UK Pence (`GBX`) Conversion:** Prices quoted in `GBX` convert to `GBP` settlement prices by dividing by `Decimal("100")` prior to notional calculation (`quantity * (quote_price / 100) * contract_multiplier`).
- **Timestamps:** Strictly timezone-aware UTC (`datetime(..., tzinfo=timezone.utc)`), serialized as ISO-8601 UTC (`...Z`). Naive datetimes raise `ValueError`.
- **Reconciliation Tolerances:** Configurable in `configs/offline_gateway.json` (`cash_tolerance_gbp = 0.01`, `quantity_tolerance = 0.000001`).

## 4. Storage & Optional External Stack

- **Default Local Store:** Embedded SQLite (`GatewayStore`), supporting `:memory:` for tests/demo or a local file path.
- **PostgreSQL Schema:** Production-style DDL mirroring all tables (`idempotency_ledger`, `orders`, `fills`, `outbox`, `audit_log`) is maintained in `docs/schema.sql` and wired into `docker-compose.yml`.
- **HTTP & OpenAPI:** Zero-dependency `GatewayHTTPRouter` + `ThreadingHTTPServer` serves JSON endpoints, `/openapi.json` (OpenAPI 3.1.0), and `/dashboard` out of the box; `create_fastapi_app()` provides an optional FastAPI mount when `pip install '.[api]'` is used.
