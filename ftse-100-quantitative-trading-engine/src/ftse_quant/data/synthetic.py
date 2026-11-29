"""Deterministic synthetic FTSE-like UK large-cap dataset generator & fixture I/O.

All tickers, prices, membership schedules, and corporate actions generated here
are 100% synthetic and explicitly tagged with ``is_synthetic=True`` and
``licence="SYNTHETIC-CC0-1.0"`` so the repository runs completely offline
without paid market-data licences.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
import json
import math
from pathlib import Path
import random
from typing import Dict, List, Optional, Sequence, Tuple

from ftse_quant.models import (
    CURRENCY_GBP,
    CorporateAction,
    CorporateActionType,
    DataProvenance,
    IndexMembership,
    PriceBar,
    Security,
    quantize_price,
)


@dataclass(frozen=True)
class SyntheticDataset:
    """In-memory bundle of synthetic market data and provenance metadata."""

    provenance: DataProvenance
    securities: Tuple[Security, ...]
    memberships: Tuple[IndexMembership, ...]
    corporate_actions: Tuple[CorporateAction, ...]
    price_bars: Tuple[PriceBar, ...]


# Synthetic UK large-cap constituents across major FTSE sectors.
# Tuple format: (ticker, name, sector, base_price_gbp, annual_drift, annual_vol, div_yield, sdrt_eligible)
_SYNTHETIC_UNIVERSE_SPEC: Tuple[Tuple[str, str, str, float, float, float, float, bool], ...] = (
    ("SYN_ASTR", "AstraSynth Pharma plc", "Healthcare", 76.00, 0.12, 0.22, 0.025, True),
    ("SYN_SHLL", "ShellSynth Energy plc", "Energy", 22.50, 0.08, 0.28, 0.042, True),
    ("SYN_HSBK", "HSBC-Synth Holdings plc", "Financials", 5.80, 0.07, 0.25, 0.048, True),
    ("SYN_UNLV", "UniSynth Consumer plc", "Consumer Staples", 43.00, 0.06, 0.18, 0.034, True),
    ("SYN_RIOZ", "RioSynth Mining plc", "Materials", 48.00, 0.09, 0.30, 0.055, True),
    ("SYN_RELX", "RelxSynth Analytics plc", "Industrials", 19.50, 0.14, 0.20, 0.020, True),
    ("SYN_DIAGO", "DiageoSynth Beverages plc", "Consumer Staples", 31.00, 0.05, 0.21, 0.026, True),
    ("SYN_BPET", "BritishSynth Petroleum plc", "Energy", 4.60, 0.06, 0.31, 0.045, True),
    ("SYN_GSKX", "GlaxoSynth Bio plc", "Healthcare", 16.20, 0.04, 0.21, 0.040, True),
    ("SYN_LSEG", "LSE-Synth Group plc", "Financials", 78.00, 0.11, 0.23, 0.015, True),
    ("SYN_BAES", "BAESynth Defence plc", "Industrials", 6.10, 0.15, 0.24, 0.032, True),
    ("SYN_GLEN", "GlenSynth Commodities AG", "Materials", 2.90, 0.10, 0.34, 0.040, False),  # Non-UK SDRT exempt
    ("SYN_LLOY", "LloydsSynth Banking plc", "Financials", 0.58, 0.05, 0.30, 0.045, True),
    ("SYN_BARC", "BarclaysSynth Group plc", "Financials", 1.72, 0.07, 0.32, 0.035, True),
    ("SYN_NGAS", "NationalSynth Grid plc", "Utilities", 9.40, 0.05, 0.17, 0.050, True),
    ("SYN_TESC", "TescoSynth Retail plc", "Consumer Staples", 2.45, 0.07, 0.22, 0.038, True),
    ("SYN_VODF", "VodaSynth Telecom plc", "Telecoms", 1.48, -0.02, 0.26, 0.060, True),
    ("SYN_CPAS", "CompassSynth Services plc", "Industrials", 18.40, 0.10, 0.23, 0.022, True),
    ("SYN_EXPN", "ExperianSynth Data plc", "Technology", 26.50, 0.13, 0.24, 0.016, True),
    ("SYN_PRUD", "PrudentialSynth Life plc", "Financials", 13.80, 0.03, 0.29, 0.024, True),
    # Late entrants (promoted into index on quarterly review dates)
    ("SYN_HALE", "HaleonSynth Health plc", "Healthcare", 3.10, 0.09, 0.20, 0.018, True),
    ("SYN_DARK", "DarkSynth Cyber plc", "Technology", 4.20, 0.16, 0.38, 0.000, True),
    # Historical constituents that experience distress / delisting (survivorship-bias controls)
    ("SYN_CARL", "CarillionSynth Infra plc", "Industrials", 8.50, -0.25, 0.42, 0.020, True),
    ("SYN_DEBN", "DebenSynth Retail plc", "Consumer Staples", 5.40, -0.20, 0.38, 0.015, True),
)


def _easter_sunday(year: int) -> date:
    """Anonymous Gregorian algorithm for Easter Sunday."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def synthetic_lse_holidays(year: int) -> set:
    """Major fixed and Easter UK bank holidays for synthetic LSE calendar."""
    holidays = {
        date(year, 1, 1),
        date(year, 12, 25),
        date(year, 12, 26),
    }
    easter = _easter_sunday(year)
    holidays.add(easter - timedelta(days=2))  # Good Friday
    holidays.add(easter + timedelta(days=1))  # Easter Monday
    return holidays


