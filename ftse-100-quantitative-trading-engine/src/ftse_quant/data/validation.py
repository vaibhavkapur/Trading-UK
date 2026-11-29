"""Data integrity, provenance, and stale-data validation checks."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Dict, List, Sequence, Tuple

from ftse_quant.data.store import PointInTimeStore
from ftse_quant.data.synthetic import SyntheticDataset
from ftse_quant.models import CorporateActionType


@dataclass(frozen=True)
class DataValidationReport:
    """Result of structural, corporate-action, and provenance validation."""

    passed: bool
    errors: Tuple[str, ...]
    warnings: Tuple[str, ...]
    stats: Dict[str, int]


def validate_dataset(dataset: SyntheticDataset) -> DataValidationReport:
    """Validate provenance, OHLC invariants, memberships, and corporate actions."""
    errors: List[str] = []
    warnings: List[str] = []

    prov = dataset.provenance
    if not prov.source or not prov.revision or not prov.licence:
        errors.append("DataProvenance must define non-empty source, revision, and licence.")

    known_tickers = {s.ticker for s in dataset.securities}
    if len(known_tickers) != len(dataset.securities):
        errors.append("Duplicate security tickers detected.")

    for mem in dataset.memberships:
        if mem.ticker not in known_tickers:
            errors.append(f"Membership references unknown ticker {mem.ticker}.")
        if mem.effective_to is not None and mem.effective_to <= mem.effective_from:
            errors.append(
                f"Membership for {mem.ticker} has effective_to ({mem.effective_to}) <= effective_from ({mem.effective_from})."
            )

    for ca in dataset.corporate_actions:
        if ca.ticker not in known_tickers:
            errors.append(f"Corporate action references unknown ticker {ca.ticker}.")
        if ca.action_type == CorporateActionType.SPLIT and ca.ratio <= Decimal("0"):
            errors.append(f"Invalid non-positive split ratio {ca.ratio} for {ca.ticker} on {ca.ex_date}.")
        if ca.action_type == CorporateActionType.DIVIDEND and ca.cash_amount_gbp < Decimal("0"):
            errors.append(f"Negative dividend {ca.cash_amount_gbp} for {ca.ticker} on {ca.ex_date}.")

    seen_bars = set()
    for bar in dataset.price_bars:
        if bar.ticker not in known_tickers:
            errors.append(f"PriceBar references unknown ticker {bar.ticker}.")
        key = (bar.ticker, bar.trading_date)
        if key in seen_bars:
            errors.append(f"Duplicate price bar for {bar.ticker} on {bar.trading_date}.")
        seen_bars.add(key)

        if bar.open <= 0 or bar.high <= 0 or bar.low <= 0 or bar.close <= 0:
            errors.append(f"Non-positive OHLC price for {bar.ticker} on {bar.trading_date}.")
        if bar.high < max(bar.open, bar.close):
            errors.append(f"High < max(open, close) for {bar.ticker} on {bar.trading_date}.")
        if bar.low > min(bar.open, bar.close):
            errors.append(f"Low > min(open, close) for {bar.ticker} on {bar.trading_date}.")
        if bar.volume < 0:
            errors.append(f"Negative volume for {bar.ticker} on {bar.trading_date}.")

    if not prov.is_synthetic:
        warnings.append("Dataset is marked non-synthetic; verify redistribution licence.")

    return DataValidationReport(
        passed=len(errors) == 0,
        errors=tuple(errors),
        warnings=tuple(warnings),
        stats={
            "securities": len(dataset.securities),
            "memberships": len(dataset.memberships),
            "corporate_actions": len(dataset.corporate_actions),
            "price_bars": len(dataset.price_bars),
        },
    )


def check_data_freshness(
    store: PointInTimeStore,
    tickers: Sequence[str],
    evaluation_date: date,
    max_stale_calendar_days: int,
) -> Dict[str, int]:
    """Return mapping of stale tickers -> calendar age in days (> max_stale_calendar_days).

    Tickers with no bar on or before ``evaluation_date`` are reported with age ``9999``.
    """
    stale: Dict[str, int] = {}
    for ticker in tickers:
        bar = store.get_latest_bar_on_or_before(ticker, evaluation_date)
        if bar is None:
            stale[ticker] = 9999
        else:
            age_days = (evaluation_date - bar.trading_date).days
            if age_days > max_stale_calendar_days:
                stale[ticker] = age_days
    return stale
