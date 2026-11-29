# Modelling Assumptions & Limitations

## 1. Synthetic Market Data & Non-Prediction Disclaimer
- All fixture datasets (`fixtures/xlon_xams_dual_listing.ndjson`, `fixtures/xetr_chix_fragmented.ndjson`) are 100% synthetic and generated deterministically by `src/io/fixtures.rs`.
- Provenance, licence (`CC0-1.0 / MIT`), as-of timestamp, and revision are tracked in `fixtures/metadata.json`.
- Simulation outputs illustrate microstructure cost erosion and latency sensitivity only; they are **not** historical backtests and **must not** be presented as expected live returns.

## 2. Currency, Rounding & Instrument Conventions
- **Economic identity:** Instruments are linked across European venues via ISO 6166 `ISIN` (`GB00BP6MXD84`, `DE0007164600`) and venue ISO 10383 `MIC` (`XLON`, `XAMS`, `XETR`, `CHIX`).
- **Minor currency units:** London Stock Exchange (`XLON`) equity prices are quoted in `GBX` (pence sterling, `0.01 GBP`) and converted via exact division by `100` into `GBP` before FX conversion to the reporting currency (`EUR`).
- **Conservative rounding:**
  - Buy costs, venue fees, FX conversion costs, and buy VWAP round **upward** (`RoundingMode::Ceil`).
  - Sell proceeds and sell VWAP round **downward** (`RoundingMode::Floor`).
  - Headline spread ratios use banker's rounding (`RoundingMode::HalfEven`).

## 3. Fees, Taxes & Settlement Assumptions
- **Venue fees:** Explicit taker/maker fees in basis points plus fixed per-fill clearing/CCP fees in EUR.
- **UK Stamp Duty Reserve Tax (SDRT):** Default configuration (`configs/default_sim.json`) sets `buy_tax_bps = 0.00`, reflecting a recognised market-maker / intermediary SDRT exemption. Non-exempt buyers on `XLON` face `50 bps` SDRT (`buy_tax_bps = "50.00"`), which eliminates virtually all short-horizon cash equity arbitrage on UK-domiciled lines.
- **Cross-venue settlement / CSD transfer:** Dual-listed cross-border arbitrage (e.g., CREST in the UK vs Euroclear Nederland) requires periodic inventory realignment, securities borrow, or multi-pool capital. This simulator approximates that drag as a linear `settlement_transfer_bps` cost per leg rather than simulating full T+1/T+2 settlement queues and stock-loan availability.
- **FX conversion:** Modeled using mid FX quotes with an adverse `half_spread_bps` on each cross-currency leg, plus a staleness check (`max_fx_age_ms`). FX hedging leg execution delay is not modeled as a separate third order book.

## 4. Microstructure & Execution Limitations
- **L2 vs L3 Queue Position:** Books are aggregated Level-2 price levels. FIFO queue competition during order flight is approximated via `queue_erosion_pct_per_ms`, which depletes resting touch liquidity proportionally to flight latency before matching.
- **Adverse Selection:** Modeled parametrically (`adverse_selection_bps_per_ms`) to penalize delayed arrivals when competing flow sweeps mispriced quotes.
- **Order Types:** Primary and unwind legs use `IOC` (or `FOK`) marketable limits; passive maker-taker quoting and resting cancel/replace strategies are out of scope for this initial prototype.
- **Numerical Tolerances:** Statistical summaries (`events_per_sec`, `mean_ns`, Python `capture_pct`, and linear breakeven interpolation) use IEEE-754 `f64` with `1e-6` comparison tolerance in analytics tests.
