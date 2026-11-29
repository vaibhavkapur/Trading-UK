"""Deterministic synthetic market tape, FX tape, and two-schedule execution simulator."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import random
from typing import Any, Dict, List, Tuple


def _fmt_ts(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _d(val: float, places: int = 4) -> str:
    return f"{val:.{places}f}"


def generate_portfolio_demo_dataset(seed: int = 20261128) -> Dict[str, Any]:
    """Generate a reproducible offline institutional TCA dataset comparing two execution schedules.

    Includes:
      - Multi-currency instruments: UK equities in GBX (pence) and GBP, European equity in EUR, US equity in USD.
      - Distinct market regimes: CALM, VOLATILE, WIDE_SPREAD, and ILLIQUID.
      - Identical 8-order parent basket executed under two schedules:
          1. SCHEDULE_A_AGGRESSIVE_IS (front-loaded liquidity-taking IS)
          2. SCHEDULE_B_PASSIVE_VWAP (adaptive passive/dark VWAP)
      - Full 1-minute quote/trade tape (08:00-16:30 UTC) plus official 16:35 UTC closing auction prints.
    """
    rng = random.Random(seed)
    base_day = datetime(2026, 3, 18, 8, 0, 0, tzinfo=timezone.utc)

    instrument_specs = [
        # (symbol, raw_ccy, start_px_raw, half_spread_bps, step_vol_bps, drift_bps_per_min, adv_shares, top_qty, is_uk_equity)
        ("VOD.L", "GBX", 74.20, 3.0, 2.2, 0.08, 42_000_000, 120_000, True),
        ("AZN.L", "GBX", 11850.0, 3.5, 6.8, 0.25, 1_800_000, 450, True),
        ("HSBA.L", "GBP", 6.8400, 2.8, 2.5, -0.06, 20_000_000, 18_000, True),
        ("SAP.DE", "EUR", 214.50, 7.5, 4.2, 0.14, 1_600_000, 280, False),
        ("AAPL.OQ", "USD", 228.40, 2.2, 6.2, -0.18, 50_000_000, 600, False),
        ("MIDCAP.L", "GBP", 3.4200, 14.0, 4.5, 0.22, 120_000, 1_800, True),
    ]

    quotes: List[Dict[str, Any]] = []
    trades: List[Dict[str, Any]] = []
    mid_path: Dict[str, List[Tuple[datetime, float, float]]] = {}

    # 1. Generate 1-minute intraday quotes & trades from 08:00 to 12:00 UTC + closing auction at 16:35 UTC
    minutes_total = 240  # 4 hours of high-resolution synthetic tape (08:00 - 12:00 UTC)
    for sym, ccy, start_px, half_sp_bps, step_vol_bps, drift_bps, adv, top_qty, _ in instrument_specs:
        px = start_px
        path: List[Tuple[datetime, float, float]] = []
        for m in range(minutes_total + 1):
            ts = base_day + timedelta(minutes=m)
            if m > 0:
                shock_bps = rng.gauss(drift_bps, step_vol_bps)
                px = max(start_px * 0.7, px * (1.0 + shock_bps / 10000.0))
            spread_jitter = rng.uniform(0.85, 1.25)
            half_sp = px * (half_sp_bps * spread_jitter / 10000.0)
            bid = px - half_sp
            ask = px + half_sp
            b_size = int(top_qty * rng.uniform(0.8, 1.3))
            a_size = int(top_qty * rng.uniform(0.8, 1.3))
            quotes.append(
                {
                    "instrument": sym,
                    "ts": _fmt_ts(ts),
                    "bid": _d(bid, 4),
                    "ask": _d(ask, 4),
                    "bid_size": str(b_size),
                    "ask_size": str(a_size),
                    "currency": ccy,
                    "venue": "CONSOLIDATED",
                }
            )
            path.append((ts, bid, ask))

            # Emit 2 market trades per minute around bid/ask
            for sub_sec in (15, 45):
                t_ts = ts + timedelta(seconds=sub_sec)
                trade_px = rng.choice([bid, px, ask])
                trade_sz = max(10, int((adv / 1800.0) * rng.uniform(0.5, 1.6)))
                trades.append(
                    {
                        "instrument": sym,
                        "ts": _fmt_ts(t_ts),
                        "price": _d(trade_px, 4),
                        "size": str(trade_sz),
                        "currency": ccy,
                        "venue": rng.choice(["XLON", "CHIX", "BATE"]) if sym.endswith(".L") else ("XETR" if sym.endswith(".DE") else "XNAS"),
                        "is_close_auction": False,
                    }
                )

        # Official closing auction at 16:35 UTC with mild continuation drift
        close_ts = base_day.replace(hour=16, minute=35)
        close_px = px * (1.0 + rng.gauss(drift_bps * 18.0, step_vol_bps * 2.5) / 10000.0)
        trades.append(
            {
                "instrument": sym,
                "ts": _fmt_ts(close_ts),
                "price": _d(close_px, 4),
                "size": str(int(adv * 0.08)),
                "currency": ccy,
                "venue": "XLON" if sym.endswith(".L") else ("XETR" if sym.endswith(".DE") else "XNAS"),
                "is_close_auction": True,
            }
        )
        mid_path[sym] = path

    # 2. Generate timestamped FX tape (EUR->GBP, USD->GBP) every 15 minutes
    fx_rates: List[Dict[str, Any]] = []
    eur_gbp = 0.8540
    usd_gbp = 0.7860
    for step in range(0, 255, 15):
        ts = base_day + timedelta(minutes=step)
        eur_gbp += rng.gauss(0.0, 0.0004)
        usd_gbp += rng.gauss(0.0, 0.0005)
        fx_rates.append(
            {"base_currency": "EUR", "quote_currency": "GBP", "ts": _fmt_ts(ts), "rate": _d(eur_gbp, 6), "source": "SYNTHETIC_WM"}
        )
        fx_rates.append(
            {"base_currency": "USD", "quote_currency": "GBP", "ts": _fmt_ts(ts), "rate": _d(usd_gbp, 6), "source": "SYNTHETIC_WM"}
        )

    # 3. Define 8 institutional parent templates (varied side, size/ADV, currency, regime)
    spec_map = {s[0]: s for s in instrument_specs}
    basket_templates = [
        # (code, sym, side, target_qty, dec_min, arr_min, dur_a_min, dur_b_min)
        ("ORD01", "VOD.L", "BUY", 250_000, 10, 12, 20, 60),        # SMALL % ADV, GBX, CALM
        ("ORD02", "AZN.L", "BUY", 38_000, 20, 23, 25, 75),         # MEDIUM % ADV, GBX, VOLATILE
        ("ORD03", "HSBA.L", "SELL", 320_000, 30, 32, 20, 60),      # MEDIUM % ADV, GBP, CALM
        ("ORD04", "SAP.DE", "BUY", 28_000, 40, 42, 25, 70),        # MEDIUM % ADV, EUR, WIDE/MOD
        ("ORD05", "AAPL.OQ", "SELL", 95_000, 50, 52, 20, 60),      # SMALL % ADV, USD, VOLATILE
        ("ORD06", "MIDCAP.L", "BUY", 8_400, 60, 63, 30, 80),       # LARGE (7% ADV), GBP, ILLIQUID/WIDE
        ("ORD07", "AZN.L", "SELL", 105_000, 95, 97, 30, 75),       # LARGE (5.8% ADV), GBX, VOLATILE
        ("ORD08", "SAP.DE", "SELL", 9_000, 110, 111, 20, 55),      # SMALL % ADV, EUR
    ]

    parent_orders: List[Dict[str, Any]] = []
    child_fills: List[Dict[str, Any]] = []

    schedule_configs = [
        {
            "schedule_id": "SCHEDULE_A_AGGRESSIVE_IS",
            "strategy": "IS_AGGRESSIVE",
            "broker": "ALPHA_EXEC_UK",
            "fill_rate_liquid": 1.00,
            "fill_rate_illiquid": 0.98,
            "impact_bps_base": 5.8,
            "impact_bps_large": 12.5,
            "passive_prob": 0.22,
            "comm_bps": 2.2,
            "venue_fee_bps_agg": 0.45,
            "venue_fee_bps_pas": 0.05,
            "venues_uk": ["XLON", "BATE", "CHIX"],
            "dur_idx": 6,
        },
        {
            "schedule_id": "SCHEDULE_B_PASSIVE_VWAP",
            "strategy": "VWAP_PASSIVE",
            "broker": "THAMES_ALGO",
            "fill_rate_liquid": 0.99,
            "fill_rate_illiquid": 0.86,
            "impact_bps_base": 1.4,
            "impact_bps_large": 4.2,
            "passive_prob": 0.74,
            "comm_bps": 1.4,
            "venue_fee_bps_agg": 0.40,
            "venue_fee_bps_pas": 0.00,
            "venues_uk": ["XLON", "CHIX", "TRQX_DARK"],
            "dur_idx": 7,
        },
    ]

    for sched in schedule_configs:
        sched_code = "A" if sched["schedule_id"].startswith("SCHEDULE_A") else "B"
        for tpl in basket_templates:
            code, sym, side, target_qty, dec_min, arr_min, dur_a, dur_b = tpl
            _, ccy, _, half_sp_bps, _, _, adv, _, is_uk_eq = spec_map[sym]
            duration = dur_a if sched_code == "A" else dur_b
            parent_id = f"{code}-{sched_code}"
            dec_ts = base_day + timedelta(minutes=dec_min)
            arr_ts = base_day + timedelta(minutes=arr_min)
            comp_ts = arr_ts + timedelta(minutes=duration)

            parent_orders.append(
                {
                    "parent_order_id": parent_id,
                    "instrument": sym,
                    "side": side,
                    "target_qty": str(target_qty),
                    "currency": ccy,
                    "decision_ts": _fmt_ts(dec_ts),
                    "arrival_ts": _fmt_ts(arr_ts),
                    "completion_ts": _fmt_ts(comp_ts),
                    "strategy": sched["strategy"],
                    "schedule_id": sched["schedule_id"],
                    "broker": sched["broker"],
                    "portfolio_id": "UK_EQUITY_CORE",
                    "adv_shares": str(adv),
                    "parent_level_fees": {"commission": "0", "venue_fee": "0", "stamp_duty": "0", "clearing_fee": "0"},
                    "parent_fees_include_child_fees": False,
                }
            )

            pct_adv = target_qty / float(adv)
            is_large = pct_adv > 0.05
            fill_ratio = sched["fill_rate_illiquid"] if (sym == "MIDCAP.L" or is_large) else sched["fill_rate_liquid"]
            total_fill_qty = int(round(target_qty * fill_ratio))
            n_slices = 5 if sched_code == "A" else 8
            # Front-load weights for Schedule A, uniform/U-shaped for Schedule B
            raw_weights = [0.34, 0.26, 0.18, 0.13, 0.09] if sched_code == "A" else [0.14, 0.12, 0.12, 0.12, 0.12, 0.12, 0.13, 0.13]
            slice_qtys = [max(1, int(total_fill_qty * w)) for w in raw_weights]
            slice_qtys[-1] += total_fill_qty - sum(slice_qtys)

            side_sign = 1.0 if side == "BUY" else -1.0
            scale_div = 100.0 if ccy == "GBX" else 1.0
            path = mid_path[sym]

            for s_idx, sq in enumerate(slice_qtys):
                if sq <= 0:
                    continue
                frac = (s_idx + 0.5) / float(n_slices)
                exec_minute = min(minutes_total, arr_min + int(round(frac * duration)))
                q_ts, bid, ask = path[exec_minute]
                mid = (bid + ask) / 2.0
                exec_ts = q_ts + timedelta(seconds=10 + s_idx * 4)

                is_passive = rng.random() < sched["passive_prob"]
                if sym.endswith(".L"):
                    venue = rng.choice(sched["venues_uk"])
                elif sym.endswith(".DE"):
                    venue = "TRQX_DARK" if (is_passive and sched_code == "B" and rng.random() < 0.35) else "XETR"
                else:
                    venue = "IEX_DARK" if (is_passive and sched_code == "B" and rng.random() < 0.35) else "XNAS"

                if venue.endswith("_DARK"):
                    liq = "MIDPOINT_DARK"
                    spread_cross_bps = rng.uniform(-0.2, 0.4)
                elif is_passive:
                    liq = "PASSIVE"
                    spread_cross_bps = -half_sp_bps * rng.uniform(0.35, 0.75)
                else:
                    liq = "AGGRESSIVE"
                    spread_cross_bps = half_sp_bps * rng.uniform(0.85, 1.35)

                impact_bps = (sched["impact_bps_large"] if is_large else sched["impact_bps_base"]) * (0.4 + 0.8 * frac)
                fill_px = mid * (1.0 + side_sign * (spread_cross_bps + impact_bps) / 10000.0)

                # Major-currency notional for fee calculation
                notional_major = (sq * fill_px) / scale_div
                commission = notional_major * (sched["comm_bps"] / 10000.0)
                v_fee_bps = sched["venue_fee_bps_pas"] if liq in ("PASSIVE", "MIDPOINT_DARK") else sched["venue_fee_bps_agg"]
                venue_fee = notional_major * (v_fee_bps / 10000.0)
                clearing_fee = notional_major * (0.08 / 10000.0)
                # UK Stamp Duty Reserve Tax (0.50% = 50 bps) on UK equity buys (illustrative institutional fee model)
                stamp_duty = notional_major * 0.005 if (is_uk_eq and side == "BUY" and sym != "MIDCAP.L") else 0.0

                child_fills.append(
                    {
                        "fill_id": f"FILL-{parent_id}-{s_idx + 1:02d}",
                        "parent_order_id": parent_id,
                        "child_order_id": f"CLORD-{parent_id}-{s_idx + 1:02d}",
                        "instrument": sym,
                        "side": side,
                        "fill_qty": str(sq),
                        "fill_price": _d(fill_px, 4),
                        "currency": ccy,
                        "exec_ts": _fmt_ts(exec_ts),
                        "venue": venue,
                        "broker": sched["broker"],
                        "liquidity_flag": liq,
                        "fees": {
                            "commission": _d(commission, 4),
                            "venue_fee": _d(venue_fee, 4),
                            "stamp_duty": _d(stamp_duty, 4),
                            "clearing_fee": _d(clearing_fee, 4),
                            "other_fee": "0.0000",
                        },
                    }
                )

    return {
        "dataset_name": "uk_institutional_schedule_comparison_v1",
        "seed": seed,
        "parent_orders": parent_orders,
        "child_fills": child_fills,
        "market_quotes": quotes,
        "market_trades": trades,
        "fx_rates": fx_rates,
    }


def generate_failure_and_recovery_datasets() -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Generate a pair of (degraded_failure_dataset, remediated_recovery_dataset) for incident drills."""
    base = datetime(2026, 3, 19, 9, 0, 0, tzinfo=timezone.utc)

    # Faulty dataset exercising 4 real institutional failure modes:
    # 1. ORD-LOOKAHEAD: quotes exist ONLY after arrival_ts (future quotes must be blocked!)
    # 2. ORD-STALE: prior quote is 180 seconds old (> 60s max_quote_age_seconds)
    # 3. ORD-DUP-OVERFILL: contains an identical duplicate fill (deduplicated) AND a valid order that passes cleanly
    # 4. ORD-MISSING-FX: CHF order with no CHF->GBP FX rate in FX tape
    faulty = {
        "dataset_name": "failure_drill_degraded_v1",
        "parent_orders": [
            {
                "parent_order_id": "ORD-LOOKAHEAD",
                "instrument": "LLOY.L",
                "side": "BUY",
                "target_qty": "10000",
                "currency": "GBP",
                "decision_ts": _fmt_ts(base),
                "arrival_ts": _fmt_ts(base),
                "completion_ts": _fmt_ts(base + timedelta(minutes=10)),
                "strategy": "VWAP_PASSIVE",
                "schedule_id": "INCIDENT_BATCH",
                "broker": "ALPHA_EXEC_UK",
                "adv_shares": "5000000",
            },
            {
                "parent_order_id": "ORD-STALE",
                "instrument": "BARC.L",
                "side": "SELL",
                "target_qty": "5000",
                "currency": "GBP",
                "decision_ts": _fmt_ts(base + timedelta(minutes=5)),
                "arrival_ts": _fmt_ts(base + timedelta(minutes=5)),
                "completion_ts": _fmt_ts(base + timedelta(minutes=15)),
                "strategy": "IS_AGGRESSIVE",
                "schedule_id": "INCIDENT_BATCH",
                "broker": "ALPHA_EXEC_UK",
                "adv_shares": "3000000",
            },
            {
                "parent_order_id": "ORD-DUP-REPLAY",
                "instrument": "ULVR.L",
                "side": "BUY",
                "target_qty": "2000",
                "currency": "GBP",
                "decision_ts": _fmt_ts(base + timedelta(minutes=1)),
                "arrival_ts": _fmt_ts(base + timedelta(minutes=1)),
                "completion_ts": _fmt_ts(base + timedelta(minutes=10)),
                "strategy": "VWAP_PASSIVE",
                "schedule_id": "INCIDENT_BATCH",
                "broker": "THAMES_ALGO",
                "adv_shares": "1500000",
            },
            {
                "parent_order_id": "ORD-MISSING-FX",
                "instrument": "NESN.S",
                "side": "BUY",
                "target_qty": "1000",
                "currency": "CHF",
                "decision_ts": _fmt_ts(base + timedelta(minutes=1)),
                "arrival_ts": _fmt_ts(base + timedelta(minutes=1)),
                "completion_ts": _fmt_ts(base + timedelta(minutes=10)),
                "strategy": "IS_AGGRESSIVE",
                "schedule_id": "INCIDENT_BATCH",
                "broker": "THAMES_ALGO",
                "adv_shares": "2000000",
            },
        ],
        "child_fills": [
            {
                "fill_id": "F-LOOK-1",
                "parent_order_id": "ORD-LOOKAHEAD",
                "instrument": "LLOY.L",
                "side": "BUY",
                "fill_qty": "10000",
                "fill_price": "0.5520",
                "currency": "GBP",
                "exec_ts": _fmt_ts(base + timedelta(minutes=2)),
                "venue": "XLON",
                "broker": "ALPHA_EXEC_UK",
                "liquidity_flag": "AGGRESSIVE",
                "fees": {"commission": "1.10"},
            },
            {
                "fill_id": "F-STALE-1",
                "parent_order_id": "ORD-STALE",
                "instrument": "BARC.L",
                "side": "SELL",
                "fill_qty": "5000",
                "fill_price": "2.1800",
                "currency": "GBP",
                "exec_ts": _fmt_ts(base + timedelta(minutes=6)),
                "venue": "XLON",
                "broker": "ALPHA_EXEC_UK",
                "liquidity_flag": "AGGRESSIVE",
                "fees": {"commission": "2.18"},
            },
            {
                "fill_id": "F-DUP-1",
                "parent_order_id": "ORD-DUP-REPLAY",
                "instrument": "ULVR.L",
                "side": "BUY",
                "fill_qty": "2000",
                "fill_price": "45.1000",
                "currency": "GBP",
                "exec_ts": _fmt_ts(base + timedelta(minutes=3)),
                "venue": "CHIX",
                "broker": "THAMES_ALGO",
                "liquidity_flag": "PASSIVE",
                "fees": {"commission": "9.02"},
            },
            # Exact duplicate drop-copy replay of F-DUP-1 (should be deduplicated, NOT double-counted!)
            {
                "fill_id": "F-DUP-1",
                "parent_order_id": "ORD-DUP-REPLAY",
                "instrument": "ULVR.L",
                "side": "BUY",
                "fill_qty": "2000",
                "fill_price": "45.1000",
                "currency": "GBP",
                "exec_ts": _fmt_ts(base + timedelta(minutes=3)),
                "venue": "CHIX",
                "broker": "THAMES_ALGO",
                "liquidity_flag": "PASSIVE",
                "fees": {"commission": "9.02"},
            },
            {
                "fill_id": "F-FX-1",
                "parent_order_id": "ORD-MISSING-FX",
                "instrument": "NESN.S",
                "side": "BUY",
                "fill_qty": "1000",
                "fill_price": "92.5000",
                "currency": "CHF",
                "exec_ts": _fmt_ts(base + timedelta(minutes=3)),
                "venue": "XSWX",
                "broker": "THAMES_ALGO",
                "liquidity_flag": "AGGRESSIVE",
                "fees": {"commission": "18.50"},
            },
        ],
        "market_quotes": [
            # LLOY.L: ONLY future quote (+30s after arrival_ts) -> MUST NOT BE USED
            {"instrument": "LLOY.L", "ts": _fmt_ts(base + timedelta(seconds=30)), "bid": "0.5500", "ask": "0.5520", "bid_size": "50000", "ask_size": "50000", "currency": "GBP"},
            {"instrument": "LLOY.L", "ts": _fmt_ts(base + timedelta(minutes=5)), "bid": "0.5510", "ask": "0.5530", "bid_size": "50000", "ask_size": "50000", "currency": "GBP"},
            # BARC.L: quote at +2m, order arrives at +5m -> 180s stale (> 60s)
            {"instrument": "BARC.L", "ts": _fmt_ts(base + timedelta(minutes=2)), "bid": "2.1850", "ask": "2.1870", "bid_size": "20000", "ask_size": "20000", "currency": "GBP"},
            # ULVR.L: healthy quotes
            {"instrument": "ULVR.L", "ts": _fmt_ts(base + timedelta(seconds=50)), "bid": "45.0800", "ask": "45.1200", "bid_size": "4000", "ask_size": "4000", "currency": "GBP"},
            {"instrument": "ULVR.L", "ts": _fmt_ts(base + timedelta(minutes=3)), "bid": "45.0900", "ask": "45.1300", "bid_size": "4000", "ask_size": "4000", "currency": "GBP"},
            {"instrument": "ULVR.L", "ts": _fmt_ts(base + timedelta(minutes=8)), "bid": "45.1000", "ask": "45.1400", "bid_size": "4000", "ask_size": "4000", "currency": "GBP"},
            # NESN.S: healthy quotes, missing CHF FX
            {"instrument": "NESN.S", "ts": _fmt_ts(base + timedelta(seconds=45)), "bid": "92.4000", "ask": "92.4800", "bid_size": "3000", "ask_size": "3000", "currency": "CHF"},
            {"instrument": "NESN.S", "ts": _fmt_ts(base + timedelta(minutes=4)), "bid": "92.4600", "ask": "92.5400", "bid_size": "3000", "ask_size": "3000", "currency": "CHF"},
        ],
        "market_trades": [
            {"instrument": "ULVR.L", "ts": _fmt_ts(base + timedelta(minutes=2)), "price": "45.10", "size": "500", "currency": "GBP", "venue": "XLON", "is_close_auction": False},
            {"instrument": "ULVR.L", "ts": _fmt_ts(base + timedelta(minutes=4)), "price": "45.11", "size": "700", "currency": "GBP", "venue": "XLON", "is_close_auction": False},
            {"instrument": "ULVR.L", "ts": _fmt_ts(base + timedelta(minutes=7)), "price": "45.12", "size": "600", "currency": "GBP", "venue": "XLON", "is_close_auction": False},
            {"instrument": "ULVR.L", "ts": _fmt_ts(base.replace(hour=16, minute=35)), "price": "45.20", "size": "50000", "currency": "GBP", "venue": "XLON", "is_close_auction": True},
        ],
        "fx_rates": [],
    }

    # Remediated dataset after market-data backfill, FX fixing ingestion, and clean drop-copy replay
    remediated = {
        "dataset_name": "failure_drill_remediated_v1",
        "parent_orders": list(faulty["parent_orders"]),
        "child_fills": [f for idx, f in enumerate(faulty["child_fills"]) if idx != 3],  # clean deduplicated feed
        "market_quotes": [
            {"instrument": "LLOY.L", "ts": _fmt_ts(base - timedelta(seconds=10)), "bid": "0.5500", "ask": "0.5516", "bid_size": "60000", "ask_size": "60000", "currency": "GBP"},
            {"instrument": "LLOY.L", "ts": _fmt_ts(base + timedelta(seconds=30)), "bid": "0.5500", "ask": "0.5520", "bid_size": "50000", "ask_size": "50000", "currency": "GBP"},
            {"instrument": "LLOY.L", "ts": _fmt_ts(base + timedelta(minutes=5)), "bid": "0.5510", "ask": "0.5530", "bid_size": "50000", "ask_size": "50000", "currency": "GBP"},
            {"instrument": "BARC.L", "ts": _fmt_ts(base + timedelta(minutes=4, seconds=45)), "bid": "2.1840", "ask": "2.1860", "bid_size": "25000", "ask_size": "25000", "currency": "GBP"},
            {"instrument": "BARC.L", "ts": _fmt_ts(base + timedelta(minutes=6)), "bid": "2.1800", "ask": "2.1820", "bid_size": "25000", "ask_size": "25000", "currency": "GBP"},
            {"instrument": "BARC.L", "ts": _fmt_ts(base + timedelta(minutes=12)), "bid": "2.1780", "ask": "2.1800", "bid_size": "25000", "ask_size": "25000", "currency": "GBP"},
            *faulty["market_quotes"][3:],
        ],
        "market_trades": [
            *faulty["market_trades"],
            {"instrument": "LLOY.L", "ts": _fmt_ts(base + timedelta(minutes=1)), "price": "0.5510", "size": "15000", "currency": "GBP", "venue": "XLON", "is_close_auction": False},
            {"instrument": "LLOY.L", "ts": _fmt_ts(base + timedelta(minutes=4)), "price": "0.5515", "size": "12000", "currency": "GBP", "venue": "XLON", "is_close_auction": False},
            {"instrument": "LLOY.L", "ts": _fmt_ts(base + timedelta(minutes=8)), "price": "0.5520", "size": "18000", "currency": "GBP", "venue": "XLON", "is_close_auction": False},
            {"instrument": "LLOY.L", "ts": _fmt_ts(base.replace(hour=16, minute=35)), "price": "0.5530", "size": "200000", "currency": "GBP", "venue": "XLON", "is_close_auction": True},
            {"instrument": "BARC.L", "ts": _fmt_ts(base + timedelta(minutes=6)), "price": "2.1810", "size": "8000", "currency": "GBP", "venue": "XLON", "is_close_auction": False},
            {"instrument": "BARC.L", "ts": _fmt_ts(base + timedelta(minutes=9)), "price": "2.1800", "size": "9000", "currency": "GBP", "venue": "XLON", "is_close_auction": False},
            {"instrument": "BARC.L", "ts": _fmt_ts(base + timedelta(minutes=12)), "price": "2.1790", "size": "7000", "currency": "GBP", "venue": "XLON", "is_close_auction": False},
            {"instrument": "BARC.L", "ts": _fmt_ts(base.replace(hour=16, minute=35)), "price": "2.1750", "size": "120000", "currency": "GBP", "venue": "XLON", "is_close_auction": True},
            {"instrument": "NESN.S", "ts": _fmt_ts(base + timedelta(minutes=2)), "price": "92.44", "size": "400", "currency": "CHF", "venue": "XSWX", "is_close_auction": False},
            {"instrument": "NESN.S", "ts": _fmt_ts(base + timedelta(minutes=5)), "price": "92.48", "size": "500", "currency": "CHF", "venue": "XSWX", "is_close_auction": False},
            {"instrument": "NESN.S", "ts": _fmt_ts(base + timedelta(minutes=8)), "price": "92.52", "size": "600", "currency": "CHF", "venue": "XSWX", "is_close_auction": False},
            {"instrument": "NESN.S", "ts": _fmt_ts(base.replace(hour=16, minute=35)), "price": "92.60", "size": "40000", "currency": "CHF", "venue": "XSWX", "is_close_auction": True},
        ],
        "fx_rates": [
            {"base_currency": "CHF", "quote_currency": "GBP", "ts": _fmt_ts(base), "rate": "0.892000", "source": "SYNTHETIC_WM"},
        ],
    }
    return faulty, remediated
