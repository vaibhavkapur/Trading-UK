"""Immutable domain models for UK equity screening, lineage, snapshots, and alerts."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple


def parse_utc_timestamp(value: str) -> datetime:
    """Parse an ISO-8601 timestamp and enforce UTC timezone awareness."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Timestamp must be a non-empty ISO-8601 string, got: {value!r}")
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        raise ValueError(f"Naive timestamp rejected (UTC offset required): {value!r}")
    return dt.astimezone(timezone.utc)


def format_utc_timestamp(dt: datetime) -> str:
    """Format a timezone-aware datetime as canonical UTC ISO-8601 with trailing Z."""
    if dt.tzinfo is None:
        raise ValueError("Cannot format naive datetime as UTC")
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_iso_date(value: str) -> date:
    """Parse YYYY-MM-DD date string."""
    return date.fromisoformat(value.strip())


def parse_decimal(value: Any, field_name: str) -> Decimal:
    """Parse a numeric string/int/Decimal into an exact Decimal (rejecting NaN/Inf)."""
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, bool) or value is None:
        raise ValueError(f"Field {field_name!r} requires a numeric value, got {value!r}")
    elif isinstance(value, (int, str)):
        dec = Decimal(str(value).strip())
    elif isinstance(value, float):
        dec = Decimal(str(value))
    else:
        raise ValueError(f"Unsupported type for Decimal field {field_name!r}: {type(value).__name__}")
    if not dec.is_finite():
        raise ValueError(f"Non-finite Decimal rejected for {field_name!r}: {value!r}")
    return dec


@dataclass(frozen=True)
class ScannerConfig:
    """Versioned scanner configuration."""

    config_version: str = "1.0.0"
    mode: str = "offline_simulation"
    timezone: str = "UTC"
    market_timezone: str = "Europe/London"
    base_currency: str = "GBP"
    supported_exchange_currencies: Tuple[str, ...] = ("GBX", "GBP")
    gbx_per_gbp: Decimal = Decimal("100")
    price_gbp_places: Decimal = Decimal("0.0001")
    money_gbp_places: Decimal = Decimal("0.01")
    ratio_places: Decimal = Decimal("0.0001")
    rounding_mode: str = "ROUND_HALF_UP"
    max_quote_age_seconds: int = 900
    max_ohlcv_age_days: int = 4
    max_fundamental_age_days: int = 540
    require_published_before_as_of: bool = True
    adv_window_days: int = 20
    volatility_window_days: int = 20
    trading_days_per_year: int = 252
    momentum_windows_days: Tuple[int, ...] = (5, 20, 60)
    min_volatility_observations: int = 10
    float_tolerance: float = 1e-9
    default_alert_window_seconds: int = 86400
    max_alerts_per_scan: int = 500
    default_licence: str = "SYNTHETIC-OFFLINE-CC0-DEMO"
    adjustment_convention: str = "split_adjusted_close_no_dividend_reinvestment"
    allow_live_network: bool = False
    fixtures_dir: str = "fixtures"

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ScannerConfig":
        rounding = data.get("rounding", {})
        freshness = data.get("freshness", {})
        metrics = data.get("metrics", {})
        alerts = data.get("alerts", {})
        governance = data.get("data_governance", {})
        return cls(
            config_version=str(data.get("config_version", "1.0.0")),
            mode=str(data.get("mode", "offline_simulation")),
            timezone=str(data.get("timezone", "UTC")),
            market_timezone=str(data.get("market_timezone", "Europe/London")),
            base_currency=str(data.get("base_currency", "GBP")),
            supported_exchange_currencies=tuple(
                data.get("supported_exchange_currencies", ["GBX", "GBP"])
            ),
            gbx_per_gbp=parse_decimal(data.get("gbx_per_gbp", "100"), "gbx_per_gbp"),
            price_gbp_places=parse_decimal(
                rounding.get("price_gbp_places", "0.0001"), "price_gbp_places"
            ),
            money_gbp_places=parse_decimal(
                rounding.get("money_gbp_places", "0.01"), "money_gbp_places"
            ),
            ratio_places=parse_decimal(rounding.get("ratio_places", "0.0001"), "ratio_places"),
            rounding_mode=str(rounding.get("mode", "ROUND_HALF_UP")),
            max_quote_age_seconds=int(freshness.get("max_quote_age_seconds", 900)),
            max_ohlcv_age_days=int(freshness.get("max_ohlcv_age_days", 4)),
            max_fundamental_age_days=int(freshness.get("max_fundamental_age_days", 540)),
            require_published_before_as_of=bool(
                freshness.get("require_published_before_as_of", True)
            ),
            adv_window_days=int(metrics.get("adv_window_days", 20)),
            volatility_window_days=int(metrics.get("volatility_window_days", 20)),
            trading_days_per_year=int(metrics.get("trading_days_per_year", 252)),
            momentum_windows_days=tuple(int(w) for w in metrics.get("momentum_windows_days", [5, 20, 60])),
            min_volatility_observations=int(metrics.get("min_volatility_observations", 10)),
            float_tolerance=float(metrics.get("float_tolerance", 1e-9)),
            default_alert_window_seconds=int(alerts.get("default_window_seconds", 86400)),
            max_alerts_per_scan=int(alerts.get("max_alerts_per_scan", 500)),
            default_licence=str(governance.get("default_licence", "SYNTHETIC-OFFLINE-CC0-DEMO")),
            adjustment_convention=str(
                governance.get(
                    "adjustment_convention",
                    "split_adjusted_close_no_dividend_reinvestment",
                )
            ),
            allow_live_network=bool(governance.get("allow_live_network", False)),
            fixtures_dir=str(data.get("fixtures_dir", "fixtures")),
        )


