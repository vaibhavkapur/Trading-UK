# Daily Portfolio Risk Report — Thames Multi-Asset L/S Master Fund (Synthetic)

- **Status:** `BLOCKED` — Blocked due to incomplete market data: missing_fx=['USD']
- **As-Of Date / Timestamp:** `2026-06-15` (`2026-06-15T16:30:00+01:00`, TZ: `Europe/London`)
- **Base Currency:** `GBP`
- **Correlation ID:** `DEMO-20260615-FAULT-FX`
- **Config Version / Hash:** `1.0.0` / `2431a4378aa03c34`
- **Generated At (UTC):** `2026-11-28T14:49:47.869822+00:00`

## 1. Input Provenance & Data Quality

| Input Artifact | SHA-256 Prefix |
|---|---|
| `historical_returns` | `f4e0f3d06294b3c0` |
| `market_snapshot` | `FAULT_INJECTED_NO_USD_FX` |
| `positions` | `4efd62a360ac2e5c` |
| `stress_scenarios` | `2ac0b7e6b41ca91e` |

### Data Quality Issues

| Severity | Code | Subject | Message |
|---|---|---|---|
| `ERROR` | `MISSING_FX_RATE` | `CASH:USD` | Missing FX rate to convert cash balance in USD to GBP. |
| `ERROR` | `MISSING_FX_RATE` | `MSFT.US` | Missing FX rate USD/GBP for position MSFT.US. |
| `ERROR` | `MISSING_FX_RATE` | `NVDA.US` | Missing FX rate USD/GBP for position NVDA.US. |
| `ERROR` | `MISSING_FX_RATE` | `TSLA.US` | Missing FX rate USD/GBP for position TSLA.US. |
| `ERROR` | `MISSING_FX_RATE` | `UST_450_2034` | Missing FX rate USD/GBP for position UST_450_2034. |

## Report Blocked

Risk analytics were halted due to blocking valuation data errors. Remediate missing prices/FX rates and re-run with a fresh correlation ID.
