"""CSV export with embedded reproducibility, timestamp, source, and licence metadata."""

from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import List

from uk_equity_scanner.domain.models import ScreeningResult, format_utc_timestamp

CSV_COLUMNS: List[str] = [
    "snapshot_id",
    "correlation_id",
    "config_version",
    "as_of",
    "data_licence",
    "isin",
    "mic",
    "ticker",
    "name",
    "sector",
    "segment",
    "exchange_currency",
    "price_native",
    "price_gbp",
    "spread_bps",
    "market_cap_gbp",
    "latest_volume",
    "adv_20d",
    "adv_value_gbp_20d",
    "rel_volume",
    "volatility_20d",
    "momentum_5d",
    "momentum_20d",
    "momentum_60d",
    "pe_ratio",
    "pb_ratio",
    "ev_ebitda",
    "dividend_yield_pct",
    "debt_to_equity",
    "roe_pct",
    "quote_timestamp",
    "quote_age_seconds",
    "is_quote_fresh",
    "price_source",
    "price_revision",
    "price_licence",
    "fundamental_filing_id",
    "fundamental_period_end",
    "fundamental_published_at",
    "fundamental_revision",
    "fundamental_source",
    "fundamental_status",
    "excluded_future_filings_count",
]


def render_screening_csv(result: ScreeningResult, *, include_metadata_header: bool = True) -> str:
    """Render a ScreeningResult to CSV with provenance, timestamp, and licence metadata."""
    buf = io.StringIO()
    if include_metadata_header:
        buf.write(f"# uk-equity-market-scanner export\n")
        buf.write(f"# snapshot_id: {result.snapshot_id}\n")
        buf.write(f"# correlation_id: {result.correlation_id}\n")
        buf.write(f"# config_version: {result.config_version}\n")
        buf.write(f"# as_of: {format_utc_timestamp(result.as_of)}\n")
        buf.write(f"# dsl: {result.dsl}\n")
        buf.write(f"# sort_by: {result.sort_by} ({result.sort_dir})\n")
        buf.write(f"# data_licence: {result.data_licence}\n")
        buf.write(f"# result_digest: {result.result_digest}\n")

    writer = csv.DictWriter(buf, fieldnames=CSV_COLUMNS)
    writer.writeheader()
    as_of_str = format_utc_timestamp(result.as_of)

    for item in result.results:
        i = item.instrument
        m = item.metrics
        l = item.lineage
        writer.writerow(
            {
                "snapshot_id": result.snapshot_id,
                "correlation_id": result.correlation_id,
                "config_version": result.config_version,
                "as_of": as_of_str,
                "data_licence": result.data_licence,
                "isin": i.isin,
                "mic": i.mic,
                "ticker": i.ticker,
                "name": i.name,
                "sector": i.sector,
                "segment": i.segment,
                "exchange_currency": i.exchange_currency,
                "price_native": str(m.price_native) if m.price_native is not None else "",
                "price_gbp": str(m.price_gbp) if m.price_gbp is not None else "",
                "spread_bps": m.spread_bps if m.spread_bps is not None else "",
                "market_cap_gbp": str(m.market_cap_gbp) if m.market_cap_gbp is not None else "",
                "latest_volume": m.latest_volume if m.latest_volume is not None else "",
                "adv_20d": m.adv_20d if m.adv_20d is not None else "",
                "adv_value_gbp_20d": str(m.adv_value_gbp_20d)
                if m.adv_value_gbp_20d is not None
                else "",
                "rel_volume": m.rel_volume if m.rel_volume is not None else "",
                "volatility_20d": m.volatility_20d if m.volatility_20d is not None else "",
                "momentum_5d": m.momentum_5d if m.momentum_5d is not None else "",
                "momentum_20d": m.momentum_20d if m.momentum_20d is not None else "",
                "momentum_60d": m.momentum_60d if m.momentum_60d is not None else "",
                "pe_ratio": m.pe_ratio if m.pe_ratio is not None else "",
                "pb_ratio": m.pb_ratio if m.pb_ratio is not None else "",
                "ev_ebitda": m.ev_ebitda if m.ev_ebitda is not None else "",
                "dividend_yield_pct": m.dividend_yield_pct
                if m.dividend_yield_pct is not None
                else "",
                "debt_to_equity": m.debt_to_equity if m.debt_to_equity is not None else "",
                "roe_pct": m.roe_pct if m.roe_pct is not None else "",
                "quote_timestamp": format_utc_timestamp(l.quote_timestamp)
                if l.quote_timestamp
                else "",
                "quote_age_seconds": l.quote_age_seconds if l.quote_age_seconds is not None else "",
                "is_quote_fresh": l.is_quote_fresh,
                "price_source": l.price_source or "",
                "price_revision": l.price_revision or "",
                "price_licence": l.price_licence or "",
                "fundamental_filing_id": l.fundamental_filing_id or "",
                "fundamental_period_end": l.fundamental_period_end.isoformat()
                if l.fundamental_period_end
                else "",
                "fundamental_published_at": format_utc_timestamp(l.fundamental_published_at)
                if l.fundamental_published_at
                else "",
                "fundamental_revision": l.fundamental_revision
                if l.fundamental_revision is not None
                else "",
                "fundamental_source": l.fundamental_source or "",
                "fundamental_status": l.fundamental_status,
                "excluded_future_filings_count": l.excluded_future_filings_count,
            }
        )
    return buf.getvalue()


def export_screening_csv(
    result: ScreeningResult,
    output_path: Path,
    *,
    include_metadata_header: bool = True,
) -> Path:
    """Write ScreeningResult CSV to `output_path` and return the written path."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    content = render_screening_csv(result, include_metadata_header=include_metadata_header)
    output_path.write_text(content, encoding="utf-8")
    return output_path