@dataclass(frozen=True)
class Instrument:
    """LSE-listed equity instrument master record with effective date bounds."""

    isin: str
    mic: str
    ticker: str
    name: str
    exchange_currency: str  # "GBX" or "GBP"
    sector: str
    segment: str  # e.g., "FTSE 100", "FTSE 250", "AIM", "ETF"
    effective_from: date
    effective_to: Optional[date]
    shares_outstanding: int
    source: str
    revision: str
    licence: str


@dataclass(frozen=True)
class OHLCVBar:
    """Daily OHLCV bar in native exchange currency with provenance metadata."""

    isin: str
    ticker: str
    trade_date: date
    bar_timestamp: datetime  # UTC close timestamp
    currency: str  # "GBX" or "GBP"
    open_native: Decimal
    high_native: Decimal
    low_native: Decimal
    close_native: Decimal
    volume: int
    adjustment_factor: Decimal
    source: str
    revision: str
    licence: str


@dataclass(frozen=True)
class Quote:
    """Latest quote snapshot in native exchange currency with freshness metadata."""

    isin: str
    ticker: str
    quote_timestamp: datetime  # UTC
    currency: str  # "GBX" or "GBP"
    price_native: Decimal
    bid_native: Decimal
    ask_native: Decimal
    volume: int
    source: str
    revision: str
    licence: str


@dataclass(frozen=True)
class FinancialStatement:
    """Point-in-time financial statement with explicit RNS publication timestamp."""

    isin: str
    ticker: str
    period_end: date
    published_at: datetime  # UTC — never visible before this timestamp
    revision: int
    currency: str  # "GBP"
    revenue_gbp: Optional[Decimal]
    net_income_gbp: Optional[Decimal]
    ebitda_gbp: Optional[Decimal]
    total_equity_gbp: Optional[Decimal]
    total_debt_gbp: Optional[Decimal]
    cash_and_equivalents_gbp: Optional[Decimal]
    shares_outstanding: Optional[int]
    dividends_per_share_gbp: Optional[Decimal]
    source: str
    licence: str
    filing_id: str = ""


