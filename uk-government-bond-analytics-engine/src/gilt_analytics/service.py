"""Application service orchestrating fixtures, freshness controls, pricing, curves, and audits."""

from __future__ import annotations

from dataclasses import asdict
from datetime import date, datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
import uuid

from gilt_analytics.benchmarks.quantlib_crosscheck import (
    BenchmarkComparison,
    quantlib_available,
    run_live_quantlib_crosscheck,
    run_reference_benchmark_suite,
)
from gilt_analytics.calendar import UKLondonCalendar
from gilt_analytics.config import EngineConfig, load_config
from gilt_analytics.curve.bootstrap import bootstrap_gbp_curve, load_bootstrap_instruments
from gilt_analytics.curve.yield_curve import GBPYieldCurve
from gilt_analytics.errors import ValidationError
from gilt_analytics.models import (
    AuditEnvelope,
    GiltSpec,
    GiltValuation,
    PortfolioPosition,
    PortfolioRiskSummary,
    ProvenanceMetadata,
    ScenarioOutcome,
)
from gilt_analytics.portfolio.analytics import evaluate_portfolio
from gilt_analytics.portfolio.scenarios import (
    ScenarioSpec,
    default_uk_gilt_scenarios,
    run_curve_scenarios,
)
from gilt_analytics.pricing.bond_pricer import (
    value_gilt_from_clean_price,
    value_gilt_from_yield,
)
from gilt_analytics.validation import validate_gilt_spec, validate_market_data_freshness


def _json_default(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, (date, datetime)):
        return obj.isoformat()
    if hasattr(obj, "value"):
        return obj.value
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