def generate_trading_calendar(start_date: date, end_date: date) -> List[date]:
    """Generate sorted synthetic LSE trading dates between start_date and end_date."""
    holidays = set()
    for yr in range(start_date.year, end_date.year + 1):
        holidays.update(synthetic_lse_holidays(yr))
    days: List[date] = []
    cur = start_date
    while cur <= end_date:
        if cur.weekday() < 5 and cur not in holidays:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def generate_synthetic_ftse_dataset(
    start_date: date = date(2020, 1, 2),
    end_date: date = date(2024, 12, 31),
    seed: int = 42,
    index_name: str = "SYNTH_FTSE100",
) -> SyntheticDataset:
    """Generate a reproducible synthetic FTSE-like dataset with PIT membership and actions.

    Includes:
    - 24 UK large-cap synthetic equities across 8 sectors
    - Quarterly index additions and demotions (point-in-time membership intervals)
    - 2 delisted constituents (retained historically to eliminate survivorship bias)
    - 3 stock splits (2-for-1, 4-for-1, and 1-for-5 reverse split)
    - Semi-annual cash dividends in GBP
    - 1 SDRT-exempt non-UK constituent (SYN_GLEN)
    """
    rng = random.Random(seed)
    trading_days = generate_trading_calendar(start_date, end_date)
    if len(trading_days) < 260:
        raise ValueError("Synthetic dataset requires at least 260 trading days.")

    def _pick_trading_day(target: date) -> date:
        for d in trading_days:
            if d >= target:
                return d
        return trading_days[-1]

    # Key event dates anchored inside the trading calendar
    split_astr_date = _pick_trading_day(date(2021, 6, 15))
    split_relx_date = _pick_trading_day(date(2022, 9, 12))
    reverse_split_vodf_date = _pick_trading_day(date(2023, 3, 20))

    delist_carl_date = _pick_trading_day(date(2022, 5, 16))
    demote_carl_date = _pick_trading_day(date(2022, 3, 21))
    delist_debn_date = _pick_trading_day(date(2023, 7, 17))
    # SYN_DEBN remains in index until delisting to test forced delisting liquidation
    promote_hale_date = _pick_trading_day(date(2022, 3, 21))
    promote_dark_date = _pick_trading_day(date(2023, 6, 19))
    demote_prud_date = _pick_trading_day(date(2023, 12, 18))
    readd_prud_date = _pick_trading_day(date(2024, 6, 24))

    securities: List[Security] = []
    memberships: List[IndexMembership] = []
    corporate_actions: List[CorporateAction] = []

    delisting_dates: Dict[str, date] = {
        "SYN_CARL": delist_carl_date,
        "SYN_DEBN": delist_debn_date,
    }
    listing_starts: Dict[str, date] = {
        "SYN_HALE": _pick_trading_day(date(2021, 1, 4)),
        "SYN_DARK": _pick_trading_day(date(2022, 1, 4)),
    }

    split_schedule: Dict[Tuple[str, date], Decimal] = {
        ("SYN_ASTR", split_astr_date): Decimal("2"),
        ("SYN_RELX", split_relx_date): Decimal("4"),
        ("SYN_VODF", reverse_split_vodf_date): Decimal("0.2"),  # 1-for-5 reverse split
    }

    for idx, spec in enumerate(_SYNTHETIC_UNIVERSE_SPEC, start=1):
        ticker, name, sector, _base, _drift, _vol, _div_y, sdrt_eligible = spec
        isin = f"GB00SYN{idx:05d}" if sdrt_eligible else f"JE00SYN{idx:05d}"
        listed_from = listing_starts.get(ticker, trading_days[0])
        delisted_on = delisting_dates.get(ticker)
        securities.append(
            Security(
                ticker=ticker,
                name=name,
                sector=sector,
                isin=isin,
                currency=CURRENCY_GBP,
                sdrt_eligible=sdrt_eligible,
                listed_from=listed_from,
                delisted_on=delisted_on,
            )
        )

        # Build point-in-time index membership intervals
        if ticker == "SYN_CARL":
            memberships.append(
                IndexMembership(
                    index_name=index_name,
                    ticker=ticker,
                    effective_from=trading_days[0],
                    effective_to=demote_carl_date,
                    reason="DEMOTED_PRE_DELISTING",
                )
            )
        elif ticker == "SYN_DEBN":
            memberships.append(
                IndexMembership(
                    index_name=index_name,
                    ticker=ticker,
                    effective_from=trading_days[0],
                    effective_to=delist_debn_date,
                    reason="DELISTED_FROM_INDEX",
                )
            )
        elif ticker == "SYN_HALE":
            memberships.append(
                IndexMembership(
                    index_name=index_name,
                    ticker=ticker,
                    effective_from=promote_hale_date,
                    effective_to=None,
                    reason="QUARTERLY_PROMOTION",
                )
            )
        elif ticker == "SYN_DARK":
            memberships.append(
                IndexMembership(
                    index_name=index_name,
                    ticker=ticker,
                    effective_from=promote_dark_date,
                    effective_to=None,
                    reason="QUARTERLY_PROMOTION",
                )
            )
        elif ticker == "SYN_PRUD":
            memberships.append(
                IndexMembership(
                    index_name=index_name,
                    ticker=ticker,
                    effective_from=trading_days[0],
                    effective_to=demote_prud_date,
                    reason="QUARTERLY_DEMOTION",
                )
            )
            memberships.append(
                IndexMembership(
                    index_name=index_name,
                    ticker=ticker,
                    effective_from=readd_prud_date,
                    effective_to=None,
                    reason="QUARTERLY_REPROMOTION",
                )
            )
        else:
            memberships.append(
                IndexMembership(
                    index_name=index_name,
                    ticker=ticker,
                    effective_from=trading_days[0],
                    effective_to=None,
                    reason="INITIAL_CONSTITUENT",
                )
            )

    # Generate shared market factor and sector factors with gentle regime persistence
    dt = 1.0 / 252.0
    sqrt_dt = math.sqrt(dt)
    sectors = sorted({spec[2] for spec in _SYNTHETIC_UNIVERSE_SPEC})
    market_returns: Dict[date, float] = {}
    sector_returns: Dict[str, Dict[date, float]] = {s: {} for s in sectors}
    sector_regime: Dict[str, float] = {s: 0.0 for s in sectors}

    for day_idx, d in enumerate(trading_days):
        # Introduce a realistic mid-period drawdown regime in 2022
        if date(2022, 2, 1) <= d <= date(2022, 10, 15):
            mkt_drift = -0.14
            mkt_vol = 0.22
        else:
            mkt_drift = 0.07
            mkt_vol = 0.14
        mkt_r = mkt_drift * dt + mkt_vol * sqrt_dt * rng.gauss(0.0, 1.0)
        market_returns[d] = mkt_r

        for s in sectors:
            # Slowly rotating sector momentum factor (AR(1) persistence)
            if day_idx % 45 == 0:
                sector_regime[s] = 0.55 * sector_regime[s] + rng.gauss(0.0, 0.10)
            sec_r = sector_regime[s] * dt + 0.09 * sqrt_dt * rng.gauss(0.0, 1.0)
            sector_returns[s][d] = sec_r

    # Simulate raw OHLCV price bars and corporate actions
    price_bars: List[PriceBar] = []

    for spec in _SYNTHETIC_UNIVERSE_SPEC:
        ticker, _name, sector, base_price, ann_drift, ann_vol, div_yield, _sdrt = spec
        listed_from = listing_starts.get(ticker, trading_days[0])
        delisted_on = delisting_dates.get(ticker)

        raw_price = base_price
        beta = 0.85 + rng.uniform(-0.20, 0.30)
        idio_momentum = 0.0
        base_volume = int(rng.uniform(1_500_000, 9_500_000))
        cumulative_split_volume_mult = 1.0

        # Schedule semi-annual ex-div dates (April and October)
        ex_div_dates = set()
        if div_yield > 0:
            for yr in range(start_date.year, end_date.year + 1):
                for month in (4, 10):
                    cand = _pick_trading_day(date(yr, month, 10))
                    if cand >= listed_from and (delisted_on is None or cand < delisted_on):
                        ex_div_dates.add(cand)

        active_days = [
            d
            for d in trading_days
            if d >= listed_from and (delisted_on is None or d <= delisted_on)
        ]

        for i, d in enumerate(active_days):
            # Apply split before open on ex-date
            split_ratio = split_schedule.get((ticker, d))
            if split_ratio is not None:
                raw_price = raw_price / float(split_ratio)
                cumulative_split_volume_mult *= float(split_ratio)
                corporate_actions.append(
                    CorporateAction(
                        ticker=ticker,
                        ex_date=d,
                        action_type=CorporateActionType.SPLIT,
                        ratio=split_ratio,
                        cash_amount_gbp=Decimal("0"),
                        notes=f"Synthetic split ratio {split_ratio}:1",
                    )
                )

            # Apply semi-annual cash dividend drop at open on ex-date
            div_cash = Decimal("0")
            if d in ex_div_dates and i > 0:
                raw_div = raw_price * (div_yield / 2.0)
                div_cash = quantize_price(Decimal(str(max(0.005, raw_div))))
                raw_price = max(0.05, raw_price - float(div_cash))
                pay_date = d + timedelta(days=21)
                corporate_actions.append(
                    CorporateAction(
                        ticker=ticker,
                        ex_date=d,
                        action_type=CorporateActionType.DIVIDEND,
                        ratio=Decimal("1"),
                        cash_amount_gbp=div_cash,
                        pay_date=pay_date,
                        notes="Synthetic semi-annual cash dividend (GBP)",
                    )
                )

            # Persistent idiosyncratic drift component
            if i % 30 == 0:
                idio_momentum = 0.50 * idio_momentum + rng.gauss(0.0, 0.08)

            overnight_shock = (ann_vol * 0.35) * sqrt_dt * rng.gauss(0.0, 1.0)
            open_px = max(0.05, raw_price * math.exp(overnight_shock))

            intraday_r = (
                (ann_drift + idio_momentum - 0.5 * ann_vol * ann_vol) * dt
                + beta * market_returns[d]
                + sector_returns[sector][d]
                + (ann_vol * 0.70) * sqrt_dt * rng.gauss(0.0, 1.0)
            )
            # Clamp extreme synthetic daily jumps to realistic bounds
            intraday_r = max(-0.18, min(0.18, intraday_r))
            close_px = max(0.05, open_px * math.exp(intraday_r))

            # Construct valid OHLC envelope
            spread_hi = abs(rng.gauss(0.0, ann_vol * 0.35 * sqrt_dt))
            spread_lo = abs(rng.gauss(0.0, ann_vol * 0.35 * sqrt_dt))
            high_px = max(open_px, close_px) * (1.0 + spread_hi)
            low_px = max(0.04, min(open_px, close_px) * (1.0 - spread_lo))

            o_dec = quantize_price(Decimal(str(open_px)))
            c_dec = quantize_price(Decimal(str(close_px)))
            h_dec = max(o_dec, c_dec, quantize_price(Decimal(str(high_px))))
            l_dec = min(o_dec, c_dec, quantize_price(Decimal(str(low_px))))
            if l_dec <= Decimal("0"):
                l_dec = Decimal("0.0100")

            vol_jitter = rng.uniform(0.7, 1.45)
            volume = max(10_000, int(base_volume * cumulative_split_volume_mult * vol_jitter))

            price_bars.append(
                PriceBar(
                    ticker=ticker,
                    trading_date=d,
                    open=o_dec,
                    high=h_dec,
                    low=l_dec,
                    close=c_dec,
                    volume=volume,
                    currency=CURRENCY_GBP,
                )
            )
            raw_price = float(c_dec)

            # Emit delisting event on final session
            if delisted_on is not None and d == delisted_on:
                # Realistic cash liquidation / restructuring payout at 95% of final close
                payout = quantize_price(c_dec * Decimal("0.95"))
                corporate_actions.append(
                    CorporateAction(
                        ticker=ticker,
                        ex_date=d,
                        action_type=CorporateActionType.DELISTING,
                        ratio=Decimal("0"),
                        cash_amount_gbp=payout,
                        notes=f"Synthetic delisting cash settlement for {ticker}",
                    )
                )

    provenance = DataProvenance(
        source=f"synthetic-ftse-generator(seed={seed})",
        as_of_utc=f"{end_date.isoformat()}T16:30:00Z",
        revision=f"v1.0-seed{seed}",
        licence="SYNTHETIC-CC0-1.0",
        currency=CURRENCY_GBP,
        is_synthetic=True,
    )

    corporate_actions.sort(key=lambda ca: (ca.ex_date, ca.ticker, ca.action_type.value))
    price_bars.sort(key=lambda b: (b.trading_date, b.ticker))

    return SyntheticDataset(
        provenance=provenance,
        securities=tuple(securities),
        memberships=tuple(memberships),
        corporate_actions=tuple(corporate_actions),
        price_bars=tuple(price_bars),
    )


