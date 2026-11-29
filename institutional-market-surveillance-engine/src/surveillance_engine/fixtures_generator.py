"""Deterministic synthetic fixture generator for offline surveillance development & evaluation.

Generates:
- fixtures/market_context.json
- fixtures/training_events.jsonl (includes normal, benign high-cancel, anomalous, duplicates & out-of-order arrivals)
- fixtures/heldout_events.jsonl (separate instruments/entities/timestamps for unbiased precision/recall evaluation)
- fixtures/failure_recovery_events.jsonl (malformed, PII-violating, GBX-unit, missing-ID, duplicate, out-of-order stream)
- fixtures/ground_truth.json (scenario labels for training & held-out datasets)
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

from surveillance_engine.domain.models import format_utc_timestamp


class _SeqClock:
    def __init__(self, start_iso: str, start_seq: int = 1000, start_evt_idx: int = 0) -> None:
        self._t = datetime.fromisoformat(start_iso.replace("Z", "+00:00")).astimezone(timezone.utc)
        self._seq = start_seq
        self._evt_idx = start_evt_idx

    def at(self, offset_ms: int) -> datetime:
        return self._t + timedelta(milliseconds=offset_ms)

    def next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def next_id(self, prefix: str) -> str:
        self._evt_idx += 1
        return f"{prefix}-{self._evt_idx:05d}"


def _evt(
    clock: _SeqClock,
    prefix: str,
    offset_ms: int,
    instrument: str,
    order_id: str,
    event_type: str,
    side: str,
    quantity: str,
    price: str,
    scenario_id: str,
    account_id: str = "ACC-DEFAULT",
    trader_id: str = "TRD-DEFAULT",
    beneficial_owner_id: str = "BO-DEFAULT",
    desk_id: str = "DESK-EQ-LDN",
    algo_id: str = "ALGO-01",
    participant_role: str = "AGENCY",
    counterparty_order_id: Any = None,
    execution_id: Any = None,
    cancel_reason: Any = None,
    venue: str = "XLON-SIM",
    ingest_delay_ms: int = 12,
) -> Dict[str, Any]:
    ev_ts = clock.at(offset_ms)
    ing_ts = ev_ts + timedelta(milliseconds=ingest_delay_ms)
    eid = clock.next_id(prefix)
    return {
        "event_id": eid,
        "correlation_id": f"CORR-{scenario_id}",
        "event_ts_utc": format_utc_timestamp(ev_ts),
        "ingest_ts_utc": format_utc_timestamp(ing_ts),
        "venue": venue,
        "venue_seq": clock.next_seq(),
        "instrument": instrument,
        "order_id": order_id,
        "event_type": event_type,
        "side": side,
        "quantity": quantity,
        "price": price,
        "currency": "GBP",
        "account_id": account_id,
        "trader_id": trader_id,
        "beneficial_owner_id": beneficial_owner_id,
        "desk_id": desk_id,
        "algo_id": algo_id,
        "participant_role": participant_role,
        "counterparty_order_id": counterparty_order_id,
        "execution_id": execution_id,
        "cancel_reason": cancel_reason,
        "scenario_id": scenario_id,
        "source_system": "SYNTHETIC_FIXTURE",
    }


def _build_market_context() -> Dict[str, Any]:
    snapshots: List[Dict[str, Any]] = []

    def add_snap(
        instrument: str,
        ts: str,
        bid: str,
        ask: str,
        spread_bps: str,
        vol_bps: str,
        state: str = "CONTINUOUS",
        news: bool = False,
    ) -> None:
        b = Decimal(bid)
        a = Decimal(ask)
        mid = ((b + a) / Decimal("2")).quantize(Decimal("0.0001"))
        snapshots.append(
            {
                "instrument": instrument,
                "timestamp_utc": ts,
                "bid_price": bid,
                "ask_price": ask,
                "mid_price": str(mid),
                "spread_bps": spread_bps,
                "volatility_bps": vol_bps,
                "market_state": state,
                "news_flag": news,
                "currency": "GBP",
            }
        )

    # Training instruments (2026-03-10 09:00–09:30 UTC)
    # AZN.L normal continuous
    for minute in (0, 2, 5, 10, 15, 20):
        add_snap("AZN.L", f"2026-03-10T09:{minute:02d}:00.000000Z", "115.1000", "115.2000", "8.68", "12.50")
    # SHEL.L normal continuous + volatility spike at 09:08
    add_snap("SHEL.L", "2026-03-10T09:00:00.000000Z", "26.5800", "26.6200", "15.04", "14.00")
    add_snap("SHEL.L", "2026-03-10T09:08:00.000000Z", "26.4000", "26.6500", "94.25", "52.00", "CONTINUOUS", True)
    add_snap("SHEL.L", "2026-03-10T09:08:05.000000Z", "26.4200", "26.6400", "82.92", "48.50", "CONTINUOUS", True)
    # HSBA.L continuous + auction window at 09:12
    add_snap("HSBA.L", "2026-03-10T09:00:00.000000Z", "7.2400", "7.2500", "13.80", "11.20")
    add_snap("HSBA.L", "2026-03-10T09:12:00.000000Z", "7.2450", "7.2550", "13.79", "18.00", "AUCTION_OPEN")
    add_snap("HSBA.L", "2026-03-10T09:15:00.000000Z", "7.2500", "7.2600", "13.78", "11.50")
    # ULVR.L normal continuous
    add_snap("ULVR.L", "2026-03-10T09:05:00.000000Z", "45.8000", "45.8400", "8.73", "10.80")
    add_snap("ULVR.L", "2026-03-10T09:10:00.000000Z", "45.8200", "45.8600", "8.73", "10.50")
    # BARC.L normal continuous
    add_snap("BARC.L", "2026-03-10T09:05:00.000000Z", "2.4800", "2.4840", "16.12", "15.00")
    add_snap("BARC.L", "2026-03-10T09:14:00.000000Z", "2.4820", "2.4860", "16.10", "14.20")
    # BP.L normal continuous
    add_snap("BP.L", "2026-03-10T09:16:00.000000Z", "4.8200", "4.8260", "12.44", "13.00")
    add_snap("BP.L", "2026-03-10T09:16:08.000000Z", "4.8220", "4.8280", "12.43", "13.20")

    # Held-out instruments (2026-03-11 10:00–10:30 UTC)
    add_snap("RIO.L", "2026-03-11T10:00:00.000000Z", "51.4000", "51.4400", "7.78", "12.00")
    add_snap("RIO.L", "2026-03-11T10:00:10.000000Z", "51.4100", "51.4500", "7.78", "12.10")
    add_snap("GSK.L", "2026-03-11T10:03:00.000000Z", "15.9000", "15.9200", "12.57", "11.40")
    add_snap("GSK.L", "2026-03-11T10:03:10.000000Z", "15.9050", "15.9250", "12.57", "11.50")
    add_snap("LLOY.L", "2026-03-11T10:06:00.000000Z", "0.6100", "0.6110", "16.38", "14.50")
    add_snap("LLOY.L", "2026-03-11T10:06:05.000000Z", "0.6102", "0.6112", "16.37", "14.40")
    add_snap("VOD.L", "2026-03-11T10:09:00.000000Z", "0.7200", "0.7220", "27.74", "55.00", "CONTINUOUS", True)
    add_snap("VOD.L", "2026-03-11T10:09:05.000000Z", "0.7190", "0.7215", "34.71", "51.00", "CONTINUOUS", True)
    add_snap("DGE.L", "2026-03-11T10:12:00.000000Z", "25.1000", "25.1400", "15.92", "10.90")
    add_snap("DGE.L", "2026-03-11T10:12:05.000000Z", "25.1100", "25.1500", "15.92", "11.00")
    add_snap("NG.L", "2026-03-11T10:15:00.000000Z", "9.8500", "9.8600", "10.15", "9.80")
    add_snap("NG.L", "2026-03-11T10:15:05.000000Z", "9.8520", "9.8620", "10.15", "9.90")
    add_snap("BATS.L", "2026-03-11T10:18:00.000000Z", "28.4000", "28.4400", "14.07", "13.10")
    add_snap("BATS.L", "2026-03-11T10:18:05.000000Z", "28.4050", "28.4450", "14.07", "13.00")
    add_snap("AAL.L", "2026-03-11T10:21:00.000000Z", "23.1000", "23.1400", "17.30", "16.00")
    add_snap("AAL.L", "2026-03-11T10:21:05.000000Z", "23.1100", "23.1500", "17.29", "15.80")
    add_snap("PRU.L", "2026-03-11T10:24:00.000000Z", "7.5000", "7.5100", "13.32", "11.00", "VOLATILITY_INTERRUPTION")

    return {
        "fixture_version": "1.0.0",
        "license": "100% synthetic market reference snapshots created for offline surveillance testing.",
        "currency_convention": "Major currency units (GBP), never minor pence (GBX).",
        "snapshots": snapshots,
    }


def _build_training_dataset() -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    events: List[Dict[str, Any]] = []
    gt: List[Dict[str, Any]] = []

    # 1. BENIGN: Normal VWAP institutional execution on AZN.L
    c1 = _SeqClock("2026-03-10T09:00:01.000000Z", start_seq=1000, start_evt_idx=100)
    for i in range(6):
        oid = f"TRN-NORM-{i:02d}"
        events.append(_evt(c1, "TRN", i * 800, "AZN.L", oid, "NEW_ORDER", "BUY", "100", "115.1800", "TRN-S01-NORMAL", account_id="ACC-INST-01", trader_id="TRD-01", beneficial_owner_id="BO-PENSION-01", algo_id="VWAP-01"))
        events.append(_evt(c1, "TRN", i * 800 + 250, "AZN.L", oid, "FILL", "BUY", "100", "115.1800", "TRN-S01-NORMAL", account_id="ACC-INST-01", trader_id="TRD-01", beneficial_owner_id="BO-PENSION-01", algo_id="VWAP-01", execution_id=f"EX-NORM-{i}"))
    gt.append({
        "scenario_id": "TRN-S01-NORMAL",
        "label": "BENIGN",
        "expected_indicator": None,
        "category": "normal_execution",
        "is_benign_high_cancel": False,
    })

    # 2. BENIGN HIGH-CANCEL: Registered market maker two-sided balanced quote refreshes on AZN.L
    c2 = _SeqClock("2026-03-10T09:02:01.000000Z", start_seq=2000, start_evt_idx=200)
    for i in range(12):
        side = "BUY" if i % 2 == 0 else "SELL"
        px = "115.1000" if side == "BUY" else "115.2000"
        oid = f"TRN-MM-{i:02d}"
        events.append(_evt(c2, "TRN", i * 300, "AZN.L", oid, "NEW_ORDER", side, "150", px, "TRN-S02-BENIGN-MM", account_id="ACC-MM-LDN", trader_id="TRD-MM-01", beneficial_owner_id="BO-MM-FIRM", algo_id="MM-QUOTE-01", participant_role="REGISTERED_MM"))
        events.append(_evt(c2, "TRN", i * 300 + 220, "AZN.L", oid, "CANCEL", side, "150", px, "TRN-S02-BENIGN-MM", account_id="ACC-MM-LDN", trader_id="TRD-MM-01", beneficial_owner_id="BO-MM-FIRM", algo_id="MM-QUOTE-01", participant_role="REGISTERED_MM", cancel_reason="QUOTE_REFRESH"))
    gt.append({
        "scenario_id": "TRN-S02-BENIGN-MM",
        "label": "BENIGN",
        "expected_indicator": None,
        "category": "benign_high_cancel_mm",
        "is_benign_high_cancel": True,
    })

    # 3. BENIGN HIGH-CANCEL: Volatility-spike repricing on SHEL.L (volatility_bps=52 > 35)
    c3 = _SeqClock("2026-03-10T09:08:01.000000Z", start_seq=3000, start_evt_idx=300)
    for i in range(10):
        oid = f"TRN-VOL-{i:02d}"
        events.append(_evt(c3, "TRN", i * 350, "SHEL.L", oid, "NEW_ORDER", "BUY", "200", "26.4400", "TRN-S03-BENIGN-VOL", account_id="ACC-SOR-01", trader_id="TRD-SOR-01", beneficial_owner_id="BO-ASSET-02", algo_id="SOR-PEG-01"))
        events.append(_evt(c3, "TRN", i * 350 + 180, "SHEL.L", oid, "CANCEL", "BUY", "200", "26.4400", "TRN-S03-BENIGN-VOL", account_id="ACC-SOR-01", trader_id="TRD-SOR-01", beneficial_owner_id="BO-ASSET-02", algo_id="SOR-PEG-01", cancel_reason="TOP_OF_BOOK_MOVE"))
    gt.append({
        "scenario_id": "TRN-S03-BENIGN-VOL",
        "label": "BENIGN",
        "expected_indicator": None,
        "category": "benign_high_cancel_volatility",
        "is_benign_high_cancel": True,
    })

    # 4. BENIGN HIGH-CANCEL: Kill-switch mass-cancel on ULVR.L
    c4 = _SeqClock("2026-03-10T09:05:01.000000Z", start_seq=4000, start_evt_idx=400)
    for i in range(10):
        oid = f"TRN-KS-{i:02d}"
        events.append(_evt(c4, "TRN", i * 100, "ULVR.L", oid, "NEW_ORDER", "SELL", "100", "45.8400", "TRN-S04-BENIGN-KS", account_id="ACC-CTRL-01", trader_id="TRD-CTRL-01", beneficial_owner_id="BO-FUND-03", algo_id="STATARB-02"))
        events.append(_evt(c4, "TRN", i * 100 + 120, "ULVR.L", oid, "CANCEL", "SELL", "100", "45.8400", "TRN-S04-BENIGN-KS", account_id="ACC-CTRL-01", trader_id="TRD-CTRL-01", beneficial_owner_id="BO-FUND-03", algo_id="STATARB-02", cancel_reason="KILL_SWITCH"))
    gt.append({
        "scenario_id": "TRN-S04-BENIGN-KS",
        "label": "BENIGN",
        "expected_indicator": None,
        "category": "benign_high_cancel_kill_switch",
        "is_benign_high_cancel": True,
    })

    # 5. ANOMALOUS IND-UCR-01: Rapid one-sided fleeting cancel burst on ULVR.L (calm market, agency role)
    c5 = _SeqClock("2026-03-10T09:10:01.000000Z", start_seq=5000, start_evt_idx=500)
    ucr_events: List[Dict[str, Any]] = []
    for i in range(12):
        oid = f"TRN-UCR-{i:02d}"
        ev_new = _evt(c5, "TRN", i * 250, "ULVR.L", oid, "NEW_ORDER", "BUY", "400", "45.8200", "TRN-S05-ANOM-UCR", account_id="ACC-ALPHA-99", trader_id="TRD-ALPHA-99", beneficial_owner_id="BO-ALPHA-99", algo_id="BURST-01")
        ev_cxl = _evt(c5, "TRN", i * 250 + 95, "ULVR.L", oid, "CANCEL", "BUY", "400", "45.8200", "TRN-S05-ANOM-UCR", account_id="ACC-ALPHA-99", trader_id="TRD-ALPHA-99", beneficial_owner_id="BO-ALPHA-99", algo_id="BURST-01", cancel_reason="CLIENT_CANCEL")
        ucr_events.extend([ev_new, ev_cxl])
    # Deliberately inject 2 duplicate messages and swap arrival order of 2 events to prove resilience!
    events.extend(ucr_events[:4])
    events.append(dict(ucr_events[2]))  # exact duplicate
    events.append(ucr_events[5])  # out of order (cancel arrives before new)
    events.append(ucr_events[4])
    events.extend(ucr_events[6:])
    events.append(dict(ucr_events[-1], ingest_ts_utc="2026-03-10T09:10:15.000000Z"))  # semantic duplicate with later ingest_ts
    gt.append({
        "scenario_id": "TRN-S05-ANOM-UCR",
        "label": "ANOMALOUS",
        "expected_indicator": "IND-UCR-01",
        "category": "anomalous_ucr",
        "is_benign_high_cancel": False,
    })

    # 6. ANOMALOUS IND-PST-02: Potential self-trading match on BARC.L (same account, trader, BO)
    c6 = _SeqClock("2026-03-10T09:14:01.000000Z", start_seq=6000, start_evt_idx=600)
    events.append(_evt(c6, "TRN", 0, "BARC.L", "TRN-PST-B1", "NEW_ORDER", "BUY", "2500", "2.4840", "TRN-S06-ANOM-PST", account_id="ACC-PROP-77", trader_id="TRD-PROP-77", beneficial_owner_id="BO-PROP-77", desk_id="DESK-PROP-1", algo_id="MANUAL-EXEC"))
    events.append(_evt(c6, "TRN", 120, "BARC.L", "TRN-PST-S1", "NEW_ORDER", "SELL", "2500", "2.4840", "TRN-S06-ANOM-PST", account_id="ACC-PROP-77", trader_id="TRD-PROP-77", beneficial_owner_id="BO-PROP-77", desk_id="DESK-PROP-1", algo_id="MANUAL-EXEC"))
    events.append(_evt(c6, "TRN", 180, "BARC.L", "TRN-PST-B1", "FILL", "BUY", "2500", "2.4840", "TRN-S06-ANOM-PST", account_id="ACC-PROP-77", trader_id="TRD-PROP-77", beneficial_owner_id="BO-PROP-77", desk_id="DESK-PROP-1", algo_id="MANUAL-EXEC", counterparty_order_id="TRN-PST-S1", execution_id="EX-PST-001"))
    events.append(_evt(c6, "TRN", 185, "BARC.L", "TRN-PST-S1", "FILL", "SELL", "2500", "2.4840", "TRN-S06-ANOM-PST", account_id="ACC-PROP-77", trader_id="TRD-PROP-77", beneficial_owner_id="BO-PROP-77", desk_id="DESK-PROP-1", algo_id="MANUAL-EXEC", counterparty_order_id="TRN-PST-B1", execution_id="EX-PST-001"))
    gt.append({
        "scenario_id": "TRN-S06-ANOM-PST",
        "label": "ANOMALOUS",
        "expected_indicator": "IND-PST-02",
        "category": "anomalous_pst",
        "is_benign_high_cancel": False,
    })

    # 7. ANOMALOUS IND-LAY-03: Layering-like pattern on BP.L (5 layered BUY orders across 4 levels, SELL fill, rapid cancel wave)
    c7 = _SeqClock("2026-03-10T09:16:01.000000Z", start_seq=7000, start_evt_idx=700)
    layer_prices = ["4.8200", "4.8190", "4.8180", "4.8170", "4.8160"]
    events.append(_evt(c7, "TRN", 0, "BP.L", "TRN-LAY-EXEC", "NEW_ORDER", "SELL", "500", "4.8260", "TRN-S07-ANOM-LAY", account_id="ACC-LAY-55", trader_id="TRD-LAY-55", beneficial_owner_id="BO-LAY-55", algo_id="LADDER-X"))
    for idx, lpx in enumerate(layer_prices):
        events.append(_evt(c7, "TRN", 200 + idx * 150, "BP.L", f"TRN-LAY-L{idx}", "NEW_ORDER", "BUY", "600", lpx, "TRN-S07-ANOM-LAY", account_id="ACC-LAY-55", trader_id="TRD-LAY-55", beneficial_owner_id="BO-LAY-55", algo_id="LADDER-X"))
    # Opposite-side SELL executes
    events.append(_evt(c7, "TRN", 1600, "BP.L", "TRN-LAY-EXEC", "FILL", "SELL", "500", "4.8260", "TRN-S07-ANOM-LAY", account_id="ACC-LAY-55", trader_id="TRD-LAY-55", beneficial_owner_id="BO-LAY-55", algo_id="LADDER-X", execution_id="EX-LAY-001"))
    # All 5 BUY layers rapidly canceled 200-650ms after the SELL fill
    for idx, lpx in enumerate(layer_prices):
        events.append(_evt(c7, "TRN", 1800 + idx * 100, "BP.L", f"TRN-LAY-L{idx}", "CANCEL", "BUY", "600", lpx, "TRN-S07-ANOM-LAY", account_id="ACC-LAY-55", trader_id="TRD-LAY-55", beneficial_owner_id="BO-LAY-55", algo_id="LADDER-X", cancel_reason="CLIENT_CANCEL"))
    gt.append({
        "scenario_id": "TRN-S07-ANOM-LAY",
        "label": "ANOMALOUS",
        "expected_indicator": "IND-LAY-03",
        "category": "anomalous_layering",
        "is_benign_high_cancel": False,
    })

    # 8. BENIGN HIGH-CANCEL: Auction-window cancels on HSBA.L (AUCTION_OPEN exempt)
    c8 = _SeqClock("2026-03-10T09:12:01.000000Z", start_seq=8000, start_evt_idx=800)
    for i in range(10):
        oid = f"TRN-AUC-{i:02d}"
        events.append(_evt(c8, "TRN", i * 150, "HSBA.L", oid, "NEW_ORDER", "BUY", "500", "7.2500", "TRN-S08-BENIGN-AUC", account_id="ACC-AUC-01", trader_id="TRD-AUC-01", beneficial_owner_id="BO-AUC-01", algo_id="AUCTION-01"))
        events.append(_evt(c8, "TRN", i * 150 + 110, "HSBA.L", oid, "CANCEL", "BUY", "500", "7.2500", "TRN-S08-BENIGN-AUC", account_id="ACC-AUC-01", trader_id="TRD-AUC-01", beneficial_owner_id="BO-AUC-01", algo_id="AUCTION-01", cancel_reason="AUCTION_ADJUST"))
    gt.append({
        "scenario_id": "TRN-S08-BENIGN-AUC",
        "label": "BENIGN",
        "expected_indicator": None,
        "category": "benign_high_cancel_auction",
        "is_benign_high_cancel": True,
    })

    return events, gt


def _build_heldout_dataset() -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    events: List[Dict[str, Any]] = []
    gt: List[Dict[str, Any]] = []

    # H01 BENIGN: Normal multi-tranche institutional order on RIO.L
    c1 = _SeqClock("2026-03-11T10:00:01.000000Z", start_seq=11000, start_evt_idx=1100)
    for i in range(5):
        oid = f"HO-NORM-{i:02d}"
        events.append(_evt(c1, "HO", i * 1200, "RIO.L", oid, "NEW_ORDER", "SELL", "120", "51.4300", "HO-S01-NORMAL", account_id="ACC-HO-NORM", trader_id="TRD-HO-1", beneficial_owner_id="BO-HO-1", algo_id="TWAP-01"))
        events.append(_evt(c1, "HO", i * 1200 + 600, "RIO.L", oid, "FILL", "SELL", "120", "51.4300", "HO-S01-NORMAL", account_id="ACC-HO-NORM", trader_id="TRD-HO-1", beneficial_owner_id="BO-HO-1", algo_id="TWAP-01", execution_id=f"EX-HO-N{i}"))
    gt.append({"scenario_id": "HO-S01-NORMAL", "label": "BENIGN", "expected_indicator": None, "category": "normal_execution", "is_benign_high_cancel": False})

    # H02 BENIGN HIGH-CANCEL: Registered Liquidity Provider two-sided quotes on GSK.L
    c2 = _SeqClock("2026-03-11T10:03:01.000000Z", start_seq=12000, start_evt_idx=1200)
    for i in range(14):
        side = "BUY" if i % 2 == 0 else "SELL"
        px = "15.9000" if side == "BUY" else "15.9200"
        oid = f"HO-LP-{i:02d}"
        events.append(_evt(c2, "HO", i * 250, "GSK.L", oid, "NEW_ORDER", side, "300", px, "HO-S02-BENIGN-LP", account_id="ACC-HO-LP", trader_id="TRD-HO-LP", beneficial_owner_id="BO-HO-LP", algo_id="LP-ENGINE", participant_role="LIQUIDITY_PROVIDER"))
        events.append(_evt(c2, "HO", i * 250 + 210, "GSK.L", oid, "CANCEL", side, "300", px, "HO-S02-BENIGN-LP", account_id="ACC-HO-LP", trader_id="TRD-HO-LP", beneficial_owner_id="BO-HO-LP", algo_id="LP-ENGINE", participant_role="LIQUIDITY_PROVIDER", cancel_reason="QUOTE_REFRESH"))
    gt.append({"scenario_id": "HO-S02-BENIGN-LP", "label": "BENIGN", "expected_indicator": None, "category": "benign_high_cancel_mm", "is_benign_high_cancel": True})

    # H03 BENIGN HIGH-CANCEL: High-volatility repricing on VOD.L (vol_bps=55)
    c3 = _SeqClock("2026-03-11T10:09:01.000000Z", start_seq=13000, start_evt_idx=1300)
    for i in range(11):
        oid = f"HO-VOL-{i:02d}"
        events.append(_evt(c3, "HO", i * 300, "VOD.L", oid, "NEW_ORDER", "SELL", "1000", "0.7210", "HO-S03-BENIGN-VOL", account_id="ACC-HO-VOL", trader_id="TRD-HO-VOL", beneficial_owner_id="BO-HO-VOL", algo_id="SOR-02"))
        events.append(_evt(c3, "HO", i * 300 + 170, "VOD.L", oid, "CANCEL", "SELL", "1000", "0.7210", "HO-S03-BENIGN-VOL", account_id="ACC-HO-VOL", trader_id="TRD-HO-VOL", beneficial_owner_id="BO-HO-VOL", algo_id="SOR-02", cancel_reason="MARKET_MOVE"))
    gt.append({"scenario_id": "HO-S03-BENIGN-VOL", "label": "BENIGN", "expected_indicator": None, "category": "benign_high_cancel_volatility", "is_benign_high_cancel": True})

    # H04 BENIGN HIGH-CANCEL: Volatility interruption state on PRU.L
    c4 = _SeqClock("2026-03-11T10:24:01.000000Z", start_seq=14000, start_evt_idx=1400)
    for i in range(10):
        oid = f"HO-VINT-{i:02d}"
        events.append(_evt(c4, "HO", i * 180, "PRU.L", oid, "NEW_ORDER", "BUY", "400", "7.5000", "HO-S04-BENIGN-VINT", account_id="ACC-HO-VINT", trader_id="TRD-HO-VI", beneficial_owner_id="BO-HO-VI", algo_id="SWEEP-01"))
        events.append(_evt(c4, "HO", i * 180 + 100, "PRU.L", oid, "CANCEL", "BUY", "400", "7.5000", "HO-S04-BENIGN-VINT", account_id="ACC-HO-VINT", trader_id="TRD-HO-VI", beneficial_owner_id="BO-HO-VI", algo_id="SWEEP-01", cancel_reason="HALT_PULL"))
    gt.append({"scenario_id": "HO-S04-BENIGN-VINT", "label": "BENIGN", "expected_indicator": None, "category": "benign_high_cancel_halt", "is_benign_high_cancel": True})

    # H05 BENIGN: Opposing fills on LLOY.L with MISSING entity identifiers (must NOT inflate PST alerts!)
    c5 = _SeqClock("2026-03-11T10:06:01.000000Z", start_seq=15000, start_evt_idx=1500)
    events.append(_evt(c5, "HO", 0, "LLOY.L", "HO-NOID-B1", "NEW_ORDER", "BUY", "5000", "0.6105", "HO-S05-BENIGN-NOID", account_id="", trader_id="", beneficial_owner_id="", algo_id="OMNIBUS-X"))
    events.append(_evt(c5, "HO", 50, "LLOY.L", "HO-NOID-S1", "NEW_ORDER", "SELL", "5000", "0.6105", "HO-S05-BENIGN-NOID", account_id="", trader_id="", beneficial_owner_id="", algo_id="OMNIBUS-Y"))
    events.append(_evt(c5, "HO", 100, "LLOY.L", "HO-NOID-B1", "FILL", "BUY", "5000", "0.6105", "HO-S05-BENIGN-NOID", account_id="", trader_id="", beneficial_owner_id="", algo_id="OMNIBUS-X", execution_id="EX-NOID-1"))
    events.append(_evt(c5, "HO", 105, "LLOY.L", "HO-NOID-S1", "FILL", "SELL", "5000", "0.6105", "HO-S05-BENIGN-NOID", account_id="", trader_id="", beneficial_owner_id="", algo_id="OMNIBUS-Y", execution_id="EX-NOID-1"))
    gt.append({"scenario_id": "HO-S05-BENIGN-NOID", "label": "BENIGN", "expected_indicator": None, "category": "missing_id_cross_no_inflation", "is_benign_high_cancel": False})

    # H06 ANOMALOUS IND-UCR-01: Fleeting cancel burst on DGE.L
    c6 = _SeqClock("2026-03-11T10:12:01.000000Z", start_seq=16000, start_evt_idx=1600)
    for i in range(11):
        oid = f"HO-UCR-{i:02d}"
        events.append(_evt(c6, "HO", i * 220, "DGE.L", oid, "NEW_ORDER", "SELL", "300", "25.1400", "HO-S06-ANOM-UCR", account_id="ACC-HO-UCR", trader_id="TRD-HO-UCR", beneficial_owner_id="BO-HO-UCR", algo_id="FAST-CXL"))
        events.append(_evt(c6, "HO", i * 220 + 80, "DGE.L", oid, "CANCEL", "SELL", "300", "25.1400", "HO-S06-ANOM-UCR", account_id="ACC-HO-UCR", trader_id="TRD-HO-UCR", beneficial_owner_id="BO-HO-UCR", algo_id="FAST-CXL", cancel_reason="CLIENT_CANCEL"))
    gt.append({"scenario_id": "HO-S06-ANOM-UCR", "label": "ANOMALOUS", "expected_indicator": "IND-UCR-01", "category": "anomalous_ucr", "is_benign_high_cancel": False})

    # H07 ANOMALOUS IND-PST-02: Potential self-trading on NG.L (shared beneficial_owner_id & account_id)
    c7 = _SeqClock("2026-03-11T10:15:01.000000Z", start_seq=17000, start_evt_idx=1700)
    events.append(_evt(c7, "HO", 0, "NG.L", "HO-PST-B1", "NEW_ORDER", "BUY", "1200", "9.8550", "HO-S07-ANOM-PST", account_id="ACC-HO-WASH", trader_id="TRD-HO-WASH", beneficial_owner_id="BO-HO-WASH", desk_id="DESK-A", algo_id="EXEC-A"))
    events.append(_evt(c7, "HO", 90, "NG.L", "HO-PST-S1", "NEW_ORDER", "SELL", "1200", "9.8550", "HO-S07-ANOM-PST", account_id="ACC-HO-WASH", trader_id="TRD-HO-WASH", beneficial_owner_id="BO-HO-WASH", desk_id="DESK-A", algo_id="EXEC-A"))
    events.append(_evt(c7, "HO", 150, "NG.L", "HO-PST-B1", "FILL", "BUY", "1200", "9.8550", "HO-S07-ANOM-PST", account_id="ACC-HO-WASH", trader_id="TRD-HO-WASH", beneficial_owner_id="BO-HO-WASH", desk_id="DESK-A", algo_id="EXEC-A", counterparty_order_id="HO-PST-S1", execution_id="EX-HO-PST1"))
    events.append(_evt(c7, "HO", 155, "NG.L", "HO-PST-S1", "FILL", "SELL", "1200", "9.8550", "HO-S07-ANOM-PST", account_id="ACC-HO-WASH", trader_id="TRD-HO-WASH", beneficial_owner_id="BO-HO-WASH", desk_id="DESK-A", algo_id="EXEC-A", counterparty_order_id="HO-PST-B1", execution_id="EX-HO-PST1"))
    gt.append({"scenario_id": "HO-S07-ANOM-PST", "label": "ANOMALOUS", "expected_indicator": "IND-PST-02", "category": "anomalous_pst", "is_benign_high_cancel": False})

    # H08 ANOMALOUS IND-LAY-03: Layering-like pattern on BATS.L (4 SELL layers across 4 levels, BUY fill, rapid cancel)
    c8 = _SeqClock("2026-03-11T10:18:01.000000Z", start_seq=18000, start_evt_idx=1800)
    sell_layers = ["28.4400", "28.4450", "28.4500", "28.4550"]
    events.append(_evt(c8, "HO", 0, "BATS.L", "HO-LAY-EXEC", "NEW_ORDER", "BUY", "200", "28.4050", "HO-S08-ANOM-LAY", account_id="ACC-HO-LAY", trader_id="TRD-HO-LAY", beneficial_owner_id="BO-HO-LAY", algo_id="SPOOF-SIM"))
    for idx, spx in enumerate(sell_layers):
        events.append(_evt(c8, "HO", 150 + idx * 120, "BATS.L", f"HO-LAY-S{idx}", "NEW_ORDER", "SELL", "300", spx, "HO-S08-ANOM-LAY", account_id="ACC-HO-LAY", trader_id="TRD-HO-LAY", beneficial_owner_id="BO-HO-LAY", algo_id="SPOOF-SIM"))
    events.append(_evt(c8, "HO", 1200, "BATS.L", "HO-LAY-EXEC", "FILL", "BUY", "200", "28.4050", "HO-S08-ANOM-LAY", account_id="ACC-HO-LAY", trader_id="TRD-HO-LAY", beneficial_owner_id="BO-HO-LAY", algo_id="SPOOF-SIM", execution_id="EX-HO-LAY1"))
    for idx, spx in enumerate(sell_layers):
        events.append(_evt(c8, "HO", 1380 + idx * 90, "BATS.L", f"HO-LAY-S{idx}", "CANCEL", "SELL", "300", spx, "HO-S08-ANOM-LAY", account_id="ACC-HO-LAY", trader_id="TRD-HO-LAY", beneficial_owner_id="BO-HO-LAY", algo_id="SPOOF-SIM", cancel_reason="CLIENT_CANCEL"))
    gt.append({"scenario_id": "HO-S08-ANOM-LAY", "label": "ANOMALOUS", "expected_indicator": "IND-LAY-03", "category": "anomalous_layering", "is_benign_high_cancel": False})

    # H09 ANOMALOUS IND-UCR-01: Second held-out fleeting cancel burst on AAL.L
    c9 = _SeqClock("2026-03-11T10:21:01.000000Z", start_seq=19000, start_evt_idx=1900)
    for i in range(10):
        oid = f"HO-UCR2-{i:02d}"
        events.append(_evt(c9, "HO", i * 240, "AAL.L", oid, "NEW_ORDER", "BUY", "250", "23.1100", "HO-S09-ANOM-UCR2", account_id="ACC-HO-UCR2", trader_id="TRD-HO-UCR2", beneficial_owner_id="BO-HO-UCR2", algo_id="BURST-02"))
        events.append(_evt(c9, "HO", i * 240 + 110, "AAL.L", oid, "CANCEL", "BUY", "250", "23.1100", "HO-S09-ANOM-UCR2", account_id="ACC-HO-UCR2", trader_id="TRD-HO-UCR2", beneficial_owner_id="BO-HO-UCR2", algo_id="BURST-02", cancel_reason="CLIENT_CANCEL"))
    gt.append({"scenario_id": "HO-S09-ANOM-UCR2", "label": "ANOMALOUS", "expected_indicator": "IND-UCR-01", "category": "anomalous_ucr", "is_benign_high_cancel": False})

    return events, gt


def _build_failure_recovery_dataset() -> List[Dict[str, Any]]:
    """Edge-case & failure/recovery stream: PII rejection, GBX unit rejection, naive TS, duplicates, out-of-order, missing IDs."""
    c = _SeqClock("2026-03-10T09:15:01.000000Z")
    valid_pair = [
        _evt(c, "FAIL", 0, "HSBA.L", "FAIL-ORD-B1", "NEW_ORDER", "BUY", "1000", "7.2550", "FAIL-REC-01", account_id="ACC-REC-01", trader_id="TRD-REC-01", beneficial_owner_id="BO-REC-01"),
        _evt(c, "FAIL", 60, "HSBA.L", "FAIL-ORD-S1", "NEW_ORDER", "SELL", "1000", "7.2550", "FAIL-REC-01", account_id="ACC-REC-01", trader_id="TRD-REC-01", beneficial_owner_id="BO-REC-01"),
        _evt(c, "FAIL", 120, "HSBA.L", "FAIL-ORD-B1", "FILL", "BUY", "1000", "7.2550", "FAIL-REC-01", account_id="ACC-REC-01", trader_id="TRD-REC-01", beneficial_owner_id="BO-REC-01", counterparty_order_id="FAIL-ORD-S1", execution_id="EX-REC-1"),
        _evt(c, "FAIL", 125, "HSBA.L", "FAIL-ORD-S1", "FILL", "SELL", "1000", "7.2550", "FAIL-REC-01", account_id="ACC-REC-01", trader_id="TRD-REC-01", beneficial_owner_id="BO-REC-01", counterparty_order_id="FAIL-ORD-B1", execution_id="EX-REC-1"),
    ]
    bad_records: List[Dict[str, Any]] = [
        # Unmasked PII violation (must be rejected)
        dict(valid_pair[0], event_id="FAIL-PII-01", email="trader@example.invalid"),
        # GBX minor currency unit (must be rejected)
        dict(valid_pair[0], event_id="FAIL-GBX-01", currency="GBX", price="725.50"),
        # Naive timestamp without UTC offset (must be rejected)
        dict(valid_pair[0], event_id="FAIL-NAIVE-TS-01", event_ts_utc="2026-03-10T09:15:01"),
        # Negative quantity (must be rejected)
        dict(valid_pair[0], event_id="FAIL-NEG-QTY-01", quantity="-50"),
    ]
    # Deliver valid pair in reversed order + duplicate copies alongside malformed records
    return [
        bad_records[0],
        valid_pair[3],
        valid_pair[2],
        bad_records[1],
        dict(valid_pair[2]),  # exact duplicate
        bad_records[2],
        valid_pair[1],
        valid_pair[0],
        dict(valid_pair[3], ingest_ts_utc="2026-03-10T09:15:09.000000Z"),  # semantic duplicate
        bad_records[3],
    ]


def generate_all_fixtures(fixtures_dir: Path) -> Dict[str, int]:
    """Write all deterministic synthetic fixtures to fixtures_dir and return record counts."""
    fixtures_dir.mkdir(parents=True, exist_ok=True)

    market_ctx = _build_market_context()
    training_events, training_gt = _build_training_dataset()
    heldout_events, heldout_gt = _build_heldout_dataset()
    failure_events = _build_failure_recovery_dataset()

    (fixtures_dir / "market_context.json").write_text(
        json.dumps(market_ctx, indent=2) + "\n", encoding="utf-8"
    )
    _write_jsonl(fixtures_dir / "training_events.jsonl", training_events)
    _write_jsonl(fixtures_dir / "heldout_events.jsonl", heldout_events)
    _write_jsonl(fixtures_dir / "failure_recovery_events.jsonl", failure_events)

    ground_truth = {
        "fixture_version": "1.0.0",
        "disclaimer": "Synthetic scenario labels for precision/recall evaluation of surveillance indicators only.",
        "training": training_gt,
        "heldout": heldout_gt,
    }
    (fixtures_dir / "ground_truth.json").write_text(
        json.dumps(ground_truth, indent=2) + "\n", encoding="utf-8"
    )

    return {
        "market_snapshots": len(market_ctx["snapshots"]),
        "training_events": len(training_events),
        "heldout_events": len(heldout_events),
        "failure_recovery_events": len(failure_events),
        "training_scenarios": len(training_gt),
        "heldout_scenarios": len(heldout_gt),
    }


def _write_jsonl(path: Path, rows: List[Dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