@dataclass(frozen=True)
class DataLineage:
    """Complete source, freshness, revision, and licence lineage for one screened instrument."""

    isin: str
    mic: str
    ticker: str
    exchange_currency: str
    as_of: datetime
    quote_timestamp: Optional[datetime]
    quote_age_seconds: Optional[float]
    is_quote_fresh: bool
    quote_staleness_reason: Optional[str]
    price_source: Optional[str]
    price_revision: Optional[str]
    price_licence: Optional[str]
    ohlcv_last_trade_date: Optional[date]
    ohlcv_bars_used: int
    adjustment_convention: str
    fundamental_filing_id: Optional[str]
    fundamental_period_end: Optional[date]
    fundamental_published_at: Optional[datetime]
    fundamental_revision: Optional[int]
    fundamental_source: Optional[str]
    fundamental_licence: Optional[str]
    fundamental_status: str  # "AVAILABLE_PIT", "NONE_PUBLISHED_AS_OF", "STALE_FUNDAMENTAL"
    excluded_future_filings_count: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "isin": self.isin,
            "mic": self.mic,
            "ticker": self.ticker,
            "exchange_currency": self.exchange_currency,
            "as_of": format_utc_timestamp(self.as_of),
            "quote_timestamp": format_utc_timestamp(self.quote_timestamp)
            if self.quote_timestamp
            else None,
            "quote_age_seconds": self.quote_age_seconds,
            "is_quote_fresh": self.is_quote_fresh,
            "quote_staleness_reason": self.quote_staleness_reason,
            "price_source": self.price_source,
            "price_revision": self.price_revision,
            "price_licence": self.price_licence,
            "ohlcv_last_trade_date": self.ohlcv_last_trade_date.isoformat()
            if self.ohlcv_last_trade_date
            else None,
            "ohlcv_bars_used": self.ohlcv_bars_used,
            "adjustment_convention": self.adjustment_convention,
            "fundamental_filing_id": self.fundamental_filing_id,
            "fundamental_period_end": self.fundamental_period_end.isoformat()
            if self.fundamental_period_end
            else None,
            "fundamental_published_at": format_utc_timestamp(self.fundamental_published_at)
            if self.fundamental_published_at
            else None,
            "fundamental_revision": self.fundamental_revision,
            "fundamental_source": self.fundamental_source,
            "fundamental_licence": self.fundamental_licence,
            "fundamental_status": self.fundamental_status,
            "excluded_future_filings_count": self.excluded_future_filings_count,
        }


@dataclass(frozen=True)
class EquityMetrics:
    """Normalized GBP pricing, liquidity, volatility, momentum, and financial ratios."""

    price_native: Optional[Decimal]
    native_currency: str
    price_gbp: Optional[Decimal]
    bid_gbp: Optional[Decimal]
    ask_gbp: Optional[Decimal]
    spread_bps: Optional[float]
    latest_volume: Optional[int]
    latest_value_traded_gbp: Optional[Decimal]
    adv_20d: Optional[float]
    adv_value_gbp_20d: Optional[Decimal]
    rel_volume: Optional[float]
    volatility_20d: Optional[float]
    momentum_5d: Optional[float]
    momentum_20d: Optional[float]
    momentum_60d: Optional[float]
    sma_20_gbp: Optional[Decimal]
    price_vs_sma20: Optional[float]
    shares_outstanding: int
    market_cap_gbp: Optional[Decimal]
    pe_ratio: Optional[float]
    pb_ratio: Optional[float]
    ev_ebitda: Optional[float]
    dividend_yield_pct: Optional[float]
    debt_to_equity: Optional[float]
    roe_pct: Optional[float]


