"""Deterministic synthetic LSE UK equity fixture generator.

Generates 100% synthetic, redistributable fixtures under `fixtures/` designed to test:
- GBX (pence) vs GBP (pounds) exchange quoting and exact market cap normalization
- Active effective date bounds (IPO after historical date, delisted before current date)
- Fresh vs stale quotes (and degraded vs recovered feeds for failure/recovery drills)
- Point-in-time financial statements with RNS publication timestamps, restatements,
  unpublished future filings, missing filings, and negative earnings (null-safe ratios)
- 75 trading days of synthetic OHLCV history (with one newly listed equity having short history)

All prices, financials, and volumes are synthetic educational figures — not live market data.
"""

from __future__ import annotations

import csv
import json
import math
import random
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Dict, List

DEFAULT_CURRENT_AS_OF = "2026-03-10T15:30:00Z"
DEFAULT_HISTORICAL_AS_OF = "2026-01-10T15:30:00Z"
DEFAULT_LICENCE = "SYNTHETIC-OFFLINE-CC0-DEMO"


def _trading_days(end_date: date, count: int) -> List[date]:
    days: List[date] = []
    cursor = end_date
    while len(days) < count:
        if cursor.weekday() < 5:  # Mon-Fri
            days.append(cursor)
        cursor -= timedelta(days=1)
    days.reverse()
    return days


