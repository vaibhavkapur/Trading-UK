"""Strict normalization of sides, instruments, currencies (incl. GBX->GBP), quantities, timestamps, and FIX events."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Mapping, Optional, Tuple

from .config import TCAConfig
from .models import (
    ChildFill,
    FeeBreakdown,
    FxRate,
    LiquidityFlag,
    MarketQuote,
    MarketTrade,
    ParentOrder,
    Side,
)

_SIDE_ALIASES: Mapping[str, Side] = {
    "BUY": Side.BUY,
    "B": Side.BUY,
    "1": Side.BUY,
    "BOT": Side.BUY,
    "LONG": Side.BUY,
    "SELL": Side.SELL,
    "S": Side.SELL,
    "2": Side.SELL,
    "SLD": Side.SELL,
    "SHORT": Side.SELL,
    "5": Side.SELL,  # FIX Side=5 (Sell short)
}

_LIQUIDITY_ALIASES: Mapping[str, LiquidityFlag] = {
    "PASSIVE": LiquidityFlag.PASSIVE,
    "ADD": LiquidityFlag.PASSIVE,
    "MAKER": LiquidityFlag.PASSIVE,
    "1": LiquidityFlag.PASSIVE,  # FIX LastLiquidityInd=1 (Added Liquidity)
    "AGGRESSIVE": LiquidityFlag.AGGRESSIVE,
    "REMOVE": LiquidityFlag.AGGRESSIVE,
    "TAKER": LiquidityFlag.AGGRESSIVE,
    "2": LiquidityFlag.AGGRESSIVE,  # FIX LastLiquidityInd=2 (Removed Liquidity)
    "AUCTION": LiquidityFlag.AUCTION,
    "4": LiquidityFlag.AUCTION,
    "MIDPOINT_DARK": LiquidityFlag.MIDPOINT_DARK,
    "DARK": LiquidityFlag.MIDPOINT_DARK,
    "UNKNOWN": LiquidityFlag.UNKNOWN,
}


class NormalizationError(ValueError):
    """Raised when an input record violates canonical schema or safety invariants."""


def normalize_side(raw: Any) -> Side:
    if isinstance(raw, Side):
        return raw
    if raw is None:
        raise NormalizationError("Side cannot be None")
    key = str(raw).strip().upper()
    if key not in _SIDE_ALIASES:
        raise NormalizationError(f"Unrecognized order side: {raw!r}")
    return _SIDE_ALIASES[key]


def normalize_liquidity_flag(raw: Any) -> LiquidityFlag:
    if isinstance(raw, LiquidityFlag):
        return raw
    if raw is None or str(raw).strip() == "":
        return LiquidityFlag.UNKNOWN
    key = str(raw).strip().upper()
    return _LIQUIDITY_ALIASES.get(key, LiquidityFlag.UNKNOWN)


def normalize_instrument(raw: Any) -> str:
    if raw is None or not str(raw).strip():
        raise NormalizationError("Instrument symbol must be non-empty")
    return str(raw).strip().upper()


def normalize_venue(raw: Any, default: str = "UNKNOWN") -> str:
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().upper()


def normalize_decimal(raw: Any, field_name: str, *, allow_zero: bool = True, allow_negative: bool = False) -> Decimal:
    if raw is None or raw == "":
        raise NormalizationError(f"{field_name} cannot be empty")
    try:
        value = raw if isinstance(raw, Decimal) else Decimal(str(raw).strip())
    except (InvalidOperation, ValueError) as exc:
        raise NormalizationError(f"Invalid decimal for {field_name}: {raw!r}") from exc
    if not value.is_finite():
        raise NormalizationError(f"Non-finite decimal for {field_name}: {raw!r}")
    if not allow_negative and value < Decimal("0"):
        raise NormalizationError(f"{field_name} cannot be negative: {value}")
    if not allow_zero and value == Decimal("0"):
        raise NormalizationError(f"{field_name} must be strictly positive: {value}")
    return value


def normalize_timestamp_utc(raw: Any, field_name: str) -> datetime:
    """Parse ISO-8601 or FIX UTC timestamp and strictly require timezone awareness."""
    if isinstance(raw, datetime):
        if raw.tzinfo is None:
            raise NormalizationError(f"Timestamp {field_name} must be timezone-aware (naive datetime rejected)")
        return raw.astimezone(timezone.utc)
    if not isinstance(raw, str) or not raw.strip():
        raise NormalizationError(f"Timestamp {field_name} must be a non-empty ISO-8601 or FIX UTC string")
    text = raw.strip()
    # Support FIX TransactTime format: YYYYMMDD-HH:MM:SS(.sss) assumed UTC per FIX 4.4 spec
    if len(text) >= 17 and text[8] == "-" and ":" in text:
        fmt = "%Y%m%d-%H:%M:%S.%f" if "." in text else "%Y%m%d-%H:%M:%S"
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
        except ValueError as exc:
            raise NormalizationError(f"Invalid FIX UTC timestamp for {field_name}: {raw!r}") from exc

    if text.endswith("Z") or text.endswith("z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise NormalizationError(f"Invalid ISO-8601 timestamp for {field_name}: {raw!r}") from exc
    if parsed.tzinfo is None:
        raise NormalizationError(
            f"Timestamp {field_name} ({raw!r}) lacks timezone offset; UTC or explicit offset is required"
        )
    return parsed.astimezone(timezone.utc)


def normalize_currency_and_scale(
    raw_currency: Any,
    config: TCAConfig,
) -> Tuple[str, Decimal, str]:
    """Return (major_currency, price_divisor, original_currency).

    Handles UK equity minor currency quoting such as GBX / GBp -> GBP with divisor 100.
    """
    if raw_currency is None or not str(raw_currency).strip():
        raise NormalizationError("Currency must be non-empty")
    orig = str(raw_currency).strip()
    if orig in config.minor_currency_scales:
        rule = config.minor_currency_scales[orig]
        return rule.major_currency.upper(), rule.divisor, orig
    upper = orig.upper()
    if upper in config.minor_currency_scales:
        rule = config.minor_currency_scales[upper]
        return rule.major_currency.upper(), rule.divisor, orig
    if len(upper) != 3 or not upper.isalpha():
        raise NormalizationError(f"Invalid ISO-4217 currency code: {raw_currency!r}")
    return upper, Decimal("1"), upper


def normalize_fees(raw: Optional[Mapping[str, Any]], divisor: Decimal = Decimal("1")) -> FeeBreakdown:
    """Normalize explicit fee dictionary into major currency units (non-negative)."""
    if not raw:
        return FeeBreakdown()
    return FeeBreakdown(
        commission=normalize_decimal(raw.get("commission", "0"), "fees.commission") / divisor,
        venue_fee=normalize_decimal(raw.get("venue_fee", "0"), "fees.venue_fee") / divisor,
        stamp_duty=normalize_decimal(raw.get("stamp_duty", "0"), "fees.stamp_duty") / divisor,
        clearing_fee=normalize_decimal(raw.get("clearing_fee", "0"), "fees.clearing_fee") / divisor,
        other_fee=normalize_decimal(raw.get("other_fee", "0"), "fees.other_fee") / divisor,
    )


def normalize_parent_order(raw: Mapping[str, Any], config: TCAConfig) -> ParentOrder:
    """Validate and canonicalize a raw parent order dictionary."""
    parent_id = str(raw.get("parent_order_id", "")).strip()
    if not parent_id:
        raise NormalizationError("parent_order_id is required")

    major_ccy, divisor, orig_ccy = normalize_currency_and_scale(raw.get("currency"), config)
    decision_ts = normalize_timestamp_utc(raw.get("decision_ts", raw.get("arrival_ts")), "decision_ts")
    arrival_ts = normalize_timestamp_utc(raw.get("arrival_ts"), "arrival_ts")
    completion_ts = normalize_timestamp_utc(raw.get("completion_ts"), "completion_ts")

    if arrival_ts < decision_ts:
        raise NormalizationError(
            f"Parent order {parent_id}: arrival_ts ({arrival_ts.isoformat()}) precedes decision_ts ({decision_ts.isoformat()})"
        )
    if completion_ts < arrival_ts:
        raise NormalizationError(
            f"Parent order {parent_id}: completion_ts ({completion_ts.isoformat()}) precedes arrival_ts ({arrival_ts.isoformat()})"
        )

    limit_price_raw = raw.get("limit_price")
    limit_price = (
        normalize_decimal(limit_price_raw, "limit_price", allow_zero=False) / divisor
        if limit_price_raw is not None and limit_price_raw != ""
        else None
    )
    adv_raw = raw.get("adv_shares")
    adv_shares = (
        normalize_decimal(adv_raw, "adv_shares", allow_zero=False)
        if adv_raw is not None and adv_raw != ""
        else None
    )

    # Fees specified in major currency unless fee_currency explicitly indicates minor currency
    fee_divisor = Decimal("1")
    if raw.get("fee_currency"):
        _, fee_divisor, _ = normalize_currency_and_scale(raw.get("fee_currency"), config)

    return ParentOrder(
        parent_order_id=parent_id,
        instrument=normalize_instrument(raw.get("instrument")),
        side=normalize_side(raw.get("side")),
        target_qty=normalize_decimal(raw.get("target_qty"), "target_qty", allow_zero=False),
        currency=major_ccy,
        decision_ts=decision_ts,
        arrival_ts=arrival_ts,
        completion_ts=completion_ts,
        strategy=str(raw.get("strategy", "UNSPECIFIED")).strip().upper(),
        schedule_id=str(raw.get("schedule_id", "DEFAULT")).strip(),
        broker=str(raw.get("broker", "UNKNOWN")).strip().upper(),
        portfolio_id=str(raw.get("portfolio_id", "DEFAULT")).strip(),
        adv_shares=adv_shares,
        limit_price=limit_price,
        parent_level_fees=normalize_fees(raw.get("parent_level_fees"), divisor=fee_divisor),
        parent_fees_include_child_fees=bool(raw.get("parent_fees_include_child_fees", False)),
        original_currency=orig_ccy,
        metadata=dict(raw.get("metadata", {})),
    )


def normalize_child_fill(raw: Mapping[str, Any], config: TCAConfig) -> ChildFill:
    """Validate and canonicalize a raw child execution fill dictionary."""
    fill_id = str(raw.get("fill_id", "")).strip()
    parent_id = str(raw.get("parent_order_id", "")).strip()
    if not fill_id or not parent_id:
        raise NormalizationError("fill_id and parent_order_id are required")

    major_ccy, divisor, orig_ccy = normalize_currency_and_scale(raw.get("currency"), config)
    fee_divisor = Decimal("1")
    if raw.get("fee_currency"):
        _, fee_divisor, _ = normalize_currency_and_scale(raw.get("fee_currency"), config)

    return ChildFill(
        fill_id=fill_id,
        parent_order_id=parent_id,
        instrument=normalize_instrument(raw.get("instrument")),
        side=normalize_side(raw.get("side")),
        fill_qty=normalize_decimal(raw.get("fill_qty"), "fill_qty", allow_zero=False),
        fill_price=normalize_decimal(raw.get("fill_price"), "fill_price", allow_zero=False) / divisor,
        currency=major_ccy,
        exec_ts=normalize_timestamp_utc(raw.get("exec_ts"), "exec_ts"),
        venue=normalize_venue(raw.get("venue")),
        broker=str(raw.get("broker", "UNKNOWN")).strip().upper(),
        liquidity_flag=normalize_liquidity_flag(raw.get("liquidity_flag")),
        fees=normalize_fees(raw.get("fees"), divisor=fee_divisor),
        child_order_id=str(raw["child_order_id"]).strip() if raw.get("child_order_id") else None,
        original_currency=orig_ccy,
        metadata=dict(raw.get("metadata", {})),
    )


def normalize_market_quote(raw: Mapping[str, Any], config: TCAConfig) -> MarketQuote:
    major_ccy, divisor, _ = normalize_currency_and_scale(raw.get("currency"), config)
    bid = normalize_decimal(raw.get("bid"), "bid", allow_zero=False) / divisor
    ask = normalize_decimal(raw.get("ask"), "ask", allow_zero=False) / divisor
    if ask < bid:
        raise NormalizationError(
            f"Crossed quote rejected for {raw.get('instrument')}: bid={bid} > ask={ask}"
        )
    return MarketQuote(
        instrument=normalize_instrument(raw.get("instrument")),
        ts=normalize_timestamp_utc(raw.get("ts"), "quote.ts"),
        bid=bid,
        ask=ask,
        bid_size=normalize_decimal(raw.get("bid_size", "0"), "bid_size"),
        ask_size=normalize_decimal(raw.get("ask_size", "0"), "ask_size"),
        currency=major_ccy,
        venue=normalize_venue(raw.get("venue"), default="CONSOLIDATED"),
    )


def normalize_market_trade(raw: Mapping[str, Any], config: TCAConfig) -> MarketTrade:
    major_ccy, divisor, _ = normalize_currency_and_scale(raw.get("currency"), config)
    return MarketTrade(
        instrument=normalize_instrument(raw.get("instrument")),
        ts=normalize_timestamp_utc(raw.get("ts"), "trade.ts"),
        price=normalize_decimal(raw.get("price"), "trade.price", allow_zero=False) / divisor,
        size=normalize_decimal(raw.get("size"), "trade.size", allow_zero=False),
        currency=major_ccy,
        venue=normalize_venue(raw.get("venue"), default="XLON"),
        is_close_auction=bool(raw.get("is_close_auction", False)),
    )


def normalize_fx_rate(raw: Mapping[str, Any], config: TCAConfig) -> FxRate:
    base_ccy, _, _ = normalize_currency_and_scale(raw.get("base_currency"), config)
    quote_ccy, _, _ = normalize_currency_and_scale(raw.get("quote_currency"), config)
    return FxRate(
        base_currency=base_ccy,
        quote_currency=quote_ccy,
        ts=normalize_timestamp_utc(raw.get("ts"), "fx.ts"),
        rate=normalize_decimal(raw.get("rate"), "fx.rate", allow_zero=False),
        source=str(raw.get("source", "SYNTHETIC_FIXING")).strip(),
    )


def normalize_fix_execution_report(
    fix_tags: Mapping[str, Any],
    config: TCAConfig,
    *,
    parent_order_id_tag: str = "11",
    default_broker: str = "FIX_GW",
) -> Optional[ChildFill]:
    """Convert an optional Project 25 FIX 4.4 ExecutionReport (35=8, ExecType=F/1/2) into a canonical ChildFill.

    Returns None for non-fill ExecutionReports (e.g. New ack, Cancel ack) where LastQty (32) == 0.
    """
    msg_type = str(fix_tags.get("35", "8"))
    if msg_type != "8":
        return None
    exec_type = str(fix_tags.get("150", ""))
    last_qty_raw = fix_tags.get("32", "0")
    if exec_type not in {"1", "2", "F", ""} or Decimal(str(last_qty_raw)) <= Decimal("0"):
        return None

    parent_id = str(fix_tags.get("parent_order_id") or fix_tags.get(parent_order_id_tag) or "").strip()
    fill_id = str(fix_tags.get("17") or "").strip()
    commission = fix_tags.get("12", "0")
    payload: Dict[str, Any] = {
        "fill_id": fill_id,
        "parent_order_id": parent_id,
        "child_order_id": str(fix_tags.get("37", "")) or None,
        "instrument": fix_tags.get("55"),
        "side": fix_tags.get("54"),
        "fill_qty": last_qty_raw,
        "fill_price": fix_tags.get("31"),
        "currency": fix_tags.get("15", config.reporting_currency),
        "exec_ts": fix_tags.get("60"),
        "venue": fix_tags.get("30", "XLON"),
        "broker": str(fix_tags.get("49", default_broker)),
        "liquidity_flag": fix_tags.get("851", "UNKNOWN"),
        "fees": {"commission": commission},
        "metadata": {"source": "FIX_4_4", "fix_exec_type": exec_type},
    }
    return normalize_child_fill(payload, config)