@dataclass(frozen=True)
class ScreenedInstrument:
    """Combined instrument record, normalized metrics, and complete data lineage."""

    instrument: Instrument
    metrics: EquityMetrics
    lineage: DataLineage

    def field_map(self) -> Dict[str, Any]:
        """Flat dictionary of all filterable, sortable, and exportable fields."""
        m = self.metrics
        i = self.instrument
        l = self.lineage
        return {
            "isin": i.isin,
            "mic": i.mic,
            "ticker": i.ticker,
            "name": i.name,
            "exchange_currency": i.exchange_currency,
            "sector": i.sector,
            "segment": i.segment,
            "price_native": float(m.price_native) if m.price_native is not None else None,
            "price_gbp": float(m.price_gbp) if m.price_gbp is not None else None,
            "bid_gbp": float(m.bid_gbp) if m.bid_gbp is not None else None,
            "ask_gbp": float(m.ask_gbp) if m.ask_gbp is not None else None,
            "spread_bps": m.spread_bps,
            "latest_volume": m.latest_volume,
            "latest_value_traded_gbp": float(m.latest_value_traded_gbp)
            if m.latest_value_traded_gbp is not None
            else None,
            "adv_20d": m.adv_20d,
            "adv_value_gbp_20d": float(m.adv_value_gbp_20d)
            if m.adv_value_gbp_20d is not None
            else None,
            "rel_volume": m.rel_volume,
            "volatility_20d": m.volatility_20d,
            "momentum_5d": m.momentum_5d,
            "momentum_20d": m.momentum_20d,
            "momentum_60d": m.momentum_60d,
            "sma_20_gbp": float(m.sma_20_gbp) if m.sma_20_gbp is not None else None,
            "price_vs_sma20": m.price_vs_sma20,
            "shares_outstanding": m.shares_outstanding,
            "market_cap_gbp": float(m.market_cap_gbp) if m.market_cap_gbp is not None else None,
            "pe_ratio": m.pe_ratio,
            "pb_ratio": m.pb_ratio,
            "ev_ebitda": m.ev_ebitda,
            "dividend_yield_pct": m.dividend_yield_pct,
            "debt_to_equity": m.debt_to_equity,
            "roe_pct": m.roe_pct,
            "is_quote_fresh": l.is_quote_fresh,
            "quote_age_seconds": l.quote_age_seconds,
            "fundamental_status": l.fundamental_status,
            "excluded_future_filings_count": l.excluded_future_filings_count,
        }

    def to_dict(self) -> Dict[str, Any]:
        """JSON-serializable representation preserving exact Decimal strings for money."""
        m = self.metrics
        i = self.instrument
        return {
            "isin": i.isin,
            "mic": i.mic,
            "ticker": i.ticker,
            "name": i.name,
            "exchange_currency": i.exchange_currency,
            "sector": i.sector,
            "segment": i.segment,
            "effective_from": i.effective_from.isoformat(),
            "effective_to": i.effective_to.isoformat() if i.effective_to else None,
            "metrics": {
                "price_native": str(m.price_native) if m.price_native is not None else None,
                "native_currency": m.native_currency,
                "price_gbp": str(m.price_gbp) if m.price_gbp is not None else None,
                "bid_gbp": str(m.bid_gbp) if m.bid_gbp is not None else None,
                "ask_gbp": str(m.ask_gbp) if m.ask_gbp is not None else None,
                "spread_bps": m.spread_bps,
                "latest_volume": m.latest_volume,
                "latest_value_traded_gbp": str(m.latest_value_traded_gbp)
                if m.latest_value_traded_gbp is not None
                else None,
                "adv_20d": m.adv_20d,
                "adv_value_gbp_20d": str(m.adv_value_gbp_20d)
                if m.adv_value_gbp_20d is not None
                else None,
                "rel_volume": m.rel_volume,
                "volatility_20d": m.volatility_20d,
                "momentum_5d": m.momentum_5d,
                "momentum_20d": m.momentum_20d,
                "momentum_60d": m.momentum_60d,
                "sma_20_gbp": str(m.sma_20_gbp) if m.sma_20_gbp is not None else None,
                "price_vs_sma20": m.price_vs_sma20,
                "shares_outstanding": m.shares_outstanding,
                "market_cap_gbp": str(m.market_cap_gbp)
                if m.market_cap_gbp is not None
                else None,
                "pe_ratio": m.pe_ratio,
                "pb_ratio": m.pb_ratio,
                "ev_ebitda": m.ev_ebitda,
                "dividend_yield_pct": m.dividend_yield_pct,
                "debt_to_equity": m.debt_to_equity,
                "roe_pct": m.roe_pct,
            },
            "lineage": self.lineage.to_dict(),
        }


