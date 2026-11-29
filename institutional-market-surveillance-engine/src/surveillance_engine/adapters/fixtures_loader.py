"""Local fixture loaders and optional Project 25/27 event-source normalizers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from surveillance_engine.domain.models import (
    MarketSnapshot,
    PRICE_QUANTUM,
    parse_utc_timestamp,
    to_decimal,
)


def load_json_file(path: Path) -> Dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return data


def load_jsonl_events(path: Path) -> List[Dict[str, Any]]:
    """Load raw order events from a JSONL or JSON array/object file."""
    if path.suffix.lower() == ".json":
        with path.open("r", encoding="utf-8") as fh:
            payload = json.load(fh)
        if isinstance(payload, list):
            return payload
        if isinstance(payload, dict) and isinstance(payload.get("events"), list):
            return payload["events"]
        raise ValueError(f"Unsupported JSON event fixture structure in {path}")

    records: List[Dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as fh:
        for line_no, raw_line in enumerate(fh, start=1):
            line = raw_line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError as exc:
                # Preserve malformed record marker so ingestion stats record failure instead of crashing
                records.append({"_malformed_line": line_no, "_parse_error": str(exc)})
    return records


def load_market_snapshots(path: Path) -> List[MarketSnapshot]:
    payload = load_json_file(path)
    raw_snaps = payload.get("snapshots", [])
    snapshots: List[MarketSnapshot] = []
    for item in raw_snaps:
        bid = to_decimal(item["bid_price"], PRICE_QUANTUM)
        ask = to_decimal(item["ask_price"], PRICE_QUANTUM)
        mid = to_decimal(item.get("mid_price", (bid + ask) / 2), PRICE_QUANTUM)
        snapshots.append(
            MarketSnapshot(
                instrument=str(item["instrument"]).upper(),
                timestamp_utc=parse_utc_timestamp(str(item["timestamp_utc"])),
                bid_price=bid,
                ask_price=ask,
                mid_price=mid,
                spread_bps=to_decimal(item["spread_bps"]),
                volatility_bps=to_decimal(item["volatility_bps"]),
                market_state=str(item.get("market_state", "CONTINUOUS")).upper(),
                news_flag=bool(item.get("news_flag", False)),
                currency=str(item.get("currency", "GBP")).upper(),
            )
        )
    return snapshots


class JsonlEventSource:
    """EventSourcePort adapter backed by local JSONL or JSON fixture files."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def load_events(self) -> Iterable[Dict[str, Any]]:
        return load_jsonl_events(self._path)


class JsonMarketContextSource:
    """MarketContextPort adapter backed by local JSON market snapshots."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def load_snapshots(self) -> Sequence[MarketSnapshot]:
        return load_market_snapshots(self._path)


def normalize_fix_gateway_event(
    fix_order: Dict[str, Any],
    venue: str = "XLON-SIM",
    seq: int = 1,
) -> Dict[str, Any]:
    """Optional adapter mapping Project 25 (FIX gateway) order records to canonical OrderEvent dict."""
    cl_ord_id = str(fix_order.get("cl_ord_id") or fix_order.get("order_id") or "FIX-UNKNOWN")
    ts = str(fix_order.get("timestamp_utc") or fix_order.get("transact_time_utc") or "2026-03-10T09:30:00.000000Z")
    event_type = str(fix_order.get("event_type") or "NEW_ORDER").upper()
    return {
        "event_id": str(fix_order.get("event_id") or f"FIX-{cl_ord_id}-{seq}"),
        "correlation_id": str(fix_order.get("correlation_id") or f"CORR-FIX-{cl_ord_id}"),
        "event_ts_utc": ts,
        "ingest_ts_utc": ts,
        "venue": str(fix_order.get("venue") or venue).upper(),
        "venue_seq": int(fix_order.get("venue_seq", seq)),
        "instrument": str(fix_order.get("symbol") or fix_order.get("instrument", "")).upper(),
        "order_id": cl_ord_id,
        "event_type": event_type,
        "side": str(fix_order.get("side", "BUY")).upper(),
        "quantity": str(fix_order.get("order_qty") or fix_order.get("quantity", "0")),
        "price": str(fix_order.get("price") or fix_order.get("limit_price", "0")),
        "currency": str(fix_order.get("currency", "GBP")).upper(),
        "account_id": fix_order.get("account") or fix_order.get("account_id"),
        "trader_id": fix_order.get("trader_id"),
        "beneficial_owner_id": fix_order.get("beneficial_owner_id"),
        "desk_id": fix_order.get("desk_id"),
        "algo_id": fix_order.get("algo_id") or fix_order.get("strategy_id"),
        "participant_role": str(fix_order.get("participant_role", "AGENCY")).upper(),
        "source_system": "PROJECT_25_FIX_GATEWAY",
    }


def normalize_fca_control_order(
    control_order: Dict[str, Any],
    venue: str = "XLON-SIM",
    seq: int = 1,
    event_type: Optional[str] = None,
) -> Dict[str, Any]:
    """Optional adapter mapping Project 27 (FCA control engine) order intents to canonical OrderEvent dict."""
    intent_id = str(control_order.get("intent_id") or f"INT-{seq}")
    ts = str(control_order.get("timestamp_utc") or "2026-03-10T09:30:00.000000Z")
    resolved_type = (event_type or str(control_order.get("event_type") or "NEW_ORDER")).upper()
    return {
        "event_id": str(control_order.get("event_id") or f"FCA-{intent_id}-{seq}"),
        "correlation_id": str(control_order.get("correlation_id") or f"CORR-{intent_id}"),
        "event_ts_utc": ts,
        "ingest_ts_utc": ts,
        "venue": venue.upper(),
        "venue_seq": int(control_order.get("venue_seq", seq)),
        "instrument": str(control_order.get("instrument", "")).upper(),
        "order_id": intent_id,
        "event_type": resolved_type,
        "side": str(control_order.get("side", "BUY")).upper(),
        "quantity": str(control_order.get("quantity", "0")),
        "price": str(control_order.get("limit_price") or control_order.get("price", "0")),
        "currency": str(control_order.get("currency", "GBP")).upper(),
        "account_id": control_order.get("account_id") or control_order.get("strategy_id"),
        "trader_id": control_order.get("trader_id"),
        "beneficial_owner_id": control_order.get("beneficial_owner_id"),
        "desk_id": control_order.get("desk_id"),
        "algo_id": control_order.get("strategy_id"),
        "participant_role": str(control_order.get("participant_role", "AGENCY")).upper(),
        "cancel_reason": control_order.get("cancel_reason"),
        "scenario_id": control_order.get("scenario"),
        "source_system": "PROJECT_27_FCA_CONTROL_ENGINE",
    }
