# Assumptions, Semantics, and Regulatory Scope

## 1. Financial & Temporal Semantics

- **Exact Numeric Representation:** Order quantities, limit prices, market reference quotes, notional values, and basis-point price collars use `decimal.Decimal` parsed from strings or integers. Floating-point arithmetic is never used in control comparisons.
- **Rounding Policy:** Monetary amounts are quantized to `0.01` (`MONEY_QUANT`) and basis-point deviations to `0.01` bps (`BPS_QUANT`) using `ROUND_HALF_EVEN` (banker's rounding).
- **Currency:** The default policy catalogue (`2026.1.0`) operates strictly in `GBP`. Orders or reference quotes specifying any other currency fail closed (`RULE-EVID-001` / `RULE-DATA-001` -> `BLOCK`).
- **Time Zone & Timestamps:** All timestamps must be explicit ISO-8601 timezone-aware strings normalized to `UTC` (`YYYY-MM-DDTHH:MM:SSZ`). Naive timestamps without timezone offsets are rejected and fail closed to `BLOCK`.
- **Staleness & Skew Tolerances:**
  - Market data maximum age: `30` seconds (`RULE-DATA-001`).
  - Maximum future timestamp skew: `5` seconds on both order submission and quote timestamps.
  - Near-limit warning band: `>= 85%` (`0.85`) of single-order or daily notional cap triggers human review (`RULE-AMB-001`).

## 2. Fail-Closed Guarantees

Missing control evidence must **never** evaluate to `PASS`:

| Missing / Degraded Evidence | Triggered Rule | Outcome |
|---|---|---|
| Missing required order field or invalid number | `RULE-EVID-001` | `BLOCK` |
| Naive / missing UTC timestamp | `RULE-EVID-001` | `BLOCK` |
| Unavailable daily exposure from risk store (`None`) | `RULE-EVID-001`, `RULE-LIM-003` | `BLOCK` |
| Unregistered strategy | `RULE-GOV-001` | `BLOCK` |
| Strategy `PENDING_EVIDENCE` or missing QA sign-off | `RULE-GOV-001` | `REVIEW` |
| Missing or stale market data quote | `RULE-DATA-001`, `RULE-LIM-004` | `BLOCK` |
| Duplicate `client_order_id` without reconciliation token | `RULE-REC-001` | `BLOCK` |

## 3. Regulatory Scope Limitations

- Selected internal rule categories are cross-referenced against themes from the FCA publication *Algorithmic trading compliance in wholesale markets / Algorithmic trading controls: high-level observations* (`FCA-ALGO-GOV`, `FCA-ALGO-DEV`, `FCA-ALGO-RISK`, `FCA-ALGO-RES`, `FCA-ALGO-SURV`).
- This mapping is an **educational and engineering design aid only**. It is not legal advice, not an exhaustive mapping of FCA SYSC / MAR / MiFID RTS 6 obligations, and not regulatory certification.
- All fixtures (`fixtures/*.json`) are 100% synthetic data created solely for offline testing and portfolio demonstration. No proprietary code, live credentials, or confidential trading strategies are included.
