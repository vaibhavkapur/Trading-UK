# Architecture & Design Assumptions

## 1. Design Principles

1. **Client-side integration only:** This project connects *to* IBKR's official MCP server when authorised and eligible. It never impersonates or duplicates IBKR's server; `FakeIBKRMCPTransport` is explicitly a synthetic in-process test double for offline replay and contract verification.
2. **Domain / transport separation:** All portfolio valuation, concentration math, research curation, and paper-only rebalance logic lives under `src/ibkr_mcp_client/workflows/` and depends only on typed domain models (`models.py`), never on raw wire JSON or HTTP libraries.
3. **Explicit read-only allowlist:** Only read-only tools pinned in `configs/*.json` (`read_only: true`, pinned `schema_version`, fixed `required_arguments` / `allowed_arguments` / `required_response_fields`) can be invoked. Any tool name matching order/execution keywords (`order`, `execute`, `trade`, `place`, `cancel`, `withdraw`, `transfer`) is rejected even at configuration load time.
4. **Untrusted tool output boundary:** Tool descriptions (`tools/list`) and tool responses (`tools/call`) are treated as untrusted data. `ToolOutputSanitizer` rejects injected control directives on structured endpoints and quarantines untrusted research items individually so benign records remain usable while injected payloads cannot alter allowlists, policy, or orders.
5. **No autonomous live execution or model approval:** No live order execution tool exists anywhere in the client. Paper rebalance proposals are strictly local (`OrderIntentMode.PAPER_PROPOSAL_ONLY`) and always emit `ApprovalStatus.PENDING_HUMAN_REVIEW` (or `REJECTED_BY_POLICY`), rejecting `model_approved=True`.

## 2. Trust Boundaries & Data Flow

```mermaid
flowchart LR
    U["User / Reviewer"] -->|"User-mediated read-only consent"| AUTH["UserMediatedAuthorizer"]
    AUTH -->|"Validated AuthSession"| CLIENT["MCPClient (Allowlist + Schema Contract)"]
    CLIENT -->|"JSON-RPC 2.0"| TRANS{"MCPTransport"}
    TRANS -->|"Default: offline_mock"| MOCK["FakeIBKRMCPTransport (Synthetic Fixtures)"]
    TRANS -->|"Opt-in: official_readonly (TLS)"| IBKR["Official IBKR MCP Endpoint"]
    CLIENT -->|"ValidatedToolResult + SHA-256 Citation"| SAN["ToolOutputSanitizer"]
    SAN -->|"Typed Read-Only Models"| ADAPTER["ReadOnlyPortfolioResearchAdapter"]
    ADAPTER -->|"Exact Decimal Inputs"| ANALYTICS["Portfolio & Concentration Analytics"]
    ADAPTER -->|"Quarantined + Accepted Research"| RESEARCH["Research Workflow"]
    ANALYTICS -->|"Report + State Snapshot Hash"| REBAL["Local Paper Rebalance Engine"]
    REBAL -->|"Policy Review + Freshness + Reconciliation"| REVIEW["Paper Proposal Preview (PENDING_HUMAN_REVIEW)"]
    CLIENT --> AUDIT["AuditRecorder (Correlation ID + Redaction)"]
    REBAL --> AUDIT
```

## 3. Monetary, Statistical, Currency & Timestamp Semantics

- **Monetary & quantity precision:** All prices, quantities, market values, FX rates, cash balances, and order notionals use Python `decimal.Decimal`. Floating-point values are explicitly rejected by `parse_decimal()` to avoid binary rounding drift.
- **Rounding rules:**
  - Monetary amounts (base currency `GBP` and local currencies): quantized to `0.01` with `ROUND_HALF_EVEN`.
  - Portfolio weights and HHI: quantized to `0.0001` (1 basis point) with `ROUND_HALF_EVEN`.
  - FX rates: stored to 6 decimal places (`0.000001`).
  - Whole-share paper rebalance sizing: `SELL` trim quantities use `ROUND_UP` (so post-trade weight is guaranteed `<= limit`); `BUY` allocation quantities use `ROUND_DOWN` (so spend never exceeds available cash or order caps).
- **Statistical numerical tolerance:** HHI and effective holding count ($1 / \text{HHI}$) consistency checks use a documented tolerance of `1e-6` (`STAT_TOLERANCE = Decimal("0.000001")`) plus display quantization (`0.0001`).
- **Time zone & freshness semantics:** All timestamps must be explicit ISO-8601 UTC (`...Z` or `+00:00`). Naive timestamps are rejected. The policy freshness gate compares `evaluated_at_utc` against `portfolio_as_of_utc`, `market.as_of_utc`, and every instrument snapshot `as_of_utc`, blocking proposals if any source exceeds `max_data_age_seconds` (default `300s`) or exhibits >5s future clock skew.

## 4. Provenance, Auditability & Reconciliation

- Every validated MCP call yields an immutable `ProvenanceCitation` carrying `citation_id`, `correlation_id`, `config_version`, `tool_name`, `schema_version`, `server_mode`, `fetched_at_utc`, `source_as_of_utc`, and canonical `payload_sha256`.
- `AuditRecorder` records every handshake, allowlist check, tool invocation, security quarantine, policy decision, and failure event with `correlation_id` and `config_version`, scrubbing bearer tokens and secret fields via `redact_secrets()`.
- Rebalance proposals compute a deterministic `state_snapshot_hash` over account positions, quantities, prices, FX rates, cash, and timestamps, plus a deterministic `idempotency_key`. Retrying proposal generation with an `expected_reconciliation_hash` that no longer matches the current portfolio state raises `ReconciliationRequiredError` before any ambiguous retry proceeds.