def _q2(val: float) -> str:
    return str(Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _q4(val: float) -> str:
    return str(Decimal(str(val)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))


def generate_all_fixtures(output_dir: Path, seed: int = 20260310) -> Dict[str, Any]:
    """Generate deterministic synthetic LSE fixtures in `output_dir`."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)

    # Universe specification: mix of FTSE 100 (GBX), FTSE 250 (GBX), AIM (GBX),
    # GBP-quoted LSE ETF & Investment Trust, delisted equity, recent IPO, stale quote,
    # loss-making AIM biotech, and no-filing company.
    specs: List[Dict[str, Any]] = [
        {
            "isin": "GB00BP6MXD84",
            "mic": "XLON",
            "ticker": "SHEL.L",
            "name": "Shell Synthetic Energy plc",
            "ccy": "GBX",
            "sector": "Energy",
            "segment": "FTSE 100",
            "eff_from": "2010-01-04",
            "eff_to": None,
            "shares": 6_100_000_000,
            "start_price": 2520.0,
            "drift_60d": 0.0014,
            "daily_vol": 0.013,
            "base_vol": 9_200_000,
            "rel_vol_today": 1.25,
            "quote_age_s": 45,
            "rev_gbp": 215_000_000_000,
            "ni_gbp": 16_200_000_000,
            "ebitda_gbp": 42_500_000_000,
            "equity_gbp": 148_000_000_000,
            "debt_gbp": 61_000_000_000,
            "cash_gbp": 31_000_000_000,
            "dps_gbp": 1.12,
        },
        {
            "isin": "GB0009895292",
            "mic": "XLON",
            "ticker": "AZN.L",
            "name": "Astra Synthetic Pharma plc",
            "ccy": "GBX",
            "sector": "Healthcare",
            "segment": "FTSE 100",
            "eff_from": "2010-01-04",
            "eff_to": None,
            "shares": 1_550_000_000,
            "start_price": 10800.0,
            "drift_60d": 0.0020,
            "daily_vol": 0.012,
            "base_vol": 2_100_000,
            "rel_vol_today": 1.65,
            "quote_age_s": 30,
            "rev_gbp": 41_000_000_000,
            "ni_gbp": 7_400_000_000,
            "ebitda_gbp": 13_200_000_000,
            "equity_gbp": 33_500_000_000,
            "debt_gbp": 24_000_000_000,
            "cash_gbp": 6_200_000_000,
            "dps_gbp": 2.45,
        },
        {
            "isin": "GB0005405286",
            "mic": "XLON",
            "ticker": "HSBA.L",
            "name": "HSBC Synthetic Holdings plc",
            "ccy": "GBX",
            "sector": "Financials",
            "segment": "FTSE 100",
            "eff_from": "2010-01-04",
            "eff_to": None,
            "shares": 18_200_000_000,
            "start_price": 665.0,
            "drift_60d": 0.0013,
            "daily_vol": 0.011,
            "base_vol": 22_000_000,
            "rel_vol_today": 1.12,
            "quote_age_s": 60,
            "rev_gbp": 52_000_000_000,
            "ni_gbp": 17_800_000_000,
            "ebitda_gbp": 23_500_000_000,
            "equity_gbp": 146_000_000_000,
            "debt_gbp": 74_000_000_000,
            "cash_gbp": 62_000_000_000,
            "dps_gbp": 0.48,
        },
        {
            "isin": "GB00B10RZP78",
            "mic": "XLON",
            "ticker": "ULVR.L",
            "name": "Unilever Synthetic Consumer plc",
            "ccy": "GBX",
            "sector": "Consumer Staples",
            "segment": "FTSE 100",
            "eff_from": "2010-01-04",
            "eff_to": None,
            "shares": 2_490_000_000,
            "start_price": 4520.0,
            "drift_60d": 0.0007,
            "daily_vol": 0.009,
            "base_vol": 3_400_000,
            "rel_vol_today": 0.95,
            "quote_age_s": 110,
            "rev_gbp": 51_500_000_000,
            "ni_gbp": 6_450_000_000,
            "ebitda_gbp": 10_900_000_000,
            "equity_gbp": 18_200_000_000,
            "debt_gbp": 24_800_000_000,
            "cash_gbp": 4_100_000_000,
            "dps_gbp": 1.52,
        },
        {
            "isin": "GB0007980591",
            "mic": "XLON",
            "ticker": "BP.L",
            "name": "BP Synthetic Resources plc",
            "ccy": "GBX",
            "sector": "Energy",
            "segment": "FTSE 100",
            "eff_from": "2010-01-04",
            "eff_to": None,
            "shares": 16_000_000_000,
            "start_price": 425.0,
            "drift_60d": -0.0005,
            "daily_vol": 0.015,
            "base_vol": 28_000_000,
            "rel_vol_today": 1.05,
            "quote_age_s": 75,
            "rev_gbp": 152_000_000_000,
            "ni_gbp": 7_100_000_000,
            "ebitda_gbp": 27_400_000_000,
            "equity_gbp": 64_000_000_000,
            "debt_gbp": 46_000_000_000,
            "cash_gbp": 25_000_000_000,
            "dps_gbp": 0.24,
        },
        {
            "isin": "GB0031348658",
            "mic": "XLON",
            "ticker": "BARC.L",
            "name": "Barclays Synthetic Bank plc",
            "ccy": "GBX",
            "sector": "Financials",
            "segment": "FTSE 100",
            "eff_from": "2010-01-04",
            "eff_to": None,
            "shares": 14_500_000_000,
            "start_price": 225.0,
            "drift_60d": 0.0024,
            "daily_vol": 0.016,
            "base_vol": 36_000_000,
            "rel_vol_today": 1.80,
            "quote_age_s": 25,
            "rev_gbp": 26_500_000_000,
            "ni_gbp": 5_300_000_000,
            "ebitda_gbp": 8_900_000_000,
            "equity_gbp": 61_000_000_000,
            "debt_gbp": 42_000_000_000,
            "cash_gbp": 35_000_000_000,
            "dps_gbp": 0.095,
            "has_restatement": True,
        },
        {
            "isin": "GB00B63H8491",
            "mic": "XLON",
            "ticker": "RR.L",
            "name": "Rolls Synthetic Aerospace plc",
            "ccy": "GBX",
            "sector": "Industrials",
            "segment": "FTSE 100",
            "eff_from": "2010-01-04",
            "eff_to": None,
            "shares": 8_420_000_000,
            "start_price": 485.0,
            "drift_60d": 0.0031,
            "daily_vol": 0.018,
            "base_vol": 24_000_000,
            "rel_vol_today": 1.92,
            "quote_age_s": 18,
            "rev_gbp": 17_800_000_000,
            "ni_gbp": 2_250_000_000,
            "ebitda_gbp": 3_400_000_000,
            "equity_gbp": 4_900_000_000,
            "debt_gbp": 5_200_000_000,
            "cash_gbp": 4_800_000_000,
            "dps_gbp": 0.06,
        },
        {
            "isin": "GB0007188757",
            "mic": "XLON",
            "ticker": "RIO.L",
            "name": "Rio Synthetic Mining plc",
            "ccy": "GBX",
            "sector": "Materials",
            "segment": "FTSE 100",
            "eff_from": "2010-01-04",
            "eff_to": None,
            "shares": 1_620_000_000,
            "start_price": 4820.0,
            "drift_60d": 0.0010,
            "daily_vol": 0.014,
            "base_vol": 2_800_000,
            "rel_vol_today": 1.15,
            "quote_age_s": 55,
            "rev_gbp": 43_000_000_000,
            "ni_gbp": 8_600_000_000,
            "ebitda_gbp": 18_400_000_000,
            "equity_gbp": 45_000_000_000,
            "debt_gbp": 11_200_000_000,
            "cash_gbp": 7_900_000_000,
            "dps_gbp": 3.15,
        },
        {
            "isin": "GB00BLGZ9862",
            "mic": "XLON",
            "ticker": "TSCO.L",
            "name": "Tesco Synthetic Retail plc",
            "ccy": "GBX",
            "sector": "Consumer Staples",
            "segment": "FTSE 100",
            "eff_from": "2010-01-04",
            "eff_to": None,
            "shares": 6_850_000_000,
            "start_price": 335.0,
            "drift_60d": 0.0016,
            "daily_vol": 0.010,
            "base_vol": 14_500_000,
            "rel_vol_today": 1.32,
            "quote_age_s": 90,
            "rev_gbp": 68_200_000_000,
            "ni_gbp": 1_950_000_000,
            "ebitda_gbp": 4_850_000_000,
            "equity_gbp": 12_400_000_000,
            "debt_gbp": 14_100_000_000,
            "cash_gbp": 4_200_000_000,
            "dps_gbp": 0.132,
        },
        {
            "isin": "GB00B0SWJX34",
            "mic": "XLON",
            "ticker": "LSEG.L",
            "name": "London Exchange Synthetic Group plc",
            "ccy": "GBX",
            "sector": "Financials",
            "segment": "FTSE 100",
            "eff_from": "2010-01-04",
            "eff_to": None,
            "shares": 530_000_000,
            "start_price": 9850.0,
            "drift_60d": 0.0019,
            "daily_vol": 0.011,
            "base_vol": 980_000,
            "rel_vol_today": 1.40,
            "quote_age_s": 40,
            "rev_gbp": 8_650_000_000,
            "ni_gbp": 1_720_000_000,
            "ebitda_gbp": 4_120_000_000,
            "equity_gbp": 24_500_000_000,
            "debt_gbp": 9_400_000_000,
            "cash_gbp": 3_100_000_000,
            "dps_gbp": 1.28,
        },
        {
            "isin": "GB0004544929",
            "mic": "XLON",
            "ticker": "IMB.L",
            "name": "Imperial Synthetic Brands plc",
            "ccy": "GBX",
            "sector": "Tobacco",
            "segment": "FTSE 100",
            "eff_from": "2010-01-04",
            "eff_to": None,
            "shares": 850_000_000,
            "start_price": 2180.0,
            "drift_60d": 0.0015,
            "daily_vol": 0.011,
            "base_vol": 2_200_000,
            "rel_vol_today": 1.08,
            "quote_age_s": 120,
            "rev_gbp": 32_400_000_000,
            "ni_gbp": 2_420_000_000,
            "ebitda_gbp": 4_180_000_000,
            "equity_gbp": 6_200_000_000,
            "debt_gbp": 9_600_000_000,
            "cash_gbp": 1_300_000_000,
            "dps_gbp": 1.54,
        },
        {
            "isin": "GB00BVYVFW23",
            "mic": "XLON",
            "ticker": "AUTO.L",
            "name": "Auto Synthetic Trader Group plc",
            "ccy": "GBX",
            "sector": "Technology",
            "segment": "FTSE 100",
            "eff_from": "2015-03-19",
            "eff_to": None,
            "shares": 895_000_000,
            "start_price": 765.0,
            "drift_60d": 0.0018,
            "daily_vol": 0.013,
            "base_vol": 2_500_000,
            "rel_vol_today": 1.58,
            "quote_age_s": 50,
            "rev_gbp": 610_000_000,
            "ni_gbp": 295_000_000,
            "ebitda_gbp": 390_000_000,
            "equity_gbp": 540_000_000,
            "debt_gbp": 85_000_000,
            "cash_gbp": 45_000_000,
            "dps_gbp": 0.102,
        },
        {
            "isin": "GB00B1722W11",
            "mic": "AIMX",
            "ticker": "JET2.L",
            "name": "Jet2 Synthetic Leisure plc",
            "ccy": "GBX",
            "sector": "Consumer Discretionary",
            "segment": "AIM",
            "eff_from": "2012-06-01",
            "eff_to": None,
            "shares": 215_000_000,
            "start_price": 1340.0,
            "drift_60d": 0.0017,
            "daily_vol": 0.019,
            "base_vol": 580_000,
            "rel_vol_today": 1.44,
            "quote_age_s": 140,
            "rev_gbp": 6_400_000_000,
            "ni_gbp": 410_000_000,
            "ebitda_gbp": 760_000_000,
            "equity_gbp": 1_550_000_000,
            "debt_gbp": 1_450_000_000,
            "cash_gbp": 2_800_000_000,
            "dps_gbp": 0.15,
        },
        # GBP-quoted LSE instruments (NOT pence!) — critical GBX vs GBP normalization test
        {
            "isin": "IE0005042456",
            "mic": "XLON",
            "ticker": "ISF.L",
            "name": "UK Large Cap Synthetic Core ETF",
            "ccy": "GBP",
            "sector": "Index Fund",
            "segment": "ETF",
            "eff_from": "2010-01-04",
            "eff_to": None,
            "shares": 1_250_000_000,
            "start_price": 8.10,
            "drift_60d": 0.0012,
            "daily_vol": 0.008,
            "base_vol": 1_850_000,
            "rel_vol_today": 1.18,
            "quote_age_s": 35,
            "rev_gbp": None,
            "ni_gbp": None,
            "ebitda_gbp": None,
            "equity_gbp": 10_600_000_000,
            "debt_gbp": 0,
            "cash_gbp": 120_000_000,
            "dps_gbp": 0.31,
        },
        {
            "isin": "GB0007826091",
            "mic": "XLON",
            "ticker": "SMIT.L",
            "name": "Scottish Synthetic Growth Trust plc",
            "ccy": "GBP",
            "sector": "Financials",
            "segment": "FTSE 250",
            "eff_from": "2010-01-04",
            "eff_to": None,
            "shares": 620_000_000,
            "start_price": 13.80,
            "drift_60d": 0.0015,
            "daily_vol": 0.012,
            "base_vol": 920_000,
            "rel_vol_today": 1.22,
            "quote_age_s": 65,
            "rev_gbp": 890_000_000,
            "ni_gbp": 640_000_000,
            "ebitda_gbp": 710_000_000,
            "equity_gbp": 9_400_000_000,
            "debt_gbp": 1_100_000_000,
            "cash_gbp": 350_000_000,
            "dps_gbp": 0.44,
        },
        # Loss-making AIM biotech (negative earnings & EBITDA -> null-safe P/E and EV/EBITDA)
        {
            "isin": "GB00SYNTHBIO01",
            "mic": "AIMX",
            "ticker": "LOSS.L",
            "name": "Thames Synthetic Biotech plc",
            "ccy": "GBX",
            "sector": "Healthcare",
            "segment": "AIM",
            "eff_from": "2021-04-12",
            "eff_to": None,
            "shares": 180_000_000,
            "start_price": 145.0,
            "drift_60d": 0.0022,
            "daily_vol": 0.032,
            "base_vol": 420_000,
            "rel_vol_today": 1.72,
            "quote_age_s": 85,
            "rev_gbp": 18_000_000,
            "ni_gbp": -42_000_000,
            "ebitda_gbp": -36_000_000,
            "equity_gbp": 95_000_000,
            "debt_gbp": 12_000_000,
            "cash_gbp": 64_000_000,
            "dps_gbp": 0.0,
        },
        # Stale quote instrument (> 900s old) — must never qualify as current data
        {
            "isin": "GB00SYNTHSTL02",
            "mic": "XLON",
            "ticker": "STAL.L",
            "name": "StaleFeed Synthetic Industrials plc",
            "ccy": "GBX",
            "sector": "Industrials",
            "segment": "FTSE 250",
            "eff_from": "2018-01-08",
            "eff_to": None,
            "shares": 310_000_000,
            "start_price": 920.0,
            "drift_60d": 0.0025,
            "daily_vol": 0.014,
            "base_vol": 1_500_000,
            "rel_vol_today": 2.10,
            "quote_age_s": 7200,  # 2 hours stale!
            "rev_gbp": 2_100_000_000,
            "ni_gbp": 240_000_000,
            "ebitda_gbp": 410_000_000,
            "equity_gbp": 1_250_000_000,
            "debt_gbp": 380_000_000,
            "cash_gbp": 190_000_000,
            "dps_gbp": 0.28,
        },
        # Recent IPO (short OHLCV history, no published annual filing yet, active only after 2026-02-26)
        {
            "isin": "GB00SYNTHIPO03",
            "mic": "XLON",
            "ticker": "NEWT.L",
            "name": "NewTech UK Synthetic Cloud plc",
            "ccy": "GBX",
            "sector": "Technology",
            "segment": "FTSE 250",
            "eff_from": "2026-02-26",
            "eff_to": None,
            "shares": 260_000_000,
            "start_price": 410.0,
            "drift_60d": 0.0040,
            "daily_vol": 0.021,
            "base_vol": 1_200_000,
            "rel_vol_today": 1.35,
            "quote_age_s": 40,
            "history_days": 8,
            "skip_fundamentals": True,
        },
        # Delisted instrument (effective_to = 2026-01-20) — active on historical replay, inactive on current date
        {
            "isin": "GB00SYNTHDEL04",
            "mic": "XLON",
            "ticker": "DARK.L",
            "name": "Darktrace Synthetic Legacy plc",
            "ccy": "GBX",
            "sector": "Technology",
            "segment": "FTSE 250",
            "eff_from": "2021-04-30",
            "eff_to": "2026-01-20",
            "shares": 700_000_000,
            "start_price": 560.0,
            "drift_60d": 0.0008,
            "daily_vol": 0.015,
            "base_vol": 3_100_000,
            "rel_vol_today": 1.0,
            "quote_age_s": 45,
            "rev_gbp": 540_000_000,
            "ni_gbp": 98_000_000,
            "ebitda_gbp": 145_000_000,
            "equity_gbp": 460_000_000,
            "debt_gbp": 40_000_000,
            "cash_gbp": 210_000_000,
            "dps_gbp": 0.0,
        },
    ]

    as_of_dt = datetime(2026, 3, 10, 15, 30, 0, tzinfo=timezone.utc)
    hist_as_of_dt = datetime(2026, 1, 10, 15, 30, 0, tzinfo=timezone.utc)
    all_days = _trading_days(date(2026, 3, 10), 75)

    instruments_out: List[Dict[str, Any]] = []
    quotes_out: List[Dict[str, Any]] = []
    ohlcv_rows: List[Dict[str, Any]] = []
    fundamentals_rows: List[Dict[str, Any]] = []

    for spec in specs:
        instruments_out.append(
            {
                "isin": spec["isin"],
                "mic": spec["mic"],
                "ticker": spec["ticker"],
                "name": spec["name"],
                "exchange_currency": spec["ccy"],
                "sector": spec["sector"],
                "segment": spec["segment"],
                "effective_from": spec["eff_from"],
                "effective_to": spec["eff_to"],
                "shares_outstanding": spec["shares"],
                "source": "SYNTHETIC_LSE_REFDATA",
                "revision": "rev-2026.03.10",
                "licence": DEFAULT_LICENCE,
            }
        )

        # Generate deterministic daily OHLCV bars
        history_days = int(spec.get("history_days", len(all_days)))
        eff_to = date.fromisoformat(spec["eff_to"]) if spec["eff_to"] else None
        inst_days = [d for d in all_days[-history_days:] if eff_to is None or d <= eff_to]

        price = float(spec["start_price"])
        last_close = price
        hist_close = price
        for idx, td in enumerate(inst_days):
            shock = rng.gauss(spec["drift_60d"], spec["daily_vol"])
            # Ensure strong positive drift remains visible in final 20 trading days
            if idx >= len(inst_days) - 22 and spec["drift_60d"] > 0.0012:
                shock = abs(shock) * 0.55 + spec["drift_60d"] * 1.4
            open_p = price
            close_p = max(0.25 if spec["ccy"] == "GBP" else 5.0, open_p * math.exp(shock))
            high_p = max(open_p, close_p) * (1.0 + abs(rng.gauss(0.004, 0.003)))
            low_p = min(open_p, close_p) * max(0.85, 1.0 - abs(rng.gauss(0.004, 0.003)))
            vol_mult = max(0.45, rng.gauss(1.0, 0.18))
            vol = int(spec["base_vol"] * vol_mult)

            # Bar timestamp at LSE close (16:30 UTC) except today's bar at 15:25 UTC
            bar_ts = (
                datetime(td.year, td.month, td.day, 15, 25, 0, tzinfo=timezone.utc)
                if td == date(2026, 3, 10)
                else datetime(td.year, td.month, td.day, 16, 30, 0, tzinfo=timezone.utc)
            )
            ohlcv_rows.append(
                {
                    "isin": spec["isin"],
                    "ticker": spec["ticker"],
                    "trade_date": td.isoformat(),
                    "bar_timestamp": bar_ts.isoformat().replace("+00:00", "Z"),
                    "currency": spec["ccy"],
                    "open_native": _q4(open_p) if spec["ccy"] == "GBP" else _q2(open_p),
                    "high_native": _q4(high_p) if spec["ccy"] == "GBP" else _q2(high_p),
                    "low_native": _q4(low_p) if spec["ccy"] == "GBP" else _q2(low_p),
                    "close_native": _q4(close_p) if spec["ccy"] == "GBP" else _q2(close_p),
                    "volume": vol,
                    "adjustment_factor": "1.000000",
                    "source": "SYNTHETIC_LSE_OHLCV",
                    "revision": "r1",
                    "licence": DEFAULT_LICENCE,
                }
            )
            price = close_p
            last_close = close_p
            if td <= hist_as_of_dt.date():
                hist_close = close_p

        # Current quote snapshot (2026-03-10)
        if eff_to is None or eff_to >= as_of_dt.date():
            q_ts = as_of_dt - timedelta(seconds=int(spec["quote_age_s"]))
            half_spread = last_close * 0.0006
            quotes_out.append(
                {
                    "isin": spec["isin"],
                    "ticker": spec["ticker"],
                    "quote_timestamp": q_ts.isoformat().replace("+00:00", "Z"),
                    "currency": spec["ccy"],
                    "price_native": _q4(last_close) if spec["ccy"] == "GBP" else _q2(last_close),
                    "bid_native": _q4(last_close - half_spread)
                    if spec["ccy"] == "GBP"
                    else _q2(last_close - half_spread),
                    "ask_native": _q4(last_close + half_spread)
                    if spec["ccy"] == "GBP"
                    else _q2(last_close + half_spread),
                    "volume": int(spec["base_vol"] * spec["rel_vol_today"]),
                    "source": "SYNTHETIC_LSE_L1_FEED",
                    "revision": "q-20260310-1530",
                    "licence": DEFAULT_LICENCE,
                }
            )

        # Historical quote snapshot (2026-01-10) for reproducible historical replay
        eff_from = date.fromisoformat(spec["eff_from"])
        if eff_from <= hist_as_of_dt.date() and (eff_to is None or eff_to >= hist_as_of_dt.date()):
            hq_ts = hist_as_of_dt - timedelta(seconds=60)
            half_spread = hist_close * 0.0007
            quotes_out.append(
                {
                    "isin": spec["isin"],
                    "ticker": spec["ticker"],
                    "quote_timestamp": hq_ts.isoformat().replace("+00:00", "Z"),
                    "currency": spec["ccy"],
                    "price_native": _q4(hist_close) if spec["ccy"] == "GBP" else _q2(hist_close),
                    "bid_native": _q4(hist_close - half_spread)
                    if spec["ccy"] == "GBP"
                    else _q2(hist_close - half_spread),
                    "ask_native": _q4(hist_close + half_spread)
                    if spec["ccy"] == "GBP"
                    else _q2(hist_close + half_spread),
                    "volume": int(spec["base_vol"] * 1.05),
                    "source": "SYNTHETIC_LSE_L1_ARCHIVE",
                    "revision": "q-20260110-1530",
                    "licence": DEFAULT_LICENCE,
                }
            )

        # Point-in-time Financial Statements:
        # 1) FY2024 published 2025-02-20T07:00:00Z (visible on both 2026-01-10 and 2026-03-10)
        # 2) FY2025 published 2026-02-18T07:00:00Z (visible on 2026-03-10, INVISIBLE on 2026-01-10!)
        # 3) For BARC.L: FY2025 revision 2 restatement published 2026-03-02T07:00:00Z
        # 4) For AZN.L & SHEL.L: Unpublished Q1 2026 filing dated 2026-04-28T07:00:00Z (FUTURE — always blocked on 2026-03-10!)
        if spec.get("skip_fundamentals"):
            continue

        def _scale_opt(val: Any, factor: float) -> Any:
            if val is None:
                return None
            return str(Decimal(str(val)) * Decimal(str(factor)))

        # FY2024
        fundamentals_rows.append(
            {
                "filing_id": f"RNS-{spec['ticker'].split('.')[0]}-FY2024-R1",
                "isin": spec["isin"],
                "ticker": spec["ticker"],
                "period_end": "2024-12-31",
                "published_at": "2025-02-20T07:00:00Z",
                "revision": 1,
                "currency": "GBP",
                "revenue_gbp": _scale_opt(spec["rev_gbp"], 0.94),
                "net_income_gbp": _scale_opt(spec["ni_gbp"], 0.91),
                "ebitda_gbp": _scale_opt(spec["ebitda_gbp"], 0.93),
                "total_equity_gbp": _scale_opt(spec["equity_gbp"], 0.96),
                "total_debt_gbp": _scale_opt(spec["debt_gbp"], 1.03),
                "cash_and_equivalents_gbp": _scale_opt(spec["cash_gbp"], 0.95),
                "shares_outstanding": spec["shares"],
                "dividends_per_share_gbp": _q4(spec["dps_gbp"] * 0.94)
                if spec["dps_gbp"] is not None
                else None,
                "source": "SYNTHETIC_RNS_FILINGS",
                "licence": DEFAULT_LICENCE,
            }
        )

        # FY2025 (published Feb 18, 2026 — after historical replay date Jan 10, 2026!)
        fundamentals_rows.append(
            {
                "filing_id": f"RNS-{spec['ticker'].split('.')[0]}-FY2025-R1",
                "isin": spec["isin"],
                "ticker": spec["ticker"],
                "period_end": "2025-12-31",
                "published_at": "2026-02-18T07:00:00Z",
                "revision": 1,
                "currency": "GBP",
                "revenue_gbp": str(spec["rev_gbp"]) if spec["rev_gbp"] is not None else None,
                "net_income_gbp": str(spec["ni_gbp"]) if spec["ni_gbp"] is not None else None,
                "ebitda_gbp": str(spec["ebitda_gbp"]) if spec["ebitda_gbp"] is not None else None,
                "total_equity_gbp": str(spec["equity_gbp"])
                if spec["equity_gbp"] is not None
                else None,
                "total_debt_gbp": str(spec["debt_gbp"]) if spec["debt_gbp"] is not None else None,
                "cash_and_equivalents_gbp": str(spec["cash_gbp"])
                if spec["cash_gbp"] is not None
                else None,
                "shares_outstanding": spec["shares"],
                "dividends_per_share_gbp": _q4(spec["dps_gbp"])
                if spec["dps_gbp"] is not None
                else None,
                "source": "SYNTHETIC_RNS_FILINGS",
                "licence": DEFAULT_LICENCE,
            }
        )

        # Restatement example for BARC.L
        if spec.get("has_restatement"):
            fundamentals_rows.append(
                {
                    "filing_id": "RNS-BARC-FY2025-R2",
                    "isin": spec["isin"],
                    "ticker": spec["ticker"],
                    "period_end": "2025-12-31",
                    "published_at": "2026-03-02T07:00:00Z",
                    "revision": 2,
                    "currency": "GBP",
                    "revenue_gbp": str(spec["rev_gbp"] + 400_000_000),
                    "net_income_gbp": str(spec["ni_gbp"] + 250_000_000),
                    "ebitda_gbp": str(spec["ebitda_gbp"] + 300_000_000),
                    "total_equity_gbp": str(spec["equity_gbp"] + 250_000_000),
                    "total_debt_gbp": str(spec["debt_gbp"]),
                    "cash_and_equivalents_gbp": str(spec["cash_gbp"]),
                    "shares_outstanding": spec["shares"],
                    "dividends_per_share_gbp": _q4(spec["dps_gbp"]),
                    "source": "SYNTHETIC_RNS_FILINGS",
                    "licence": DEFAULT_LICENCE,
                }
            )

        # Future unpublished filing (2026-04-28T07:00:00Z) for AZN.L and SHEL.L
        if spec["ticker"] in ("AZN.L", "SHEL.L"):
            fundamentals_rows.append(
                {
                    "filing_id": f"RNS-{spec['ticker'].split('.')[0]}-Q12026-FUTURE",
                    "isin": spec["isin"],
                    "ticker": spec["ticker"],
                    "period_end": "2026-03-31",
                    "published_at": "2026-04-28T07:00:00Z",
                    "revision": 1,
                    "currency": "GBP",
                    "revenue_gbp": _scale_opt(spec["rev_gbp"], 1.35),
                    "net_income_gbp": _scale_opt(spec["ni_gbp"], 1.50),
                    "ebitda_gbp": _scale_opt(spec["ebitda_gbp"], 1.40),
                    "total_equity_gbp": _scale_opt(spec["equity_gbp"], 1.15),
                    "total_debt_gbp": str(spec["debt_gbp"]),
                    "cash_and_equivalents_gbp": _scale_opt(spec["cash_gbp"], 1.25),
                    "shares_outstanding": spec["shares"],
                    "dividends_per_share_gbp": _q4(spec["dps_gbp"] * 1.25),
                    "source": "SYNTHETIC_RNS_FILINGS",
                    "licence": DEFAULT_LICENCE,
                }
            )

    # Write instruments.json
    (output_dir / "instruments.json").write_text(
        json.dumps(
            {
                "metadata": {
                    "schema_version": "1.0.0",
                    "licence": DEFAULT_LICENCE,
                    "generated_seed": seed,
                    "note": "100% synthetic LSE equity fixtures for offline demonstration.",
                },
                "instruments": instruments_out,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    # Write quotes.json
    (output_dir / "quotes.json").write_text(
        json.dumps(
            {
                "metadata": {
                    "schema_version": "1.0.0",
                    "licence": DEFAULT_LICENCE,
                    "default_as_of": DEFAULT_CURRENT_AS_OF,
                    "historical_as_of": DEFAULT_HISTORICAL_AS_OF,
                },
                "quotes": quotes_out,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    # Write degraded quotes fixture for failure/recovery drill
    degraded_quotes: List[Dict[str, Any]] = []
    for q in quotes_out:
        if q["quote_timestamp"].startswith("2026-03-10"):
            copy = dict(q)
            if copy["ticker"] in ("SHEL.L", "AZN.L", "HSBA.L", "RR.L"):
                # Simulates market data vendor lag (45 minutes stale)
                copy["quote_timestamp"] = "2026-03-10T14:45:00Z"
                copy["source"] = "SYNTHETIC_LSE_DEGRADED_FEED"
            elif copy["ticker"] == "BARC.L":
                # Simulates corrupt negative price packet
                copy["price_native"] = "-250.00"
                copy["source"] = "SYNTHETIC_LSE_DEGRADED_FEED"
            elif copy["ticker"] == "RIO.L":
                # Simulates unsupported currency tag injection
                copy["currency"] = "USD"
                copy["source"] = "SYNTHETIC_LSE_DEGRADED_FEED"
            degraded_quotes.append(copy)
        else:
            degraded_quotes.append(q)

    (output_dir / "failure_recovery_quotes.json").write_text(
        json.dumps(
            {
                "metadata": {
                    "schema_version": "1.0.0",
                    "licence": DEFAULT_LICENCE,
                    "scenario": "degraded_vendor_feed_stale_corrupt_currency",
                },
                "quotes": degraded_quotes,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    # Write ohlcv_daily.csv
    fieldnames = [
        "isin",
        "ticker",
        "trade_date",
        "bar_timestamp",
        "currency",
        "open_native",
        "high_native",
        "low_native",
        "close_native",
        "volume",
        "adjustment_factor",
        "source",
        "revision",
        "licence",
    ]
    with (output_dir / "ohlcv_daily.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(ohlcv_rows)

    # Write fundamentals.jsonl
    with (output_dir / "fundamentals.jsonl").open("w", encoding="utf-8") as fh:
        for row in fundamentals_rows:
            fh.write(json.dumps(row) + "\n")

    return {
        "instruments": len(instruments_out),
        "quotes": len(quotes_out),
        "degraded_quotes": len(degraded_quotes),
        "ohlcv_rows": len(ohlcv_rows),
        "fundamentals_rows": len(fundamentals_rows),
    }


if __name__ == "__main__":
    summary = generate_all_fixtures(Path("fixtures"))
    print(json.dumps(summary, indent=2))
