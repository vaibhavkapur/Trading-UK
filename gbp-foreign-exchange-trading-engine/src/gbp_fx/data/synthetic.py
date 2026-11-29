from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import math
from pathlib import Path
import random
from typing import Dict, List, Optional, Tuple

from gbp_fx.calendar import LONDON_TZ, classify_session, is_fx_weekend_closed
from gbp_fx.models import (
    FXCandle,
    QuoteType,
    ReferenceRate,
    SessionName,
    ensure_utc,
    format_utc,
    get_pair_spec,
    parse_utc,
    quantize_rate,
)


def _session_spread_factor(session: SessionName) -> float:
    if session == SessionName.LONDON_NY_OVERLAP:
        return 0.85
    if session in (SessionName.LONDON, SessionName.NEW_YORK):
        return 1.0
    if session == SessionName.TOKYO:
        return 1.35
    if session == SessionName.SYDNEY:
        return 1.65
    if session == SessionName.ROLLOVER_WINDOW:
        return 2.40
    return 1.50


def generate_synthetic_fx_fixtures(
    output_dir: Path,
    seed: int = 42,
    start_date: str = "2023-01-02",
    end_date: str = "2024-12-31",
) -> Dict[str, object]:
    """Deterministically generate synthetic bid/ask 4H FX bars and indicative reference rates.

    Produces:
      - executable_candles.csv : 4H UTC bid/ask bars for GBP/USD, EUR/GBP, GBP/JPY
                                 (including realistic session spread variation, vol shocks,
                                 US/UK DST transitions, and 3 deliberate missing-price gaps).
      - reference_rates.csv    : Daily 16:00 Europe/London synthetic BoE-style fixing rates
                                 explicitly tagged QuoteType.REFERENCE (non-executable).
      - cross_quotes.csv       : Daily consistent EUR/USD, USD/JPY, EUR/JPY executable snapshots
                                 for triangular cross-rate verification.
      - metadata.json          : Provenance, licence, revision, dataset hash, and conventions.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)

    start_utc = datetime.fromisoformat(start_date).replace(tzinfo=timezone.utc)
    end_utc = datetime.fromisoformat(end_date).replace(hour=20, tzinfo=timezone.utc)

    # Build 4-hour UTC timestamps excluding global FX weekend closures
    timestamps: List[datetime] = []
    cur = start_utc
    while cur <= end_utc:
        if not is_fx_weekend_closed(cur):
            timestamps.append(cur)
        cur += timedelta(hours=4)

    # Regime-driven synthetic mid-price processes for GBP/USD, EUR/GBP, GBP/JPY
    pair_params = {
        "GBP/USD": {
            "init": 1.2150,
            "base_spread_pips": 0.9,
            "bar_vol": 0.0024,
            "trend_amp": 0.00055,
            "trend_period": 260,
            "mr_strength": 0.004,
            "anchor": 1.2650,
        },
        "EUR/GBP": {
            "init": 0.8820,
            "base_spread_pips": 1.0,
            "bar_vol": 0.0014,
            "trend_amp": 0.00020,
            "trend_period": 340,
            "mr_strength": 0.018,
            "anchor": 0.8580,
        },
        "GBP/JPY": {
            "init": 161.50,
            "base_spread_pips": 1.9,
            "bar_vol": 0.0031,
            "trend_amp": 0.00085,
            "trend_period": 290,
            "mr_strength": 0.003,
            "anchor": 182.00,
        },
    }

    # Deliberate missing-price timestamps (for testing missing-price fill protection)
    missing_indices = {
        "GBP/USD": {180},
        "EUR/GBP": {420},
        "GBP/JPY": {690},
    }

    mids: Dict[str, float] = {p: cfg["init"] for p, cfg in pair_params.items()}
    vol_state: Dict[str, float] = {p: 1.0 for p in pair_params}
    candles_rows: List[Dict[str, str]] = []
    reference_rows: List[Dict[str, str]] = []
    cross_rows: List[Dict[str, str]] = []
    seen_fixing_dates: set = set()

    for idx, ts in enumerate(timestamps):
        session = classify_session(ts)
        sess_factor = _session_spread_factor(session)
        # Shared macro GBP factor so GBP/USD, EUR/GBP, and GBP/JPY move coherently
        gbp_macro_shock = rng.gauss(0.0, 0.0011)
        # Periodic macro risk-off event widens spreads briefly
        news_spike = 2.6 if (idx % 145 == 72) else 1.0

        bar_mids_close: Dict[str, Decimal] = {}
        bar_bids_close: Dict[str, Decimal] = {}
        bar_asks_close: Dict[str, Decimal] = {}

        for pair, cfg in pair_params.items():
            spec = get_pair_spec(pair)
            is_missing = idx in missing_indices.get(pair, set())

            # AR(1) volatility clustering
            vol_state[pair] = max(0.65, min(2.4, 0.90 * vol_state[pair] + 0.10 * (1.0 + abs(rng.gauss(0.0, 0.6)))))
            eff_vol = cfg["bar_vol"] * vol_state[pair] * (1.35 if news_spike > 1.0 else 1.0)

            open_mid = mids[pair]
            # Drift: sinusoidal macro cycle + mean reversion toward anchor
            cycle_drift = cfg["trend_amp"] * math.sin(2.0 * math.pi * idx / cfg["trend_period"])
            mr_pull = cfg["mr_strength"] * (math.log(cfg["anchor"]) - math.log(open_mid))
            # EUR/GBP moves inversely to GBP strength
            gbp_sign = -0.65 if pair == "EUR/GBP" else (0.75 if pair == "GBP/USD" else 0.85)
            log_ret = cycle_drift + mr_pull + gbp_sign * gbp_macro_shock + rng.gauss(0.0, eff_vol)

            close_mid = open_mid * math.exp(log_ret)
            # Keep prices within realistic bounds
            if pair == "GBP/USD":
                close_mid = max(1.08, min(1.45, close_mid))
            elif pair == "EUR/GBP":
                close_mid = max(0.78, min(0.95, close_mid))
            elif pair == "GBP/JPY":
                close_mid = max(145.0, min(215.0, close_mid))

            intrabar_range = abs(rng.gauss(0.0, eff_vol * 0.75))
            high_mid = max(open_mid, close_mid) * (1.0 + intrabar_range)
            low_mid = min(open_mid, close_mid) * (1.0 - intrabar_range)
            mids[pair] = close_mid

            # Realistic session- and volatility-dependent bid/ask spread
            pip = float(spec.pip_size)
            spread_pips = cfg["base_spread_pips"] * sess_factor * (0.75 + 0.35 * vol_state[pair]) * news_spike
            half_spread = 0.5 * spread_pips * pip

            bid_o = quantize_rate(Decimal(str(open_mid - half_spread)), pair)
            ask_o = quantize_rate(Decimal(str(open_mid + half_spread)), pair)
            bid_h = quantize_rate(Decimal(str(high_mid - half_spread)), pair)
            ask_h = quantize_rate(Decimal(str(high_mid + half_spread)), pair)
            bid_l = quantize_rate(Decimal(str(low_mid - half_spread)), pair)
            ask_l = quantize_rate(Decimal(str(low_mid + half_spread)), pair)
            bid_c = quantize_rate(Decimal(str(close_mid - half_spread)), pair)
            ask_c = quantize_rate(Decimal(str(close_mid + half_spread)), pair)

            # Guarantee strict OHLC and bid <= ask invariants after rounding
            if ask_o <= bid_o:
                ask_o = bid_o + spec.pip_size
            if ask_c <= bid_c:
                ask_c = bid_c + spec.pip_size
            bid_h = max(bid_h, bid_o, bid_c)
            bid_l = min(bid_l, bid_o, bid_c)
            ask_h = max(ask_h, ask_o, ask_c, bid_h + spec.pip_size)
            ask_l = min(ask_l, ask_o, ask_c)
            if ask_l <= bid_l:
                ask_l = bid_l + spec.pip_size

            bar_mids_close[pair] = (bid_c + ask_c) / Decimal("2")
            bar_bids_close[pair] = bid_c
            bar_asks_close[pair] = ask_c

            candles_rows.append(
                {
                    "pair": pair,
                    "timestamp_utc": format_utc(ts),
                    "bid_open": "" if is_missing else str(bid_o),
                    "bid_high": "" if is_missing else str(bid_h),
                    "bid_low": "" if is_missing else str(bid_l),
                    "bid_close": "" if is_missing else str(bid_c),
                    "ask_open": "" if is_missing else str(ask_o),
                    "ask_high": "" if is_missing else str(ask_h),
                    "ask_low": "" if is_missing else str(ask_l),
                    "ask_close": "" if is_missing else str(ask_c),
                    "quote_type": QuoteType.EXECUTABLE.value,
                    "source": "synthetic_fx_v1",
                    "revision": "r1",
                    "licence": "SYNTHETIC-CC0-1.0",
                    "is_missing": "true" if is_missing else "false",
                }
            )

        # Daily 16:00 Europe/London fixing snapshot -> Reference-only rates & cross-check quotes
        london_dt = ts.astimezone(LONDON_TZ)
        if london_dt.hour in (15, 16, 17) and london_dt.date() not in seen_fixing_dates:
            seen_fixing_dates.add(london_dt.date())
            fix_london = datetime(
                london_dt.year,
                london_dt.month,
                london_dt.day,
                16,
                0,
                tzinfo=LONDON_TZ,
            )
            fix_utc = ensure_utc(fix_london)

            for pair in ("GBP/USD", "EUR/GBP", "GBP/JPY"):
                reference_rows.append(
                    {
                        "pair": pair,
                        "timestamp_utc": format_utc(fix_utc),
                        "rate": str(quantize_rate(bar_mids_close[pair], pair)),
                        "quote_type": QuoteType.REFERENCE.value,
                        "source": "synthetic_boe_fixing_v1",
                        "revision": "r1",
                        "licence": "SYNTHETIC-CC0-1.0",
                    }
                )

            # Consistent triangular cross-quotes:
            # EUR/USD = EUR/GBP * GBP/USD
            # USD/JPY = GBP/JPY / GBP/USD
            # EUR/JPY = EUR/GBP * GBP/JPY
            eur_usd_mid = bar_mids_close["EUR/GBP"] * bar_mids_close["GBP/USD"]
            usd_jpy_mid = bar_mids_close["GBP/JPY"] / bar_mids_close["GBP/USD"]
            eur_jpy_mid = bar_mids_close["EUR/GBP"] * bar_mids_close["GBP/JPY"]

            for cpair, cmid, half_sp in (
                ("EUR/USD", eur_usd_mid, Decimal("0.00004")),
                ("USD/JPY", usd_jpy_mid, Decimal("0.005")),
                ("EUR/JPY", eur_jpy_mid, Decimal("0.008")),
            ):
                cbid = quantize_rate(cmid - half_sp, cpair)
                cask = quantize_rate(cmid + half_sp, cpair)
                cross_rows.append(
                    {
                        "pair": cpair,
                        "timestamp_utc": format_utc(ts),
                        "bid": str(cbid),
                        "ask": str(cask),
                        "quote_type": QuoteType.EXECUTABLE.value,
                        "source": "synthetic_fx_cross_v1",
                        "revision": "r1",
                        "licence": "SYNTHETIC-CC0-1.0",
                    }
                )

    candles_path = output_dir / "executable_candles.csv"
    with candles_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=[
                "pair",
                "timestamp_utc",
                "bid_open",
                "bid_high",
                "bid_low",
                "bid_close",
                "ask_open",
                "ask_high",
                "ask_low",
                "ask_close",
                "quote_type",
                "source",
                "revision",
                "licence",
                "is_missing",
            ],
        )
        writer.writeheader()
        writer.writerows(candles_rows)

    ref_path = output_dir / "reference_rates.csv"
    with ref_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=[
                "pair",
                "timestamp_utc",
                "rate",
                "quote_type",
                "source",
                "revision",
                "licence",
            ],
        )
        writer.writeheader()
        writer.writerows(reference_rows)

    cross_path = output_dir / "cross_quotes.csv"
    with cross_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=[
                "pair",
                "timestamp_utc",
                "bid",
                "ask",
                "quote_type",
                "source",
                "revision",
                "licence",
            ],
        )
        writer.writeheader()
        writer.writerows(cross_rows)

    # Compute deterministic dataset hash across all generated CSV payloads
    hasher = hashlib.sha256()
    for path in (candles_path, ref_path, cross_path):
        hasher.update(path.read_bytes())
    dataset_hash = hasher.hexdigest()[:16]

    metadata = {
        "dataset_name": "synth_gbp_fx_4h",
        "dataset_hash": dataset_hash,
        "seed": seed,
        "is_synthetic": True,
        "licence": "SYNTHETIC-CC0-1.0",
        "source": "synthetic_fx_v1",
        "revision": "r1",
        "as_of_utc": format_utc(timestamps[-1]),
        "start_utc": format_utc(timestamps[0]),
        "end_utc": format_utc(timestamps[-1]),
        "bar_interval": "4H_UTC",
        "pairs": ["GBP/USD", "EUR/GBP", "GBP/JPY"],
        "cross_verification_pairs": ["EUR/USD", "USD/JPY", "EUR/JPY"],
        "executable_rows": len(candles_rows),
        "missing_rows": sum(1 for r in candles_rows if r["is_missing"] == "true"),
        "reference_rows": len(reference_rows),
        "cross_rows": len(cross_rows),
        "adjustment_convention": "unadjusted_spot_bid_ask_separate_rollover",
        "timestamp_semantics": "bar_open_utc_iso8601_Z",
        "disclaimer": (
            "100% synthetic FX data for offline engineering verification only. "
            "Reference rates are strictly non-executable."
        ),
    }
    (output_dir / "metadata.json").write_text(
        json.dumps(metadata, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return metadata


def load_boe_reference_csv(
    csv_path: Path,
    pair: str,
    licence: str = "USER-SUPPLIED-PERMITTED-REFERENCE",
    revision: str = "imported-r1",
) -> List[ReferenceRate]:
    """Load an optional user-supplied Bank of England daily spot fixing CSV.

    Every record imported through this loader is unconditionally tagged
    `QuoteType.REFERENCE` so execution paths never mistake Bank of England
    indicative fixing rates for tradable bid/ask quotes.

    Expected CSV columns: `Date` (DD Mon YY or YYYY-MM-DD) and a numeric rate column.
    """
    spec = get_pair_spec(pair)
    records: List[ReferenceRate] = []
    with csv_path.open("r", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames or len(reader.fieldnames) < 2:
            raise ValueError("BoE reference CSV must contain at least Date and rate columns")
        date_col = reader.fieldnames[0]
        rate_col = reader.fieldnames[1]
        for row in reader:
            raw_date = (row.get(date_col) or "").strip()
            raw_rate = (row.get(rate_col) or "").strip()
            if not raw_date or not raw_rate or raw_rate in (".", "N/A", "nan"):
                continue
            dt: Optional[datetime] = None
            for fmt in ("%Y-%m-%d", "%d %b %y", "%d %b %Y"):
                try:
                    parsed = datetime.strptime(raw_date, fmt)
                    # BoE daily spot rates are 16:00 London time fixings
                    dt = ensure_utc(
                        datetime(parsed.year, parsed.month, parsed.day, 16, 0, tzinfo=LONDON_TZ)
                    )
                    break
                except ValueError:
                    continue
            if dt is None:
                dt = parse_utc(raw_date)
            records.append(
                ReferenceRate(
                    pair=spec.symbol,
                    timestamp_utc=dt,
                    rate=quantize_rate(Decimal(raw_rate), spec.symbol),
                    source="bank_of_england_iadb_reference",
                    revision=revision,
                    licence=licence,
                    quote_type=QuoteType.REFERENCE,
                )
            )
    return records
