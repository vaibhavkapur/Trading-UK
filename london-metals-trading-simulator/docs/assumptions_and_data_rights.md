# Assumptions, Simplifications, and Data Rights

## Exchange & Regulatory Disclaimer

- This simulator is an **original offline engineering prototype** inspired by London Metal Exchange (LME) forward market mechanics.
- It is **not exchange-certified**, does not connect to LMEselect, LME Ring, or LME Clear, and makes no claim of equivalence to official LME contract specifications, margin algorithms (SPAN/VaR), or clearing rules.
- All scenario results and replays are **synthetic and illustrative only** — they must not be interpreted as expected returns, live trading signals, or investment advice.

## Documented Simplifications

1. **Contract Specifications (`fixtures/contracts.json`):**
   - Synthetic symbols `CU_SYN` (25 t/lot), `AL_SYN` (25 t/lot), and `NI_SYN` (6 t/lot) are modeled in USD per metric tonne with simplified tick sizes (`0.50` / `5.00` USD/t) and flat daily synthetic warehouse rent rates.
   - Official exchange contract specifications, warrant delivery grades, and brand lists must be verified from primary exchange documentation (e.g., `https://www.lme.com/en/Metals`) before any production or commercial use.
2. **Prompt-Date Calendar (`src/lme_sim/calendar.py`):**
   - Models Cash as T+2 London business days, daily prompt dates out to 3M, weekly Wednesdays from 3M to 6M, and 3rd Wednesdays from 6M to 15M using a synthetic 2026–2027 London holiday fixture (`fixtures/holidays.json`).
   - Does **not** model US Federal Reserve USD-settlement holiday interactions, special Tom-Next / Cash-Today ring rules, or 27M–123M far-date schedules.
3. **Forward Curve & Spread Sign Convention (`src/lme_sim/market.py`):**
   - Curve interpolation uses linear calendar-day slope from the Cash prompt date quantized to contract `tick_size`.
   - Signed calendar spread is defined as:
     $$\text{spread}(\text{near}, \text{far}) = \text{mid}(\text{far}) - \text{mid}(\text{near})$$
     where positive (`> 0`) denotes **contango** and negative (`< 0`) denotes **backwardation**.
   - `BORROW` = Buy near prompt, Sell far prompt (`+Q near, -Q far`). `LEND` = Sell near prompt, Buy far prompt (`-Q near, +Q far`).
4. **Execution & Legging Model (`src/lme_sim/engine.py`):**
   - Calendar spreads execute leg-by-leg against each prompt's L2 book to demonstrate realistic partial-fill legging risk rather than assuming atomic implied-spread matching.
   - Realized PnL and carry settle directly into cash balance (simplified variation-margin / forward-settlement convention without discounting future cash flows back to Cash).
5. **Carry & Margin Model (`src/lme_sim/ledger.py`):**
   - Long forward positions accrue negative financing (`-notional * r * days/365`) and synthetic warehouse rent (`-tonnes * rent_per_tonne_day * days`); short forward positions accrue positive financing offset without physical rent.
   - Initial margin uses a flat percentage (`10%`) of outright notional plus a `75%` spread offset credit on matched opposite-sign lots within the same metal, scaled by scenario `initial_margin_multiplier`.

## Numerical Precision & Tolerances

| Calculation | Convention / Tolerance |
|---|---|
| Currency & PnL | `Decimal`, quantized to `0.01` USD (`ROUND_HALF_EVEN`) |
| Prices | `Decimal`, quantized to contract `tick_size` |
| Tonnage-to-lot conversion | Explicit `STRICT`, `ROUND_DOWN`, or `ROUND_HALF_UP` |
| Ledger cash reconciliation | Exact tie-out within `0.01` USD (`initial_cash + realized_pnl + carry == cash_balance`) |
| Curve interpolation | Deterministic `Decimal` within `0.01` USD/t prior to tick quantization |
| Timestamps | ISO-8601 UTC (`YYYY-MM-DDTHH:MM:SSZ`); naive timestamps rejected |

## Data Provenance & Rights

All data files in `fixtures/` are original synthetic data generated solely for this repository and tracked in `fixtures/manifest.json`:

- **Source:** Original synthetic fixtures (no proprietary or licensed exchange feeds).
- **As-of timestamp:** `2026-06-15T09:00:00Z`
- **Revision:** `rev-2026-06-15-01`
- **Licence:** MIT / CC0-1.0 (freely redistributable).
- **Redistribution rule:** Never commit licensed vendor data, API keys, brokerage credentials, or proprietary strategy code to this repository.
