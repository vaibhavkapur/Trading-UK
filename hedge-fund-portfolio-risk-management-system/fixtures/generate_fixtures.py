#!/usr/bin/env python3
"""Deterministic synthetic fixture generator for the Hedge Fund Risk System.

Generates:
- fixtures/positions.json
- fixtures/market_snapshot.json
- fixtures/historical_returns.csv

All outputs are 100% synthetic, reproducible (fixed RNG seed), and safe to commit.
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import math
import random
from pathlib import Path
from typing import Dict, List

SEED = 20260615
SNAPSHOT_DATE = dt.date(2026, 6, 15)
SNAPSHOT_TS = "2026-06-15T16:30:00+01:00"
TRADING_DAYS = 260


def _business_days(end_date: dt.date, count: int) -> List[dt.date]:
    days: List[dt.date] = []
    cur = end_date
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur)
        cur -= dt.timedelta(days=1)
    days.reverse()
    return days


def generate_all(output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)

    positions_payload = {
        "schema_version": "1.0.0",
        "fund_id": "THAMES_MA_LS_SYNTH",
        "as_of_date": SNAPSHOT_DATE.isoformat(),
        "as_of_timestamp": SNAPSHOT_TS,
        "base_currency": "GBP",
        "cash_balances": [
            {"currency": "GBP", "amount": "7450000.00"},
            {"currency": "USD", "amount": "-1500000.00"},
            {"currency": "EUR", "amount": "1800000.00"},
        ],
        "positions": [
            {
                "instrument_id": "AZN.L",
                "name": "AstraZeneca PLC",
                "asset_class": "equity",
                "sector": "Healthcare",
                "region": "UK",
                "currency": "GBP",
                "quantity": "42000",
                "contract_multiplier": "1",
                "is_nonlinear": False,
                "strategy_book": "UK_CORE_LS",
            },
            {
                "instrument_id": "SHEL.L",
                "name": "Shell PLC",
                "asset_class": "equity",
                "sector": "Energy",
                "region": "UK",
                "currency": "GBP",
                "quantity": "140000",
                "contract_multiplier": "1",
                "is_nonlinear": False,
                "strategy_book": "UK_CORE_LS",
            },
            {
                "instrument_id": "HSBA.L",
                "name": "HSBC Holdings PLC",
                "asset_class": "equity",
                "sector": "Financials",
                "region": "UK",
                "currency": "GBP",
                "quantity": "420000",
                "contract_multiplier": "1",
                "is_nonlinear": False,
                "strategy_book": "UK_CORE_LS",
            },
            {
                "instrument_id": "BARC.L",
                "name": "Barclays PLC",
                "asset_class": "equity",
                "sector": "Financials",
                "region": "UK",
                "currency": "GBP",
                "quantity": "-1100000",
                "contract_multiplier": "1",
                "is_nonlinear": False,
                "strategy_book": "UK_CORE_LS",
            },
            {
                "instrument_id": "VOD.L",
                "name": "Vodafone Group PLC",
                "asset_class": "equity",
                "sector": "Telecoms",
                "region": "UK",
                "currency": "GBP",
                "quantity": "-2600000",
                "contract_multiplier": "1",
                "is_nonlinear": False,
                "strategy_book": "UK_CORE_LS",
            },
            {
                "instrument_id": "MSFT.US",
                "name": "Microsoft Corp",
                "asset_class": "equity",
                "sector": "Technology",
                "region": "US",
                "currency": "USD",
                "quantity": "11500",
                "contract_multiplier": "1",
                "is_nonlinear": False,
                "strategy_book": "GLOBAL_TECH_LS",
            },
            {
                "instrument_id": "NVDA.US",
                "name": "NVIDIA Corp",
                "asset_class": "equity",
                "sector": "Technology",
                "region": "US",
                "currency": "USD",
                "quantity": "26000",
                "contract_multiplier": "1",
                "is_nonlinear": False,
                "strategy_book": "GLOBAL_TECH_LS",
            },
            {
                "instrument_id": "TSLA.US",
                "name": "Tesla Inc",
                "asset_class": "equity",
                "sector": "Consumer Discretionary",
                "region": "US",
                "currency": "USD",
                "quantity": "-12000",
                "contract_multiplier": "1",
                "is_nonlinear": False,
                "strategy_book": "GLOBAL_TECH_LS",
            },
            {
                "instrument_id": "ASML.AS",
                "name": "ASML Holding NV",
                "asset_class": "equity",
                "sector": "Technology",
                "region": "EU",
                "currency": "EUR",
                "quantity": "3800",
                "contract_multiplier": "1",
                "is_nonlinear": False,
                "strategy_book": "GLOBAL_TECH_LS",
            },
            {
                "instrument_id": "UKT_425_2034",
                "name": "UK Gilt 4.25% 2034",
                "asset_class": "rates",
                "sector": "UK Sovereign",
                "region": "UK",
                "currency": "GBP",
                "quantity": "6000000",
                "contract_multiplier": "0.01",
                "is_nonlinear": False,
                "strategy_book": "MACRO_RATES",
            },
            {
                "instrument_id": "UST_450_2034",
                "name": "US Treasury 4.50% 2034",
                "asset_class": "rates",
                "sector": "US Sovereign",
                "region": "US",
                "currency": "USD",
                "quantity": "-4500000",
                "contract_multiplier": "0.01",
                "is_nonlinear": False,
                "strategy_book": "MACRO_RATES",
            },
            {
                "instrument_id": "UKX_DEC26_P8000",
                "name": "FTSE 100 Dec-26 8000 Put",
                "asset_class": "equity_option",
                "sector": "Index Hedge",
                "region": "UK",
                "currency": "GBP",
                "quantity": "100",
                "contract_multiplier": "10",
                "is_nonlinear": True,
                "strategy_book": "TAIL_HEDGE",
            },
        ],
    }

    market_snapshot = {
        "schema_version": "1.0.0",
        "as_of_date": SNAPSHOT_DATE.isoformat(),
        "as_of_timestamp": SNAPSHOT_TS,
        "base_currency": "GBP",
        "fx_rates_to_gbp": {
            "GBP": {"rate": "1.000000", "timestamp": SNAPSHOT_TS, "source": "SYNTH_WM_REUTERS"},
            "USD": {"rate": "0.785000", "timestamp": "2026-06-15T16:15:00+01:00", "source": "SYNTH_WM_REUTERS"},
            "EUR": {"rate": "0.852000", "timestamp": "2026-06-15T16:15:00+01:00", "source": "SYNTH_WM_REUTERS"},
        },
        "quotes": {
            "AZN.L": {
                "price": "118.50",
                "currency": "GBP",
                "timestamp": "2026-06-15T16:28:00+01:00",
                "adv_units": "2100000",
                "bid_ask_bps": 4.0,
                "modified_duration": 0.0,
                "delta": 1.0,
                "gamma": 0.0,
                "underlying_price": "118.50",
                "factor_betas": {"UK_EQUITY": 0.85, "US_EQUITY": 0.15, "EU_EQUITY": 0.05, "TECH_GROWTH": 0.05},
            },
            "SHEL.L": {
                "price": "27.40",
                "currency": "GBP",
                "timestamp": "2026-06-15T16:28:00+01:00",
                "adv_units": "9500000",
                "bid_ask_bps": 3.5,
                "modified_duration": 0.0,
                "delta": 1.0,
                "gamma": 0.0,
                "underlying_price": "27.40",
                "factor_betas": {"UK_EQUITY": 1.05, "US_EQUITY": 0.10, "EU_EQUITY": 0.10, "TECH_GROWTH": -0.10},
            },
            "HSBA.L": {
                "price": "7.25",
                "currency": "GBP",
                "timestamp": "2026-06-15T16:28:00+01:00",
                "adv_units": "18000000",
                "bid_ask_bps": 5.0,
                "modified_duration": 0.0,
                "delta": 1.0,
                "gamma": 0.0,
                "underlying_price": "7.25",
                "factor_betas": {"UK_EQUITY": 1.15, "US_EQUITY": 0.10, "EU_EQUITY": 0.10, "TECH_GROWTH": -0.05},
            },
            "BARC.L": {
                "price": "2.35",
                "currency": "GBP",
                "timestamp": "2026-06-15T16:28:00+01:00",
                "adv_units": "35000000",
                "bid_ask_bps": 6.0,
                "modified_duration": 0.0,
                "delta": 1.0,
                "gamma": 0.0,
                "underlying_price": "2.35",
                "factor_betas": {"UK_EQUITY": 1.30, "US_EQUITY": 0.10, "EU_EQUITY": 0.15, "TECH_GROWTH": -0.05},
            },
            "VOD.L": {
                "price": "0.72",
                "currency": "GBP",
                "timestamp": "2026-06-15T16:28:00+01:00",
                "adv_units": "45000000",
                "bid_ask_bps": 8.0,
                "modified_duration": 0.0,
                "delta": 1.0,
                "gamma": 0.0,
                "underlying_price": "0.72",
                "factor_betas": {"UK_EQUITY": 0.75, "US_EQUITY": 0.05, "EU_EQUITY": 0.15, "TECH_GROWTH": 0.00},
            },
            "MSFT.US": {
                "price": "425.00",
                "currency": "USD",
                "timestamp": "2026-06-15T16:25:00+01:00",
                "adv_units": "21000000",
                "bid_ask_bps": 2.0,
                "modified_duration": 0.0,
                "delta": 1.0,
                "gamma": 0.0,
                "underlying_price": "425.00",
                "factor_betas": {"UK_EQUITY": 0.10, "US_EQUITY": 1.05, "EU_EQUITY": 0.05, "TECH_GROWTH": 1.15},
            },
            "NVDA.US": {
                "price": "128.00",
                "currency": "USD",
                "timestamp": "2026-06-15T16:25:00+01:00",
                "adv_units": "42000000",
                "bid_ask_bps": 3.0,
                "modified_duration": 0.0,
                "delta": 1.0,
                "gamma": 0.0,
                "underlying_price": "128.00",
                "factor_betas": {"UK_EQUITY": 0.10, "US_EQUITY": 1.45, "EU_EQUITY": 0.05, "TECH_GROWTH": 1.75},
            },
            "TSLA.US": {
                "price": "245.00",
                "currency": "USD",
                "timestamp": "2026-06-15T16:25:00+01:00",
                "adv_units": "65000000",
                "bid_ask_bps": 4.0,
                "modified_duration": 0.0,
                "delta": 1.0,
                "gamma": 0.0,
                "underlying_price": "245.00",
                "factor_betas": {"UK_EQUITY": 0.05, "US_EQUITY": 1.60, "EU_EQUITY": 0.05, "TECH_GROWTH": 1.50},
            },
            "ASML.AS": {
                "price": "840.00",
                "currency": "EUR",
                "timestamp": "2026-06-15T16:20:00+01:00",
                "adv_units": "550000",
                "bid_ask_bps": 5.5,
                "modified_duration": 0.0,
                "delta": 1.0,
                "gamma": 0.0,
                "underlying_price": "840.00",
                "factor_betas": {"UK_EQUITY": 0.10, "US_EQUITY": 0.35, "EU_EQUITY": 1.10, "TECH_GROWTH": 1.40},
            },
            "UKT_425_2034": {
                "price": "98.50",
                "currency": "GBP",
                "timestamp": "2026-06-15T16:15:00+01:00",
                "adv_units": "42000000",
                "bid_ask_bps": 6.0,
                "modified_duration": 7.2,
                "delta": 1.0,
                "gamma": 0.0,
                "underlying_price": "98.50",
                "factor_betas": {"UK_RATES_BP": -0.00072},
            },
            "UST_450_2034": {
                "price": "96.40",
                "currency": "USD",
                "timestamp": "2026-06-15T16:15:00+01:00",
                "adv_units": "85000000",
                "bid_ask_bps": 3.0,
                "modified_duration": 7.5,
                "delta": 1.0,
                "gamma": 0.0,
                "underlying_price": "96.40",
                "factor_betas": {"US_RATES_BP": -0.00075},
            },
            "UKX_DEC26_P8000": {
                "price": "145.00",
                "currency": "GBP",
                "timestamp": "2026-06-15T16:29:00+01:00",
                "adv_units": "70",
                "bid_ask_bps": 45.0,
                "modified_duration": 0.0,
                "delta": -0.28,
                "gamma": 0.00035,
                "underlying_price": "8200.00",
                "factor_betas": {"UK_EQUITY": -1.0},
            },
        },
    }

    (output_dir / "positions.json").write_text(
        json.dumps(positions_payload, indent=2) + "\n", encoding="utf-8"
    )
    (output_dir / "market_snapshot.json").write_text(
        json.dumps(market_snapshot, indent=2) + "\n", encoding="utf-8"
    )

    # Generate 260 trading days of correlated synthetic GBP-basis returns
    rng = random.Random(SEED)
    dates = _business_days(SNAPSHOT_DATE, TRADING_DAYS)
    instruments = [p["instrument_id"] for p in positions_payload["positions"]]

    # Idiosyncratic daily volatilities
    idio_vol: Dict[str, float] = {
        "AZN.L": 0.0110,
        "SHEL.L": 0.0115,
        "HSBA.L": 0.0105,
        "BARC.L": 0.0145,
        "VOD.L": 0.0125,
        "MSFT.US": 0.0095,
        "NVDA.US": 0.0210,
        "TSLA.US": 0.0260,
        "ASML.AS": 0.0155,
        "UKT_425_2034": 0.0022,
        "UST_450_2034": 0.0020,
        "UKX_DEC26_P8000": 0.0250,
    }

    quote_map = market_snapshot["quotes"]
    rows: List[Dict[str, str]] = []

    for idx, day in enumerate(dates):
        # Occasional tail regime day (e.g., fat tails / volatility cluster)
        regime_scale = 2.4 if idx in (42, 118, 189, 231) else 1.0

        # Common latent macro/market shocks
        z_global = rng.gauss(0.0, 1.0) * regime_scale
        f_uk_eq = 0.0065 * z_global + 0.0055 * rng.gauss(0.0, 1.0) * regime_scale
        f_us_eq = 0.0075 * z_global + 0.0060 * rng.gauss(0.0, 1.0) * regime_scale
        f_eu_eq = 0.0070 * z_global + 0.0055 * rng.gauss(0.0, 1.0) * regime_scale
        f_tech = 0.0050 * z_global + 0.0085 * rng.gauss(0.0, 1.0) * regime_scale
        # Rates in bps (negative correlation with risk-off on normal days, positive on inflation shock idx 189)
        rate_sign = -1.0 if idx == 189 else 0.35
        f_uk_rates_bp = (rate_sign * 4.5 * z_global + 5.5 * rng.gauss(0.0, 1.0)) * regime_scale
        f_us_rates_bp = (rate_sign * 4.0 * z_global + 5.0 * rng.gauss(0.0, 1.0)) * regime_scale
        # FX returns (foreign currency vs GBP: positive means GBP weakened)
        fx_usd = (-0.0025 * z_global + 0.0045 * rng.gauss(0.0, 1.0)) * regime_scale
        fx_eur = (-0.0012 * z_global + 0.0032 * rng.gauss(0.0, 1.0)) * regime_scale

        row: Dict[str, str] = {
            "date": day.isoformat(),
            "FX_USD_GBP": f"{fx_usd:.8f}",
            "FX_EUR_GBP": f"{fx_eur:.8f}",
        }

        for inst in instruments:
            q = quote_map[inst]
            betas = q["factor_betas"]
            ccy = q["currency"]
            fx_ret = fx_usd if ccy == "USD" else (fx_eur if ccy == "EUR" else 0.0)

            if inst == "UKX_DEC26_P8000":
                # Nonlinear put option return proxy: delta * dS + 0.5 * gamma * dS^2 relative to option price
                s0 = float(q["underlying_price"])
                opt_p0 = float(q["price"])
                ds = s0 * f_uk_eq
                delta_pnl = float(q["delta"]) * ds
                gamma_pnl = 0.5 * float(q["gamma"]) * (ds ** 2)
                opt_ret = (delta_pnl + gamma_pnl) / opt_p0 + rng.gauss(0.0, idio_vol[inst])
                # Option value cannot fall below -95% in a single day
                total_ret = max(-0.95, opt_ret)
            else:
                local_ret = (
                    betas.get("UK_EQUITY", 0.0) * f_uk_eq
                    + betas.get("US_EQUITY", 0.0) * f_us_eq
                    + betas.get("EU_EQUITY", 0.0) * f_eu_eq
                    + betas.get("TECH_GROWTH", 0.0) * f_tech
                    + betas.get("UK_RATES_BP", 0.0) * f_uk_rates_bp
                    + betas.get("US_RATES_BP", 0.0) * f_us_rates_bp
                    + rng.gauss(0.0, idio_vol[inst])
                )
                # Compounded GBP total return = (1 + r_local)*(1 + r_fx) - 1
                total_ret = (1.0 + local_ret) * (1.0 + fx_ret) - 1.0
                if not math.isfinite(total_ret):
                    total_ret = 0.0

            row[inst] = f"{total_ret:.8f}"

        rows.append(row)

    fieldnames = ["date", "FX_USD_GBP", "FX_EUR_GBP"] + instruments
    with (output_dir / "historical_returns.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    generate_all(Path(__file__).resolve().parent)
    print("Generated synthetic fixtures successfully.")
