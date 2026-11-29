# Assumptions, Data Provenance, and Scope

## 1. Synthetic Fixtures and Entitlements
- All company names (`Albion Industrial Holdings plc` / `ALB.L`, `Thameside Clean Power plc` / `THM.L`), LSE RNS-style announcements, IFRS financial statements, market close snapshots, and adversarial test documents in `fixtures/` are **100% synthetic and explicitly redistributable** (`entitlement="synthetic_redistributable"`).
- No proprietary datasets, paid market-data feeds, copyrighted broker research, or real credentials are included anywhere in this repository.
- External reference sites (`https://www.londonstockexchange.com/news`, `https://www.fca.org.uk/markets/primary-markets`) are listed purely as domain references; live scraping or API integration requires verifying current terms of use, licensing, and FCA regulatory obligations.

## 2. Timestamp, Currency, and Rounding Semantics
- **Timezone:** All timestamps (`published_at_utc`, `ingested_at_utc`, `as_of_utc`, `generated_at_utc`) are strictly UTC ISO-8601 (`YYYY-MM-DDTHH:MM:SSZ`). Naive timestamps without timezone offsets are rejected with `ValueError`.
- **Currencies:** UK financial statements are represented in `GBP_m` (millions of pounds sterling); LSE share prices and dividends per share are quoted in `GBX` (pence sterling) and converted to `GBP` using exact `Decimal("0.01")`.
- **Rounding:** `ROUND_HALF_EVEN` (bankers' rounding) is applied consistently across all derived figures (`0.01` for GBP millions and percentage points; `0.0001` for multiples and ratios; `0.000001` for GBP cost tracking).
- **Conflict Threshold:** Cross-source numeric figures for the same issuer, fiscal period, and metric differing by more than `0.5%` relative variance (`conflict_rel_threshold = 0.005`) are automatically flagged as unresolved `SourceConflict` records.

## 3. Prototype Scope and Limitations
- **Not Investment Advice / No Brokerage Execution:** This repository is a reproducible engineering prototype demonstrating multi-agent orchestration, point-in-time rigor, and adversarial controls. It does not issue buy/sell recommendations or connect to any brokerage or execution venue.
- **Deterministic Local Agents by Default:** To guarantee zero-secret, deterministic offline execution and reproducible evaluation rubrics, the default agents use deterministic extraction, pure-Python TF-IDF retrieval, and exact `Decimal` formulas. Optional LLM adapters can be wired behind the same structured `Claim` + `ClaimValidator` + `PromptInjectionScanner` boundaries without relaxing any verification invariants.
- **Single-Currency Statement Scope:** Financial statements are assumed to be reported in GBP; multi-currency reporting issuers (e.g., USD-reporting FTSE 100 companies) would require an additional point-in-time FX translation table.
