"""Local fixture repository for synthetic LSE instruments, OHLCV, quotes, and fundamentals."""

from __future__ import annotations

import csv
import json
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional

from uk_equity_scanner.domain.models import (
    AlertRule,
    FinancialStatement,
    Instrument,
    OHLCVBar,
    Quote,
    ScannerConfig,
    parse_decimal,
    parse_iso_date,
    parse_utc_timestamp,
)


def load_config(config_path: Path) -> ScannerConfig:
    """Load versioned scanner configuration from JSON."""
    with config_path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    return ScannerConfig.from_dict(data)


def load_alert_rules(rules_path: Path) -> List[AlertRule]:
    """Load alert rule definitions from JSON."""
    with rules_path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    return [AlertRule.from_dict(item) for item in data.get("rules", [])]


def _optional_decimal(value: Any, field_name: str) -> Optional[Decimal]:
    if value is None or value == "":
        return None
    return parse_decimal(value, field_name)


def _optional_int(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    return int(value)


class LocalFixtureRepository:
    """Read-only MarketDataRepository backed by synthetic local fixture files."""

    def __init__(
        self,
        fixtures_dir: Path,
        *,
        quotes_filename: str = "quotes.json",
        instruments_filename: str = "instruments.json",
        ohlcv_filename: str = "ohlcv_daily.csv",
        fundamentals_filename: str = "fundamentals.jsonl",
    ) -> None:
        self.fixtures_dir = Path(fixtures_dir)
        self.instruments_path = self.fixtures_dir / instruments_filename
        self.quotes_path = self.fixtures_dir / quotes_filename
        self.ohlcv_path = self.fixtures_dir / ohlcv_filename
        self.fundamentals_path = self.fixtures_dir / fundamentals_filename

    def load_instruments(self) -> List[Instrument]:
        with self.instruments_path.open("r", encoding="utf-8") as fh:
            payload = json.load(fh)
        records = payload.get("instruments", payload) if isinstance(payload, dict) else payload
        result: List[Instrument] = []
        for row in records:
            effective_to = row.get("effective_to")
            result.append(
                Instrument(
                    isin=str(row["isin"]).strip().upper(),
                    mic=str(row["mic"]).strip().upper(),
                    ticker=str(row["ticker"]).strip().upper(),
                    name=str(row["name"]).strip(),
                    exchange_currency=str(row["exchange_currency"]).strip().upper(),
                    sector=str(row["sector"]).strip(),
                    segment=str(row["segment"]).strip(),
                    effective_from=parse_iso_date(row["effective_from"]),
                    effective_to=parse_iso_date(effective_to) if effective_to else None,
                    shares_outstanding=int(row["shares_outstanding"]),
                    source=str(row["source"]),
                    revision=str(row["revision"]),
                    licence=str(row["licence"]),
                )
            )
        return result

    def load_quotes(self) -> List[Quote]:
        with self.quotes_path.open("r", encoding="utf-8") as fh:
            payload = json.load(fh)
        records = payload.get("quotes", payload) if isinstance(payload, dict) else payload
        result: List[Quote] = []
        for row in records:
            result.append(
                Quote(
                    isin=str(row["isin"]).strip().upper(),
                    ticker=str(row["ticker"]).strip().upper(),
                    quote_timestamp=parse_utc_timestamp(row["quote_timestamp"]),
                    currency=str(row["currency"]).strip().upper(),
                    price_native=parse_decimal(row["price_native"], "price_native"),
                    bid_native=parse_decimal(row["bid_native"], "bid_native"),
                    ask_native=parse_decimal(row["ask_native"], "ask_native"),
                    volume=int(row["volume"]),
                    source=str(row["source"]),
                    revision=str(row["revision"]),
                    licence=str(row["licence"]),
                )
            )
        return result

    def load_ohlcv_bars(self) -> List[OHLCVBar]:
        result: List[OHLCVBar] = []
        with self.ohlcv_path.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                result.append(
                    OHLCVBar(
                        isin=str(row["isin"]).strip().upper(),
                        ticker=str(row["ticker"]).strip().upper(),
                        trade_date=parse_iso_date(row["trade_date"]),
                        bar_timestamp=parse_utc_timestamp(row["bar_timestamp"]),
                        currency=str(row["currency"]).strip().upper(),
                        open_native=parse_decimal(row["open_native"], "open_native"),
                        high_native=parse_decimal(row["high_native"], "high_native"),
                        low_native=parse_decimal(row["low_native"], "low_native"),
                        close_native=parse_decimal(row["close_native"], "close_native"),
                        volume=int(row["volume"]),
                        adjustment_factor=parse_decimal(
                            row.get("adjustment_factor", "1.0"), "adjustment_factor"
                        ),
                        source=str(row["source"]),
                        revision=str(row["revision"]),
                        licence=str(row["licence"]),
                    )
                )
        return result

    def load_financial_statements(self) -> List[FinancialStatement]:
        result: List[FinancialStatement] = []
        with self.fundamentals_path.open("r", encoding="utf-8") as fh:
            for line_no, raw in enumerate(fh, start=1):
                line = raw.strip()
                if not line:
                    continue
                row: Dict[str, Any] = json.loads(line)
                result.append(
                    FinancialStatement(
                        isin=str(row["isin"]).strip().upper(),
                        ticker=str(row["ticker"]).strip().upper(),
                        period_end=parse_iso_date(row["period_end"]),
                        published_at=parse_utc_timestamp(row["published_at"]),
                        revision=int(row["revision"]),
                        currency=str(row.get("currency", "GBP")).strip().upper(),
                        revenue_gbp=_optional_decimal(row.get("revenue_gbp"), "revenue_gbp"),
                        net_income_gbp=_optional_decimal(row.get("net_income_gbp"), "net_income_gbp"),
                        ebitda_gbp=_optional_decimal(row.get("ebitda_gbp"), "ebitda_gbp"),
                        total_equity_gbp=_optional_decimal(row.get("total_equity_gbp"), "total_equity_gbp"),
                        total_debt_gbp=_optional_decimal(row.get("total_debt_gbp"), "total_debt_gbp"),
                        cash_and_equivalents_gbp=_optional_decimal(
                            row.get("cash_and_equivalents_gbp"), "cash_and_equivalents_gbp"
                        ),
                        shares_outstanding=_optional_int(row.get("shares_outstanding")),
                        dividends_per_share_gbp=_optional_decimal(
                            row.get("dividends_per_share_gbp"), "dividends_per_share_gbp"
                        ),
                        source=str(row["source"]),
                        licence=str(row["licence"]),
                        filing_id=str(row.get("filing_id", f"FIL-{line_no:04d}")),
                    )
                )
        return result
