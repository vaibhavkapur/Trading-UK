# Assumptions, Capabilities, and Operating Limits

## 1. Recorded API Capabilities (`capabilities.py`)

| Surface | Status | Notes |
|---|---|---|
| Environment: `offline` | Supported (Default) | Fixture-backed local simulator (`OfflineDemoBrokerTransport`), zero secrets or network required. |
| Environment: `demo` (`https://demo.trading212.com`) | Supported (Opt-in) | Requires `T212_API_KEY` and `T212_API_SECRET` via environment variables; HTTP Basic Auth. |
| Environment: `live` (`https://live.trading212.com`) | **Blocked** | Permanently rejected by `validate_demo_base_url`. |
| Account types: `INVEST_DEMO`, `ISA_DEMO` | Supported | Long-only retail equities & UCITS ETFs. |
| Account types: `CFD_DEMO`, `CFD_LIVE`, `LIVE_INVEST`, `LIVE_ISA`, `SIPP` | **Unsupported** | Explicitly rejected by `CapabilityMatrix`. |
| Order types: `MARKET`, `LIMIT`, `STOP`, `STOP_LIMIT` | Supported | Mapped to `/api/v0/equity/orders/{market,limit,stop,stop_limit}`. |
| Order types: `TRAILING_STOP`, `OCO`, `BRACKET`, `SHORT_SELL`, `VALUE_BASED_API_ORDER`, `OPTIONS`, `FUTURES`, `CFD_ORDER` | **Unsupported** | Explicitly rejected before transport dispatch. |
| Time validity: `DAY`, `GOOD_TILL_CANCEL` | Supported | Enforced on limit/stop/stop-limit orders. |
| Streaming quotes | **Unsupported** | Trading 212 beta API provides no streaming quote feed; `FixtureQuoteProvider` + rate-limited REST polling are used. |

## 2. Money, Currency, Precision, and Time Semantics

- **Exact Decimal Arithmetic**: Monetary values and share quantities are parsed via `Decimal(str(value))` and never computed with binary `float`.
- **GBP / GBX Conversion**: UK London Stock Exchange equities quoted in pence sterling (`GBX`) convert to `GBP` by exact division by `Decimal("100")`.
- **Rounding Mode**: Account-currency monetary totals and fees are rounded to 2 decimal places (`Decimal("0.01")`) using `ROUND_HALF_UP`.
- **Reconciliation Tolerance**: Default tolerance is `£0.02` (`reconciliation_tolerance_gbp`) to absorb multi-trade minor-unit rounding while catching missing fills, unrecorded taxes/fees, or blocked-cash drift.
- **Time Zones & Timestamps**: All internal timestamps, SQLite journal records, audit events, and API outputs are normalized to timezone-aware UTC formatted as ISO-8601 (`YYYY-MM-DDTHH:MM:SSZ`).
- **Stale Data Protection**: Orders are rejected with `StaleDataError` if the instrument's quote age exceeds `max_quote_age_seconds` (default `60s`).

## 3. Rate Limits & Retry Policy

- Every response updates per-endpoint rate-limit state from `x-ratelimit-limit`, `x-ratelimit-period`, `x-ratelimit-remaining`, `x-ratelimit-reset`, `x-ratelimit-used`, and `Retry-After`.
- When `x-ratelimit-remaining == 0`, the client waits until `x-ratelimit-reset` before dispatching the next call on that bucket (bounded by `max_retry_wait_seconds`).
- On HTTP `429 Too Many Requests`, waits honor `max(Retry-After, x-ratelimit-reset - now)` up to `max_rate_limit_retries` (default `3`, strictly bounded `<= 10`). Unbounded retries are prohibited.
- On ambiguous `POST`/`DELETE` outcomes (socket timeout, connection reset, `502`/`503`/`504`), automatic retries are **disabled**; reconciliation executes instead.

## 4. Prototype Limitations

- This repository is an engineering prototype for reproducible testing and portfolio demonstration, not a production brokerage execution service.
- Before connecting even to Trading 212 Demo, re-verify current API schemas, authentication header requirements, per-endpoint rate limits, and Trading 212 terms of service at `https://docs.trading212.com/api`.
