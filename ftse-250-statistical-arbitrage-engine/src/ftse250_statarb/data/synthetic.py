"""Deterministic synthetic FTSE 250 equity universe generator.

Generates a reproducible UK mid-cap dataset containing:
- Cointegrated pairs (mean-reverting Ornstein-Uhlenbeck log-spread)
- A regime-break pair (cointegrated in-sample, structurally divergent out-of-sample)
- An illiquid / hard-to-borrow pair (tests liquidity & locate pre-trade blocks)
- Uncorrelated random-walk equities (tests cointegration rejection & multiple-testing)
- Corporate actions (2-for-1 stock split and cash dividends)
- Point-in-time index constituency intervals (entry and exit events)
- A deterministic low-volume liquidity-dip session to exercise partial fills and leg-risk recovery
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
import csv
import hashlib
import json
import math
from pathlib import Path
import random
from typing import Dict, List, Sequence, Tuple

from ..models import (
    BorrowQuote,
    CorporateAction,
    CorporateActionType,
    DatasetProvenance,
    Instrument,
    LocateStatus,
    MarketBar,
    MembershipInterval,
    q_cash,
    q_price,
)
from .corporate_actions import apply_corporate_actions


# Sample UK Bank Holidays (2024-2025) for realistic LSE trading calendar
UK_BANK_HOLIDAYS = frozenset({
    date(2024, 1, 1),
    date(2024, 3, 29),
    date(2024, 4, 1),
    date(2024, 5, 6),
    date(2024, 5, 27),
    date(2024, 8, 26),
    date(2024, 12, 25),
    date(2024, 12, 26),
    date(2025, 1, 1),
    date(2025, 4, 18),
    date(2025, 4, 21),
    date(2025, 5, 5),
    date(2025, 5, 26),
    date(2025, 8, 25),
    date(2025, 12, 25),
    date(2025, 12, 26),
})


@dataclass(frozen=True)
class SyntheticFixtureBundle:
    provenance: DatasetProvenance
    instruments: Tuple[Instrument, ...]
    memberships: Tuple[MembershipInterval, ...]
    corporate_actions: Tuple[CorporateAction, ...]
    bars: Tuple[MarketBar, ...]
    borrow_quotes: Tuple[BorrowQuote, ...]
    regime_break_date: date
    partial_fill_stress_date: date


def generate_uk_trading_calendar(start_date: date, num_days: int) -> List[date]:
    """Generate `num_days` LSE weekday trading dates skipping UK bank holidays."""
    days: List[date] = []
    current = start_date
    while len(days) < num_days:
        if current.weekday() < 5 and current not in UK_BANK_HOLIDAYS:
            days.append(current)
        current += timedelta(days=1)
    return days


def _make_instruments() -> List[Instrument]:
    return [
        Instrument("ALBN", "GB00SYN00011", "Albion Industrial Holdings plc", "Industrials"),
        Instrument("BRMR", "GB00SYN00029", "Brammer Precision Systems plc", "Industrials"),
        Instrument("CRFT", "GB00SYN00037", "Croft Engineering Group plc", "Industrials"),
        Instrument("DRVN", "GB00SYN00045", "Derwent Aerospace plc", "Industrials"),
        Instrument("FNHV", "GB00SYN00052", "Fenhaven Asset Finance plc", "Financials"),
        Instrument("GRNT", "GB00SYN00060", "Grantham Capital Partners plc", "Financials"),
        Instrument("ELMH", "GB00SYN00078", "Elmhirst Specialist Insurance plc", "Financials"),
        Instrument("HLTN", "GB00SYN00086", "Halton Retail Brands plc", "Consumer"),
        Instrument("IVRY", "GB00SYN00094", "Ivory Leisure Group plc", "Consumer"),
        Instrument("JNSN", "GB00SYN00102", "Janson Food Services plc", "Consumer"),
        Instrument("KSTL", "GB00SYN00110", "Kestrel Logistics REIT plc", "RealEstate"),
        Instrument("LNDR", "GB00SYN00128", "Lindor Urban Properties plc", "RealEstate"),
    ]


def generate_synthetic_ftse250_dataset(
    seed: int = 20250250,
    num_days: int = 420,
    start_date: date = date(2024, 1, 2),
) -> SyntheticFixtureBundle:
    """Generate an aligned, deterministic synthetic FTSE 250 dataset."""
    if num_days < 60:
        raise ValueError("num_days must be >= 60")

    rng = random.Random(seed)
    dates = generate_uk_trading_calendar(start_date, num_days)
    instruments = _make_instruments()

    # Key scenario dates (canonical indices for num_days >= 320; scaled for shorter test windows)
    if num_days >= 320:
        split_idx = 110            # 2-for-1 split on ALBN
        div_idx_1 = 90             # Cash dividend on ALBN and FNHV
        div_idx_2 = 240            # Cash dividend on BRMR and GRNT
        regime_break_idx = 225     # CRFT/DRVN structural divergence starts here
        partial_fill_idx = 265     # Liquidity dip on GRNT triggers partial fill & leg-risk recovery
        stale_idx = 300            # Stale bar on ELMH
        kstl_enter_idx = 130       # KSTL joins FTSE 250
        lndr_exit_idx = 250        # LNDR leaves FTSE 250
    else:
        split_idx = int(num_days * 0.26)
        div_idx_1 = int(num_days * 0.21)
        div_idx_2 = int(num_days * 0.57)
        regime_break_idx = int(num_days * 0.54)
        partial_fill_idx = int(num_days * 0.63)
        stale_idx = int(num_days * 0.72)
        kstl_enter_idx = int(num_days * 0.31)
        lndr_exit_idx = int(num_days * 0.60)

    regime_break_date = dates[regime_break_idx]
    partial_fill_stress_date = dates[partial_fill_idx]

    # Point-in-time index constituency
    memberships: List[MembershipInterval] = []
    for inst in instruments:
        if inst.symbol == "KSTL":
            memberships.append(
                MembershipInterval(inst.symbol, "FTSE250_SYNTH", dates[kstl_enter_idx], None)
            )
        elif inst.symbol == "LNDR":
            memberships.append(
                MembershipInterval(inst.symbol, "FTSE250_SYNTH", dates[0], dates[lndr_exit_idx])
            )
        else:
            memberships.append(
                MembershipInterval(inst.symbol, "FTSE250_SYNTH", dates[0], None)
            )

    # Generate latent total-return (adjusted) log-price paths first
    log_prices: Dict[str, List[float]] = {inst.symbol: [] for inst in instruments}

    def gen_gbm(p0: float, mu: float, sigma: float) -> List[float]:
        lp = math.log(p0)
        series = [lp]
        for _ in range(1, num_days):
            lp += mu + sigma * rng.gauss(0.0, 1.0)
            series.append(lp)
        return series

    def gen_ou(theta: float, sigma: float, n: int, shock_start: int | None = None, shock_drift: float = 0.0) -> List[float]:
        s = 0.0
        out = [s]
        for i in range(1, n):
            if shock_start is not None and i >= shock_start:
                # Structural break: mean reversion collapses and persistent drift begins
                s = s + shock_drift + (sigma * 1.4) * rng.gauss(0.0, 1.0)
            else:
                s = (1.0 - theta) * s + sigma * rng.gauss(0.0, 1.0)
            out.append(s)
        return out

    # Pair 1: ALBN / BRMR (Industrials) - stable cointegrated pair, beta = 1.15
    brmr_lp = gen_gbm(p0=4.20, mu=0.0002, sigma=0.015)
    spread_1 = gen_ou(theta=0.22, sigma=0.012, n=num_days)
    albn_lp = [0.35 + 1.15 * b + sp for b, sp in zip(brmr_lp, spread_1)]
    log_prices["BRMR"] = brmr_lp
    log_prices["ALBN"] = albn_lp

    # Pair 2: CRFT / DRVN (Industrials) - cointegrated in training, regime break at day 225
    drvn_lp = gen_gbm(p0=5.80, mu=-0.0002, sigma=0.014)
    spread_2 = gen_ou(
        theta=0.20,
        sigma=0.012,
        n=num_days,
        shock_start=regime_break_idx,
        shock_drift=-0.0055,
    )
    crft_lp = [0.10 + 0.95 * d + sp for d, sp in zip(drvn_lp, spread_2)]
    log_prices["DRVN"] = drvn_lp
    log_prices["CRFT"] = crft_lp

    # Pair 3: FNHV / GRNT (Financials) - stable cointegrated pair, beta = 0.90
    grnt_lp = gen_gbm(p0=3.60, mu=0.0001, sigma=0.015)
    spread_3 = gen_ou(theta=0.18, sigma=0.014, n=num_days)
    # Clear any open position just prior to partial_fill_idx, then inject a clean
    # entry signal on partial_fill_idx - 1 so day partial_fill_idx reliably exercises
    # partial fill -> LEG_RISK_ALERT -> deterministic recovery during replay.
    for quiet_i in range(partial_fill_idx - 6, partial_fill_idx - 1):
        spread_3[quiet_i] = 0.0
    spread_3[partial_fill_idx - 1] = -0.115
    fnhv_lp = [0.45 + 0.90 * g + sp for g, sp in zip(grnt_lp, spread_3)]
    log_prices["GRNT"] = grnt_lp
    log_prices["FNHV"] = fnhv_lp

    # Pair 4: HLTN / IVRY (Consumer) - cointegrated mathematically, but IVRY illiquid & HLTN locate-constrained
    ivry_lp = gen_gbm(p0=2.10, mu=0.00005, sigma=0.015)
    spread_4 = gen_ou(theta=0.15, sigma=0.014, n=num_days)
    hltn_lp = [0.25 + 1.05 * iv + sp for iv, sp in zip(ivry_lp, spread_4)]
    log_prices["IVRY"] = ivry_lp
    log_prices["HLTN"] = hltn_lp

    # Uncorrelated random walks
    log_prices["ELMH"] = gen_gbm(p0=6.40, mu=0.00025, sigma=0.016)
    log_prices["JNSN"] = gen_gbm(p0=4.90, mu=-0.0001, sigma=0.017)
    log_prices["KSTL"] = gen_gbm(p0=3.10, mu=0.00015, sigma=0.013)
    log_prices["LNDR"] = gen_gbm(p0=2.85, mu=-0.0002, sigma=0.015)

    # Corporate actions list
    corporate_actions: List[CorporateAction] = [
        CorporateAction(
            symbol="ALBN",
            ex_date=dates[split_idx],
            action_type=CorporateActionType.SPLIT,
            ratio=Decimal("2.0"),
            cash_dividend_gbp=Decimal("0.0000"),
            notes="Synthetic 2-for-1 stock split",
        ),
        CorporateAction(
            symbol="ALBN",
            ex_date=dates[div_idx_1],
            action_type=CorporateActionType.CASH_DIVIDEND,
            ratio=Decimal("1.0"),
            cash_dividend_gbp=Decimal("0.1800"),
            notes="Synthetic interim cash dividend (18p)",
        ),
        CorporateAction(
            symbol="BRMR",
            ex_date=dates[div_idx_2],
            action_type=CorporateActionType.CASH_DIVIDEND,
            ratio=Decimal("1.0"),
            cash_dividend_gbp=Decimal("0.0950"),
            notes="Synthetic final cash dividend (9.5p)",
        ),
        CorporateAction(
            symbol="FNHV",
            ex_date=dates[div_idx_1],
            action_type=CorporateActionType.CASH_DIVIDEND,
            ratio=Decimal("1.0"),
            cash_dividend_gbp=Decimal("0.0800"),
            notes="Synthetic quarterly dividend (8p)",
        ),
        CorporateAction(
            symbol="GRNT",
            ex_date=dates[div_idx_2],
            action_type=CorporateActionType.CASH_DIVIDEND,
            ratio=Decimal("1.0"),
            cash_dividend_gbp=Decimal("0.0750"),
            notes="Synthetic semi-annual dividend (7.5p)",
        ),
    ]

    # Convert total-return log prices into raw market prices by un-adjusting forward
    # so that when apply_corporate_actions runs backwards, we recover smooth adj prices!
    actions_by_sym_date: Dict[Tuple[str, date], List[CorporateAction]] = {}
    for act in corporate_actions:
        actions_by_sym_date.setdefault((act.symbol, act.ex_date), []).append(act)

    # Liquidity and borrow profile per symbol
    liquidity_profile: Dict[str, Tuple[float, float]] = {
        # symbol: (target_daily_turnover_gbp, base_spread_bps)
        "ALBN": (8_500_000.0, 10.0),
        "BRMR": (7_200_000.0, 12.0),
        "CRFT": (6_400_000.0, 14.0),
        "DRVN": (6_800_000.0, 13.0),
        "FNHV": (5_900_000.0, 14.0),
        "GRNT": (5_400_000.0, 15.0),
        "ELMH": (4_800_000.0, 16.0),
        "HLTN": (4_200_000.0, 18.0),
        "IVRY": (420_000.0, 68.0),    # Deliberately illiquid (< 1.5M ADV & > 35 bps spread)
        "JNSN": (5_100_000.0, 15.0),
        "KSTL": (4_600_000.0, 16.0),
        "LNDR": (3_200_000.0, 22.0),
    }

    raw_bars: List[MarketBar] = []
    borrow_quotes: List[BorrowQuote] = []

    for inst in instruments:
        sym = inst.symbol
        target_adv, base_spread = liquidity_profile[sym]
        series_lp = log_prices[sym]

        # Build raw closes by walking forward and applying split / dividend drops on ex_date
        # Anchor factor so ending raw close matches exp(series_lp[-1]).
        # First compute backwards adjustment factors on un-adjusted series to map cleanly.
        raw_closes: List[Decimal] = []
        raw_opens: List[Decimal] = []

        # Forward simulation: start from exp(lp[0]), evolve by daily total-return ratio,
        # then apply split division and dividend drop on ex_date.
        # To keep prices in realistic £2-£15 FTSE 250 range even with 2-for-1 split,
        # start pre-split ALBN at 2x price.
        split_mult = Decimal("2.0") if sym == "ALBN" else Decimal("1.0")
        curr_raw_close = q_price(Decimal(str(math.exp(series_lp[0]))) * split_mult)

        for idx, d in enumerate(dates):
            if idx == 0:
                raw_open = curr_raw_close
                raw_close = curr_raw_close
            else:
                ret_mult = Decimal(str(math.exp(series_lp[idx] - series_lp[idx - 1])))
                day_acts = actions_by_sym_date.get((sym, d), [])
                prev_close = raw_closes[-1]
                adj_prev = prev_close
                for act in day_acts:
                    if act.action_type == CorporateActionType.SPLIT:
                        adj_prev = adj_prev / act.ratio
                    elif act.action_type == CorporateActionType.CASH_DIVIDEND:
                        adj_prev = adj_prev - act.cash_dividend_gbp
                raw_close = q_price(adj_prev * ret_mult)
                # Open is noisy midpoint between adjusted prior close and raw close
                open_blend = Decimal(str(0.35 + 0.1 * rng.gauss(0.0, 1.0)))
                open_blend = max(Decimal("0.1"), min(Decimal("0.9"), open_blend))
                raw_open = q_price(adj_prev + (raw_close - adj_prev) * open_blend)

            raw_opens.append(raw_open)
            raw_closes.append(raw_close)

        # Compute volumes, 20-day rolling ADV (causal), spreads, and borrow quotes
        turnovers: List[Decimal] = []
        for idx, d in enumerate(dates):
            close_px = raw_closes[idx]
            open_px = raw_opens[idx]

            vol_noise = math.exp(0.18 * rng.gauss(0.0, 1.0))
            daily_turnover = target_adv * vol_noise

            # Inject deterministic liquidity drought on GRNT on partial_fill_idx
            # so a target £50k leg hits participation cap and causes a partial fill!
            if sym == "GRNT" and idx == partial_fill_idx:
                daily_turnover = 420_000.0  # 5% ADV cap = £21k vs ~£50k leg -> partial fill!

            shares = max(500, int(daily_turnover / float(close_px)))
            turnover_dec = q_cash(Decimal(shares) * close_px)
            turnovers.append(turnover_dec)

            start_w = max(0, idx - 19)
            adv_20 = q_cash(sum(turnovers[start_w : idx + 1]) / Decimal(idx - start_w + 1))

            spread_bps = Decimal(str(round(max(4.0, base_spread * (1.0 + 0.12 * rng.gauss(0.0, 1.0))), 2)))

            is_stale = False
            stale_days = 0
            if sym == "ELMH" and idx == stale_idx:
                is_stale = True
                stale_days = 3

            raw_bars.append(
                MarketBar(
                    trade_date=d,
                    as_of_ts=f"{d.isoformat()}T16:30:00+00:00",
                    symbol=sym,
                    raw_open_gbp=open_px,
                    raw_close_gbp=close_px,
                    adj_open_gbp=open_px,
                    adj_close_gbp=close_px,
                    volume_shares=shares,
                    adv_20d_gbp=adv_20,
                    bid_ask_spread_bps=spread_bps,
                    is_stale=is_stale,
                    stale_days=stale_days,
                )
            )

            # Borrow quote generation
            if sym == "HLTN" and (idx % 20 < 12 or idx >= 150):
                # Frequently missing locate
                status = LocateStatus.UNAVAILABLE
                avail_shares = 0
                fee_bps = Decimal("420.00")
            elif sym == "IVRY":
                status = LocateStatus.LIMITED
                avail_shares = 1_200
                fee_bps = Decimal("310.00")
            elif sym == "CRFT" and idx >= regime_break_idx + 10:
                # Borrow fee rises sharply during regime distress
                status = LocateStatus.LIMITED
                avail_shares = 18_000
                fee_bps = Decimal("185.00")
            else:
                status = LocateStatus.AVAILABLE
                avail_shares = max(50_000, shares // 2)
                base_fee = 45.0 if inst.sector == "Industrials" else 55.0
                fee_bps = Decimal(str(round(base_fee + abs(rng.gauss(0.0, 6.0)), 2)))

            borrow_quotes.append(
                BorrowQuote(
                    trade_date=d,
                    symbol=sym,
                    locate_status=status,
                    available_shares=avail_shares,
                    borrow_fee_bps=fee_bps,
                )
            )

    adjusted_bars = apply_corporate_actions(raw_bars, corporate_actions)

    provenance = DatasetProvenance(
        dataset_id="ftse250_synthetic_v1",
        source="synthetic_generator:ftse250_statarb.data.synthetic",
        as_of_timestamp=f"{dates[-1].isoformat()}T16:30:00+00:00",
        revision="1.0.0",
        licence="MIT-SYNTHETIC-ONLY",
        currency="GBP",
        quote_unit_raw="GBP (normalized from LSE GBX pence / 100)",
        timezone="Europe/London",
        bar_timestamp_semantics="End-of-day LSE closing auction 16:30 UK recorded as UTC ISO-8601",
        price_adjustment_convention="Backwards split-and-dividend total-return adjustment anchored to final bar; raw prices preserved for execution",
        is_synthetic=True,
        seed=seed,
        notes=(
            "Includes stable cointegrated pairs (ALBN/BRMR, FNHV/GRNT), regime-break pair (CRFT/DRVN), "
            "illiquid/no-locate pair (HLTN/IVRY), uncorrelated equities, 2-for-1 split, cash dividends, "
            "and index membership changes."
        ),
    )

    return SyntheticFixtureBundle(
        provenance=provenance,
        instruments=tuple(instruments),
        memberships=tuple(memberships),
        corporate_actions=tuple(corporate_actions),
        bars=tuple(adjusted_bars),
        borrow_quotes=tuple(borrow_quotes),
        regime_break_date=regime_break_date,
        partial_fill_stress_date=partial_fill_stress_date,
    )


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def write_fixture_bundle(bundle: SyntheticFixtureBundle, out_dir: Path) -> Dict[str, str]:
    """Persist synthetic fixtures as CSV/JSON files with SHA-256 manifest."""
    out_dir.mkdir(parents=True, exist_ok=True)
    checksums: Dict[str, str] = {}

    # instruments.csv
    inst_path = out_dir / "instruments.csv"
    with inst_path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["symbol", "isin", "name", "sector", "currency", "quote_unit", "exchange", "stamp_duty_exempt"])
        for inst in bundle.instruments:
            w.writerow([
                inst.symbol, inst.isin, inst.name, inst.sector,
                inst.currency, inst.quote_unit, inst.exchange, str(inst.stamp_duty_exempt).lower(),
            ])
    checksums["instruments.csv"] = _sha256_file(inst_path)

    # memberships.csv
    mem_path = out_dir / "memberships.csv"
    with mem_path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["symbol", "index_name", "effective_date", "exit_date"])
        for m in bundle.memberships:
            w.writerow([
                m.symbol, m.index_name, m.effective_date.isoformat(),
                m.exit_date.isoformat() if m.exit_date else "",
            ])
    checksums["memberships.csv"] = _sha256_file(mem_path)

    # corporate_actions.csv
    ca_path = out_dir / "corporate_actions.csv"
    with ca_path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["symbol", "ex_date", "action_type", "ratio", "cash_dividend_gbp", "notes"])
        for ca in bundle.corporate_actions:
            w.writerow([
                ca.symbol, ca.ex_date.isoformat(), ca.action_type.value,
                str(ca.ratio), str(ca.cash_dividend_gbp), ca.notes,
            ])
    checksums["corporate_actions.csv"] = _sha256_file(ca_path)

    # market_bars.csv
    bars_path = out_dir / "market_bars.csv"
    with bars_path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow([
            "trade_date", "as_of_ts", "symbol",
            "raw_open_gbp", "raw_close_gbp", "adj_open_gbp", "adj_close_gbp",
            "volume_shares", "adv_20d_gbp", "bid_ask_spread_bps", "is_stale", "stale_days",
        ])
        for b in bundle.bars:
            w.writerow([
                b.trade_date.isoformat(), b.as_of_ts, b.symbol,
                str(b.raw_open_gbp), str(b.raw_close_gbp),
                str(b.adj_open_gbp), str(b.adj_close_gbp),
                b.volume_shares, str(b.adv_20d_gbp), str(b.bid_ask_spread_bps),
                str(b.is_stale).lower(), b.stale_days,
            ])
    checksums["market_bars.csv"] = _sha256_file(bars_path)

    # borrow_quotes.csv
    borrow_path = out_dir / "borrow_quotes.csv"
    with borrow_path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["trade_date", "symbol", "locate_status", "available_shares", "borrow_fee_bps"])
        for q in bundle.borrow_quotes:
            w.writerow([
                q.trade_date.isoformat(), q.symbol, q.locate_status.value,
                q.available_shares, str(q.borrow_fee_bps),
            ])
    checksums["borrow_quotes.csv"] = _sha256_file(borrow_path)

    # provenance.json
    prov_payload = {
        "provenance": bundle.provenance.to_dict(),
        "scenario_markers": {
            "regime_break_date": bundle.regime_break_date.isoformat(),
            "partial_fill_stress_date": bundle.partial_fill_stress_date.isoformat(),
        },
        "files_sha256": checksums,
    }
    prov_path = out_dir / "provenance.json"
    prov_path.write_text(json.dumps(prov_payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return checksums
