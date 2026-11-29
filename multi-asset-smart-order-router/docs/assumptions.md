# Modelling Assumptions & Conventions

## 1. Numeric Precision & Rounding

- **Scaled Integer Representation (`Fixed6`)**: All prices, notionals, fees, and FX rates are stored as `i64` scaled by `10^6` (`1.000000 = 1_000_000`). Multiplications and divisions promote to `i128` before rounding back to `i64`.
- **Basis Points (`Bps`)**: Stored as integer hundredths of a basis point (`1 bps = 100 ppm = 10^-4`). This allows exact representation of sub-bps institutional schedules (e.g., `0.45 bps` = `45 ppm`, `0.08 bps` = `8 ppm`).
- **Conservative Rounding Policy**:
  - Buy-side gross conversions, variable taker/clearing fees, stamp duty, fixed ticket fee amortization, and latency penalties round **`Ceil`** (worst-case cost).
  - Sell-side gross FX conversions round **`Floor`** (worst-case proceeds), while sell-side fees round **`Ceil`** (subtracted from proceeds).
  - Child order quantities are floored to integer multiples of the instrument's `lot_size`.
  - Child local limit prices align to instrument `tick_size` (`Ceil` for buys, `Floor` for sells).
- **Statistical & Analytics Tolerances**:
  - Implementation shortfall (`IS` in bps) and fill rate percentages are computed in `f64` strictly for post-trade reporting and validated by `scripts/evaluate_baselines.py` with documented tolerances of `1e-4 bps` and `1e-4 %`.

## 2. Currency & Timestamp Semantics

- **Currencies**: Supports `GBP`, `GBX` (pence sterling minor unit; exact `100 GBX = 1.000000 GBP`), `EUR`, and `USD`.
- **FX Spread**: Routing and realized fill economics convert at conservative spot quotes (`ask` for buys, `bid` for sells; inverse pairs divide by `bid` for buys and `ask` for sells). Mid-FX is used only for arrival mid reference and the intentionally naive `NAIVE_BEST_PRICE` baseline.
- **Timestamps**: All timestamps are UTC integer nanoseconds since the Unix epoch (`1970-01-01T00:00:00Z`). All staleness and latency thresholds are expressed in integer microseconds (`us`).

## 3. Fill & Market Microstructure Model

- **Authoritative Venue Matching**: Each venue maintains an independent L2 price-time book (`venue_books`). Incoming aggressive child orders (`IOC`, `FOK`, `LIMIT`) match against live venue depth on arrival after simulated outbound latency (`one_way_latency_us + deterministic_jitter`).
- **Fixed Ticket Fee Accounting**: Fixed per-ticket fees are amortized across `eval_qty` during pre-trade routing evaluation and charged exactly once per child order upon its first fill.
- **Latency Penalty**: The cost model applies a configurable adverse-selection penalty (`0.25 bps/ms` in `configs/default_router.json`) proportional to each venue's nominal one-way latency so lower-latency venues win tie-breaks and marginal cost comparisons.
- **Simplifications / Non-Goals**:
  - No hidden/iceberg liquidity, dark midpoint pegs, or resting passive queue-position modelling; the simulator models aggressive lit liquidity sweeping (`IOC`/`FOK`/`LIMIT` immediate match + cancel remainder).
  - No live exchange protocol encoding (FIX/OUCH/BOE sockets), clearing house settlement feeds, or regulatory best-execution reporting certification.
  - Synthetic fixtures represent illustrative multi-asset books (`UK_EQUITY`, `EU_EQUITY`, `FX_SPOT`, `GOVT_BOND`) and are not calibrated to live venue tick histories.