class GiltAnalyticsService:
    """Offline-first facade separating domain logic from CLI, HTTP, FastAPI, and Streamlit transports."""

    def __init__(
        self,
        config: Optional[EngineConfig] = None,
        reference_time_utc: Optional[datetime] = None,
    ) -> None:
        self.config = config if config is not None else load_config()
        self.calendar = UKLondonCalendar.from_fixture(self.config.resolve_fixture("uk_bank_holidays"))

        # Load gilt metadata fixture
        gilt_path = self.config.resolve_fixture("gilt_metadata")
        with gilt_path.open("r", encoding="utf-8") as f:
            gilt_raw = json.load(f)
        self.gilt_provenance = ProvenanceMetadata.from_dict(gilt_raw["metadata"])
        self.gilts_by_isin: Dict[str, GiltSpec] = {}
        for item in gilt_raw["gilts"]:
            spec = GiltSpec.from_dict(item)
            self.gilts_by_isin[spec.isin] = spec

        # Load BoE synthetic nominal curve fixture
        curve_path = self.config.resolve_fixture("boe_yield_curve")
        self.boe_curve = GBPYieldCurve.from_boe_fixture(
            curve_path,
            interpolation=self.config.curve.default_interpolation,
        )

        # Load portfolio fixture
        port_path = self.config.resolve_fixture("portfolio_positions")
        with port_path.open("r", encoding="utf-8") as f:
            port_raw = json.load(f)
        self.portfolio_provenance = ProvenanceMetadata.from_dict(port_raw["metadata"])
        self.default_portfolio_id = str(port_raw["portfolio_id"])
        self.default_trade_date = date.fromisoformat(str(port_raw["trade_date"]))
        self.default_positions = tuple(
            PortfolioPosition.from_dict(p) for p in port_raw["positions"]
        )

        # Reference time defaults to the fixture snapshot timestamp for reproducible offline runs
        self.reference_time_utc = (
            reference_time_utc
            if reference_time_utc is not None
            else self.gilt_provenance.as_of_datetime
        )
        self.audit_log: List[AuditEnvelope] = []

    def check_freshness(self, now_utc: Optional[datetime] = None) -> None:
        ref = now_utc if now_utc is not None else self.reference_time_utc
        max_h = self.config.controls.max_market_data_age_hours
        validate_market_data_freshness(self.gilt_provenance, ref, max_h)
        if self.boe_curve.provenance is not None:
            validate_market_data_freshness(self.boe_curve.provenance, ref, max_h)

    def _record_audit(
        self,
        operation: str,
        payload: Dict[str, Any],
        status: str = "OK",
        correlation_id: Optional[str] = None,
    ) -> AuditEnvelope:
        env = AuditEnvelope(
            correlation_id=correlation_id or str(uuid.uuid4()),
            config_version=self.config.config_version,
            timestamp_utc=datetime.now(timezone.utc).isoformat(),
            operation=operation,
            status=status,
            provenance={
                "gilt_dataset": self.gilt_provenance.dataset_id,
                "gilt_as_of_utc": self.gilt_provenance.as_of_utc,
                "curve_dataset": self.boe_curve.provenance.dataset_id if self.boe_curve.provenance else None,
                "curve_id": self.boe_curve.curve_id,
                "calendar": self.calendar.name,
            },
            payload=json.loads(json.dumps(payload, default=_json_default)),
        )
        self.audit_log.append(env)
        return env

    def list_gilts(self, include_unsupported: bool = False) -> List[GiltSpec]:
        if include_unsupported:
            return list(self.gilts_by_isin.values())
        return [g for g in self.gilts_by_isin.values() if g.gilt_type.value == "CONVENTIONAL"]

    def price_gilt(
        self,
        isin: str,
        trade_date: Optional[date] = None,
        clean_price: Optional[Decimal] = None,
        ytm: Optional[float] = None,
        curve: Optional[GBPYieldCurve] = None,
        correlation_id: Optional[str] = None,
        now_utc: Optional[datetime] = None,
    ) -> Tuple[GiltValuation, AuditEnvelope]:
        self.check_freshness(now_utc=now_utc)
        if isin not in self.gilts_by_isin:
            raise ValidationError(f"Unknown gilt ISIN '{isin}'.")
        gilt = self.gilts_by_isin[isin]
        validate_gilt_spec(gilt, controls=self.config.controls)

        td = trade_date if trade_date is not None else self.default_trade_date
        if ytm is not None:
            val = value_gilt_from_yield(
                gilt=gilt,
                trade_date=td,
                ytm=ytm,
                calendar=self.calendar,
                tolerances=self.config.numerical_tolerances,
                rounding=self.config.rounding,
            )
        else:
            px = clean_price if clean_price is not None else gilt.market_clean_price
            if px is None:
                raise ValidationError(f"Provide clean_price or ytm for gilt {isin}.")
            val = value_gilt_from_clean_price(
                gilt=gilt,
                trade_date=td,
                clean_price=px,
                calendar=self.calendar,
                tolerances=self.config.numerical_tolerances,
                rounding=self.config.rounding,
            )

        active_curve = curve if curve is not None else self.boe_curve
        c_clean, c_dirty = active_curve.price_gilt(
            gilt, val.settlement_date, self.calendar, rounding=self.config.rounding
        )
        z_bps = active_curve.solve_z_spread_bps(
            gilt,
            val.settlement_date,
            val.dirty_price,
            self.calendar,
            tolerances=self.config.numerical_tolerances,
        )
        from dataclasses import replace

        enriched = replace(
            val,
            z_spread_bps=z_bps,
            curve_clean_price=c_clean,
            curve_dirty_price=c_dirty,
        )
        audit = self._record_audit("price_gilt", asdict(enriched), correlation_id=correlation_id)
        return enriched, audit

    def build_bootstrapped_curve(
        self,
        interpolation: str = "log_linear_df",
        correlation_id: Optional[str] = None,
    ) -> Tuple[GBPYieldCurve, AuditEnvelope]:
        val_date, instruments, prov = load_bootstrap_instruments(
            self.config.resolve_fixture("bootstrap_instruments")
        )
        curve = bootstrap_gbp_curve(
            valuation_date=val_date,
            instruments=instruments,
            calendar=self.calendar,
            curve_id="GBP_BOOTSTRAPPED_SYNTH",
            interpolation=interpolation,
            provenance=prov,
            tolerances=self.config.numerical_tolerances,
        )
        payload = {
            "curve_id": curve.curve_id,
            "valuation_date": curve.valuation_date.isoformat(),
            "interpolation": curve.interpolation,
            "pillars": [asdict(p) for p in curve.pillars],
        }
        audit = self._record_audit("bootstrap_curve", payload, correlation_id=correlation_id)
        return curve, audit

    def run_portfolio_and_scenarios(
        self,
        trade_date: Optional[date] = None,
        positions: Optional[Sequence[PortfolioPosition]] = None,
        curve: Optional[GBPYieldCurve] = None,
        scenarios: Optional[Sequence[ScenarioSpec]] = None,
        correlation_id: Optional[str] = None,
        now_utc: Optional[datetime] = None,
    ) -> Tuple[PortfolioRiskSummary, List[ScenarioOutcome], AuditEnvelope]:
        self.check_freshness(now_utc=now_utc)
        td = trade_date if trade_date is not None else self.default_trade_date
        pos_list = list(positions) if positions is not None else list(self.default_positions)
        active_curve = curve if curve is not None else self.boe_curve

        summary = evaluate_portfolio(
            portfolio_id=self.default_portfolio_id,
            trade_date=td,
            positions=pos_list,
            gilts_by_isin=self.gilts_by_isin,
            curve=active_curve,
            calendar=self.calendar,
            config=self.config,
        )
        outcomes = run_curve_scenarios(
            summary=summary,
            gilts_by_isin=self.gilts_by_isin,
            base_curve=active_curve,
            calendar=self.calendar,
            config=self.config,
            scenarios=scenarios if scenarios is not None else default_uk_gilt_scenarios(),
        )
        payload = {
            "portfolio_summary": asdict(summary),
            "scenarios": [asdict(o) for o in outcomes],
        }
        audit = self._record_audit("portfolio_scenarios", payload, correlation_id=correlation_id)
        return summary, outcomes, audit

    def run_benchmarks(self, include_live_quantlib: bool = True) -> List[BenchmarkComparison]:
        results = run_reference_benchmark_suite(
            fixture_path=self.config.resolve_fixture("quantlib_benchmarks"),
            calendar=self.calendar,
            tolerances=self.config.numerical_tolerances,
            rounding=self.config.rounding,
        )
        if include_live_quantlib and quantlib_available():
            td = self.default_trade_date
            settle = self.calendar.settlement_date(td, self.config.settlement_lag_business_days)
            for isin in ("GB00SYN00021", "GB00SYN00104", "GB00SYN00302"):
                gilt = self.gilts_by_isin[isin]
                results.append(
                    run_live_quantlib_crosscheck(
                        gilt=gilt,
                        trade_date=td,
                        settlement_date=settle,
                        ytm=0.045,
                        calendar=self.calendar,
                        tolerances=self.config.numerical_tolerances,
                        rounding=self.config.rounding,
                    )
                )
        return results