@dataclass(frozen=True)
class ExcludedInstrument:
    """Instrument excluded from a screen due to staleness, delisting, or data errors."""

    isin: str
    ticker: str
    reason: str
    details: str
    quote_timestamp: Optional[datetime] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "isin": self.isin,
            "ticker": self.ticker,
            "reason": self.reason,
            "details": self.details,
            "quote_timestamp": format_utc_timestamp(self.quote_timestamp)
            if self.quote_timestamp
            else None,
        }


@dataclass(frozen=True)
class AlertRule:
    """Declarative alert rule backed by the Screening DSL and dedupe window."""

    rule_id: str
    name: str
    description: str
    dsl: str
    severity: str = "MEDIUM"
    window_seconds: int = 86400
    enabled: bool = True

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "AlertRule":
        return cls(
            rule_id=str(data["rule_id"]),
            name=str(data["name"]),
            description=str(data.get("description", "")),
            dsl=str(data["dsl"]),
            severity=str(data.get("severity", "MEDIUM")),
            window_seconds=int(data.get("window_seconds", 86400)),
            enabled=bool(data.get("enabled", True)),
        )


@dataclass(frozen=True)
class AlertEvent:
    """Deduplicated alert emission with deterministic window key and lineage."""

    alert_id: str
    rule_id: str
    rule_name: str
    severity: str
    isin: str
    ticker: str
    window_bucket: str
    dedupe_key: str
    as_of: datetime
    correlation_id: str
    config_version: str
    price_gbp: Optional[str]
    quote_timestamp: Optional[str]
    price_source: Optional[str]
    metrics_snapshot: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "alert_id": self.alert_id,
            "rule_id": self.rule_id,
            "rule_name": self.rule_name,
            "severity": self.severity,
            "isin": self.isin,
            "ticker": self.ticker,
            "window_bucket": self.window_bucket,
            "dedupe_key": self.dedupe_key,
            "as_of": format_utc_timestamp(self.as_of),
            "correlation_id": self.correlation_id,
            "config_version": self.config_version,
            "price_gbp": self.price_gbp,
            "quote_timestamp": self.quote_timestamp,
            "price_source": self.price_source,
            "metrics_snapshot": self.metrics_snapshot,
        }


@dataclass(frozen=True)
class ScreeningResult:
    """Complete deterministic screening output with lineage, digest, and exclusions."""

    snapshot_id: str
    correlation_id: str
    config_version: str
    as_of: datetime
    dsl: str
    sort_by: str
    sort_dir: str
    data_licence: str
    universe_active_count: int
    fresh_eligible_count: int
    matched_count: int
    returned_count: int
    excluded_stale_count: int
    excluded_inactive_count: int
    excluded_invalid_count: int
    future_filings_blocked_count: int
    result_digest: str
    results: Tuple[ScreenedInstrument, ...]
    excluded: Tuple[ExcludedInstrument, ...]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "snapshot_id": self.snapshot_id,
            "correlation_id": self.correlation_id,
            "config_version": self.config_version,
            "as_of": format_utc_timestamp(self.as_of),
            "dsl": self.dsl,
            "sort_by": self.sort_by,
            "sort_dir": self.sort_dir,
            "data_licence": self.data_licence,
            "counts": {
                "universe_active": self.universe_active_count,
                "fresh_eligible": self.fresh_eligible_count,
                "matched": self.matched_count,
                "returned": self.returned_count,
                "excluded_stale": self.excluded_stale_count,
                "excluded_inactive": self.excluded_inactive_count,
                "excluded_invalid": self.excluded_invalid_count,
                "future_filings_blocked": self.future_filings_blocked_count,
            },
            "result_digest": self.result_digest,
            "results": [r.to_dict() for r in self.results],
            "excluded": [e.to_dict() for e in self.excluded],
        }