def export_dataset_to_fixtures(dataset: SyntheticDataset, fixtures_dir: Path) -> Path:
    """Persist a synthetic dataset to CSV + JSON fixture files."""
    fixtures_dir = Path(fixtures_dir)
    fixtures_dir.mkdir(parents=True, exist_ok=True)

    with (fixtures_dir / "provenance.json").open("w", encoding="utf-8") as fh:
        json.dump(dataset.provenance.to_dict(), fh, indent=2, sort_keys=True)

    with (fixtures_dir / "securities.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(
            ["ticker", "name", "sector", "isin", "currency", "sdrt_eligible", "listed_from", "delisted_on"]
        )
        for sec in dataset.securities:
            writer.writerow(
                [
                    sec.ticker,
                    sec.name,
                    sec.sector,
                    sec.isin,
                    sec.currency,
                    "true" if sec.sdrt_eligible else "false",
                    sec.listed_from.isoformat() if sec.listed_from else "",
                    sec.delisted_on.isoformat() if sec.delisted_on else "",
                ]
            )

    with (fixtures_dir / "memberships.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["index_name", "ticker", "effective_from", "effective_to", "reason"])
        for mem in dataset.memberships:
            writer.writerow(
                [
                    mem.index_name,
                    mem.ticker,
                    mem.effective_from.isoformat(),
                    mem.effective_to.isoformat() if mem.effective_to else "",
                    mem.reason,
                ]
            )

    with (fixtures_dir / "corporate_actions.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["ticker", "ex_date", "action_type", "ratio", "cash_amount_gbp", "pay_date", "notes"])
        for ca in dataset.corporate_actions:
            writer.writerow(
                [
                    ca.ticker,
                    ca.ex_date.isoformat(),
                    ca.action_type.value,
                    str(ca.ratio),
                    str(ca.cash_amount_gbp),
                    ca.pay_date.isoformat() if ca.pay_date else "",
                    ca.notes,
                ]
            )

    with (fixtures_dir / "prices.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["ticker", "trading_date", "open", "high", "low", "close", "volume", "currency"])
        for bar in dataset.price_bars:
            writer.writerow(
                [
                    bar.ticker,
                    bar.trading_date.isoformat(),
                    str(bar.open),
                    str(bar.high),
                    str(bar.low),
                    str(bar.close),
                    str(bar.volume),
                    bar.currency,
                ]
            )

    return fixtures_dir


def load_dataset_from_fixtures(fixtures_dir: Path) -> SyntheticDataset:
    """Load a dataset from CSV + JSON fixture files."""
    fixtures_dir = Path(fixtures_dir)
    with (fixtures_dir / "provenance.json").open("r", encoding="utf-8") as fh:
        prov_data = json.load(fh)
    provenance = DataProvenance(
        source=prov_data["source"],
        as_of_utc=prov_data["as_of_utc"],
        revision=prov_data["revision"],
        licence=prov_data["licence"],
        currency=prov_data.get("currency", CURRENCY_GBP),
        timezone_name=prov_data.get("timezone_name", "Europe/London"),
        price_adjustment_convention=prov_data.get("price_adjustment_convention", ""),
        is_synthetic=bool(prov_data.get("is_synthetic", True)),
    )

    securities: List[Security] = []
    with (fixtures_dir / "securities.csv").open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            securities.append(
                Security(
                    ticker=row["ticker"],
                    name=row["name"],
                    sector=row["sector"],
                    isin=row["isin"],
                    currency=row["currency"],
                    sdrt_eligible=row["sdrt_eligible"].lower() == "true",
                    listed_from=date.fromisoformat(row["listed_from"]) if row["listed_from"] else None,
                    delisted_on=date.fromisoformat(row["delisted_on"]) if row["delisted_on"] else None,
                )
            )

    memberships: List[IndexMembership] = []
    with (fixtures_dir / "memberships.csv").open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            memberships.append(
                IndexMembership(
                    index_name=row["index_name"],
                    ticker=row["ticker"],
                    effective_from=date.fromisoformat(row["effective_from"]),
                    effective_to=date.fromisoformat(row["effective_to"]) if row["effective_to"] else None,
                    reason=row.get("reason", ""),
                )
            )

    corporate_actions: List[CorporateAction] = []
    with (fixtures_dir / "corporate_actions.csv").open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            corporate_actions.append(
                CorporateAction(
                    ticker=row["ticker"],
                    ex_date=date.fromisoformat(row["ex_date"]),
                    action_type=CorporateActionType(row["action_type"]),
                    ratio=Decimal(row["ratio"]),
                    cash_amount_gbp=Decimal(row["cash_amount_gbp"]),
                    pay_date=date.fromisoformat(row["pay_date"]) if row["pay_date"] else None,
                    notes=row.get("notes", ""),
                )
            )

    price_bars: List[PriceBar] = []
    with (fixtures_dir / "prices.csv").open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            price_bars.append(
                PriceBar(
                    ticker=row["ticker"],
                    trading_date=date.fromisoformat(row["trading_date"]),
                    open=Decimal(row["open"]),
                    high=Decimal(row["high"]),
                    low=Decimal(row["low"]),
                    close=Decimal(row["close"]),
                    volume=int(row["volume"]),
                    currency=row.get("currency", CURRENCY_GBP),
                )
            )

    return SyntheticDataset(
        provenance=provenance,
        securities=tuple(securities),
        memberships=tuple(memberships),
        corporate_actions=tuple(corporate_actions),
        price_bars=tuple(price_bars),
    )
