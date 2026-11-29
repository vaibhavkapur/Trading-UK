"""Validation and domain control checks for gilts, market data freshness, and portfolio limits."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
import re
from typing import Iterable, List, Optional, Sequence

from gilt_analytics.config import ControlsConfig
from gilt_analytics.errors import (
    StaleDataError,
    UnsupportedInstrumentError,
    ValidationError,
)
from gilt_analytics.models import (
    GiltSpec,
    GiltType,
    PortfolioPosition,
    ProvenanceMetadata,
)


_ISIN_REGEX = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")


def validate_isin(isin: str) -> None:
    """Validate 12-character ISIN structure (GB prefix check optional for non-UK, required format)."""
    if not isinstance(isin, str) or not _ISIN_REGEX.match(isin):
        raise ValidationError(
            f"Invalid ISIN '{isin}': must match 12-character format CCXXXXXXXXXN (e.g., GB00SYN00104)."
        )


def validate_gilt_spec(
    gilt: GiltSpec,
    controls: Optional[ControlsConfig] = None,
) -> None:
    """Enforce contract integrity and reject unsupported gilt types such as index-linked gilts."""
    validate_isin(gilt.isin)

    allow_linkers = controls.allow_index_linked_gilts if controls is not None else False
    if gilt.gilt_type == GiltType.INDEX_LINKED and not allow_linkers:
        raise UnsupportedInstrumentError(
            f"Gilt {gilt.isin} ({gilt.short_name}) is an INDEX_LINKED gilt. "
            "Conventional gilt pricing cannot value index-linked gilts because they require "
            "UK RPI indexation ratios (3-month lag for post-2005 linkers or 8-month lag for legacy linkers), "
            "real-yield discounting, and breakeven inflation curves. See docs/assumptions.md."
        )
    if gilt.gilt_type != GiltType.CONVENTIONAL:
        raise UnsupportedInstrumentError(
            f"Gilt {gilt.isin} has unsupported gilt_type={gilt.gilt_type.value}; "
            "only CONVENTIONAL fixed-rate UK gilts are supported."
        )

    if gilt.currency != "GBP":
        raise ValidationError(f"Gilt {gilt.isin} currency must be GBP, got '{gilt.currency}'.")
    if gilt.frequency not in (1, 2, 4):
        raise ValidationError(f"Gilt {gilt.isin} frequency must be 1, 2, or 4; got {gilt.frequency}.")
    if gilt.coupon_rate < Decimal("0") or gilt.coupon_rate > Decimal("0.25"):
        raise ValidationError(
            f"Gilt {gilt.isin} coupon_rate {gilt.coupon_rate} outside valid range [0, 0.25]."
        )
    if gilt.redemption_value <= Decimal("0"):
        raise ValidationError(f"Gilt {gilt.isin} redemption_value must be positive.")
    if gilt.maturity_date <= gilt.issue_date:
        raise ValidationError(
            f"Gilt {gilt.isin} maturity_date ({gilt.maturity_date}) must be after issue_date ({gilt.issue_date})."
        )
    if gilt.first_coupon_date is not None:
        if gilt.first_coupon_date <= gilt.issue_date or gilt.first_coupon_date > gilt.maturity_date:
            raise ValidationError(
                f"Gilt {gilt.isin} first_coupon_date ({gilt.first_coupon_date}) must lie in "
                f"(issue_date={gilt.issue_date}, maturity_date={gilt.maturity_date}]."
            )
    if gilt.ex_dividend_days < 0 or gilt.ex_dividend_days > 30:
        raise ValidationError(f"Gilt {gilt.isin} ex_dividend_days must be in [0, 30].")
    if gilt.settlement_lag_days < 0 or gilt.settlement_lag_days > 10:
        raise ValidationError(f"Gilt {gilt.isin} settlement_lag_days must be in [0, 10].")


def validate_settlement_window(gilt: GiltSpec, settlement_date: date) -> None:
    """Ensure settlement falls on/after issue date and strictly before maturity."""
    if settlement_date < gilt.issue_date:
        raise ValidationError(
            f"Settlement date {settlement_date} precedes gilt {gilt.isin} issue date {gilt.issue_date}."
        )
    if settlement_date >= gilt.maturity_date:
        raise ValidationError(
            f"Settlement date {settlement_date} is on or after gilt {gilt.isin} maturity date {gilt.maturity_date}."
        )


def validate_market_data_freshness(
    provenance: ProvenanceMetadata,
    reference_time_utc: datetime,
    max_age_hours: float,
) -> None:
    """Reject stale market or curve snapshots before pricing or scenario execution."""
    if reference_time_utc.tzinfo is None:
        raise ValidationError("reference_time_utc must be timezone-aware (UTC).")
    as_of = provenance.as_of_datetime
    if as_of.tzinfo is None:
        raise ValidationError(f"Dataset '{provenance.dataset_id}' as_of_utc must be timezone-aware.")

    ref_utc = reference_time_utc.astimezone(timezone.utc)
    as_of_utc = as_of.astimezone(timezone.utc)
    age_hours = (ref_utc - as_of_utc).total_seconds() / 3600.0
    if age_hours < -0.25:
        raise ValidationError(
            f"Dataset '{provenance.dataset_id}' timestamp {provenance.as_of_utc} is in the future "
            f"relative to reference time {ref_utc.isoformat()}."
        )
    if age_hours > max_age_hours:
        raise StaleDataError(
            f"Dataset '{provenance.dataset_id}' is stale: age {age_hours:.2f}h exceeds "
            f"limit {max_age_hours:.2f}h (as_of={provenance.as_of_utc}, ref={ref_utc.isoformat()})."
        )


def validate_positions(positions: Sequence[PortfolioPosition]) -> None:
    """Validate portfolio positions before aggregation."""
    if not positions:
        raise ValidationError("Portfolio must contain at least one position.")
    seen_ids = set()
    for pos in positions:
        if pos.position_id in seen_ids:
            raise ValidationError(f"Duplicate position_id '{pos.position_id}'.")
        seen_ids.add(pos.position_id)
        validate_isin(pos.isin)
        if pos.nominal_gbp == Decimal("0"):
            raise ValidationError(f"Position '{pos.position_id}' has zero nominal.")


def evaluate_portfolio_limits(
    total_dv01_gbp: Decimal,
    weights_by_isin: dict,
    stress_25bp_loss_gbp: Optional[Decimal],
    controls: ControlsConfig,
) -> List[str]:
    """Check portfolio risk metrics against configured controls; return human-readable breach list."""
    breaches: List[str] = []
    if abs(total_dv01_gbp) > controls.portfolio_max_dv01_gbp:
        breaches.append(
            f"DV01_LIMIT_BREACH: |DV01| £{abs(total_dv01_gbp):,.2f} exceeds limit £{controls.portfolio_max_dv01_gbp:,.2f}"
        )
    if stress_25bp_loss_gbp is not None and stress_25bp_loss_gbp > controls.portfolio_max_25bp_loss_gbp:
        breaches.append(
            f"STRESS_25BP_LOSS_BREACH: ±25bp worst loss £{stress_25bp_loss_gbp:,.2f} exceeds "
            f"limit £{controls.portfolio_max_25bp_loss_gbp:,.2f}"
        )
    for isin, w in weights_by_isin.items():
        if abs(w) > controls.max_single_gilt_weight + 1e-9:
            breaches.append(
                f"CONCENTRATION_BREACH: {isin} weight {w:.2%} exceeds limit {controls.max_single_gilt_weight:.2%}"
            )
    return breaches
