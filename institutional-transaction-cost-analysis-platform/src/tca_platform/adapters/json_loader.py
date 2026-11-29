"""Fixture and dataset loaders for JSON bundles and optional Project 25 FIX ExecutionReport JSONL feeds."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Tuple

from ..domain.config import TCAConfig
from ..domain.models import ChildFill, FxRate, MarketQuote, MarketTrade, ParentOrder
from ..domain.normalizer import (
    normalize_child_fill,
    normalize_fix_execution_report,
    normalize_fx_rate,
    normalize_market_quote,
    normalize_market_trade,
    normalize_parent_order,
)


def compute_input_fingerprint(payload: Mapping[str, Any]) -> str:
    """Compute a deterministic SHA-256 prefix over canonical JSON input for audit reproducibility."""
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def load_json_dataset(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def parse_normalized_dataset(
    payload: Mapping[str, Any],
    config: TCAConfig,
) -> Tuple[
    Tuple[ParentOrder, ...],
    Tuple[ChildFill, ...],
    Tuple[MarketQuote, ...],
    Tuple[MarketTrade, ...],
    Tuple[FxRate, ...],
]:
    """Normalize raw JSON dataset dictionaries into canonical immutable domain objects."""
    parents = tuple(normalize_parent_order(item, config) for item in payload.get("parent_orders", []))
    fills = tuple(normalize_child_fill(item, config) for item in payload.get("child_fills", []))
    quotes = tuple(normalize_market_quote(item, config) for item in payload.get("market_quotes", []))
    trades = tuple(normalize_market_trade(item, config) for item in payload.get("market_trades", []))
    fx_rates = tuple(normalize_fx_rate(item, config) for item in payload.get("fx_rates", []))
    return parents, fills, quotes, trades, fx_rates


def load_fix_execution_reports_jsonl(path: Path, config: TCAConfig) -> Tuple[ChildFill, ...]:
    """Load optional Project 25 FIX 4.4 ExecutionReport JSONL lines into canonical ChildFill records."""
    fills: List[ChildFill] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text:
            continue
        raw = json.loads(text)
        fill = normalize_fix_execution_report(raw, config)
        if fill is not None:
            fills.append(fill)
    return tuple(fills)
