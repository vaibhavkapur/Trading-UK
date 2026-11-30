"""Project 20 adapter: conventional UK gilt pricing, curve and duration risk.

Thin translation over the sibling ``uk-government-bond-analytics-engine``
(``gilt_analytics``): pricing goes through ``GiltAnalyticsService.price_gilt``,
portfolio aggregation through ``evaluate_portfolio`` and curve stress through
``run_curve_scenarios``. Gilt reference data, the GBP curve and the London
holiday calendar only exist as the sibling's synthetic fixtures, so every
result carries the fixture clock and dataset ids.

Result dictionaries are analytics payloads: prices, accrued interest, DV01 and
GBP values are the sibling's exact rounded ``Decimal`` values rendered as
strings; yields, durations and convexity are floats.
"""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any, Optional, Sequence

from gilt_analytics.config import load_config
from gilt_analytics.errors import (
    GiltAnalyticsError,
    StaleDataError,
    UnsupportedInstrumentError,
)
from gilt_analytics.errors import ValidationError as SiblingValidationError
from gilt_analytics.models import GiltSpec, GiltValuation, PortfolioPosition, PortfolioRiskSummary
from gilt_analytics.portfolio.analytics import evaluate_portfolio
from gilt_analytics.portfolio.scenarios import ScenarioSpec, run_curve_scenarios
from gilt_analytics.pricing.bond_pricer import value_gilt_from_clean_price, value_gilt_from_yield
from gilt_analytics.service import GiltAnalyticsService
from gilt_analytics.validation import validate_gilt_spec

from uk_trading.domain.errors import (
    CapabilityUnsupported,
    IntegrationFailure,
    PlatformError,
    StaleData,
    ValidationFailure,
)
from uk_trading.domain.models import AdapterEvidence, AssetClass, Instrument
from uk_trading.domain.money import to_decimal
from uk_trading.integrations.base import IntegrationAdapter

GILT_KEY = "gilts"
INDEX_LINKED_FIXTURE_ISIN = "GB00SYNIL019"


class GiltAnalyticsAdapter(IntegrationAdapter):
    project_number = 20
    project_dir = "uk-government-bond-analytics-engine"
    capability = "GiltAnalyticsAdapter"
    responsibility = "Gilt pricing, curve and duration risk"
    required_proof = "clean/dirty price, accrued interest and DV01 reconciliation"
    operations = ["price_gilt", "portfolio_analytics", "curve_shock", "gilt_ladder"]
    limitations = [
        "conventional gilts only; index-linked gilts are rejected with CAPABILITY_UNSUPPORTED",
        "gilt reference data, the GBP nominal curve and the London holiday calendar are the sibling's synthetic "
        "fixtures (clock 2026-05-15T16:30Z); only ISINs in that fixture ladder can be priced",
        "conventions are the sibling's: Act/Act ICMA accrual, semi-annual compounding, T+1 London settlement, "
        "7-business-day ex-dividend window (negative accrued inside it)",
        "curve analytics (z-spread, curve price, shocks) use the fixture curve dated 2026-05-18 regardless of trade date",
        "curve_shock is a full revaluation at constant z-spread, so it differs from yield DV01 x shift by "
        "convexity and curve-vs-yield basis",
        "the sibling's 72h data-freshness guard runs against its own fixture clock, not the flagship clock",
    ]

    # -- sibling wiring ----------------------------------------------------

    def _service(self) -> GiltAnalyticsService:
        try:
            return GiltAnalyticsService(config=load_config(self.fixture_path("configs", "default.json")))
        except (OSError, KeyError, ValueError) as exc:
            raise IntegrationFailure(f"{self.capability}: sibling fixtures unreadable: {exc}") from exc

    def _call(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except UnsupportedInstrumentError as exc:
            raise CapabilityUnsupported(str(exc)) from exc
        except SiblingValidationError as exc:
            raise ValidationFailure(str(exc)) from exc
        except StaleDataError as exc:
            raise StaleData(str(exc)) from exc
        except GiltAnalyticsError as exc:
            raise IntegrationFailure(f"{self.capability}: sibling failed: {exc}") from exc

    @staticmethod
    def _fixture_info(service: GiltAnalyticsService) -> dict[str, Any]:
        curve_prov = service.boe_curve.provenance
        return {
            "clock": service.gilt_provenance.as_of_utc,
            "gilt_dataset": service.gilt_provenance.dataset_id,
            "curve_id": service.boe_curve.curve_id,
            "curve_dataset": curve_prov.dataset_id if curve_prov is not None else None,
            "curve_valuation_date": service.boe_curve.valuation_date.isoformat(),
            "calendar": service.calendar.name,
            "config_version": service.config.config_version,
        }

    @staticmethod
    def _conventions(service: GiltAnalyticsService) -> dict[str, Any]:
        cfg = service.config
        return {
            "day_count": cfg.default_day_count,
            "compounding_frequency": cfg.default_compounding_frequency,
            "settlement_lag_business_days": cfg.settlement_lag_business_days,
            "ex_dividend_business_days": cfg.ex_dividend_business_days,
            "price_basis": "per 100 nominal",
            "rounding": cfg.rounding.rounding_mode,
        }

    @staticmethod
    def _alias(gilt: GiltSpec) -> str:
        """Ladder alias ``<PREFIX>_<coupon %>_<maturity year>``, e.g. ``UKT_4.5_2036``."""
        prefix = gilt.short_name.split()[0]
        return f"{prefix}_{float(gilt.coupon_rate * 100):g}_{gilt.maturity_date.year}"

    def _resolve_isin(
        self, service: GiltAnalyticsService, isin: Optional[str], instrument: Optional[Instrument]
    ) -> str:
        """ISIN from the argument or ``instrument.venue_ids['gilts']`` (an ISIN or a ladder alias)."""
        reference = isin
        if instrument is not None:
            if instrument.asset_class != AssetClass.GILT:
                raise CapabilityUnsupported(
                    f"{instrument.instrument_id}: {instrument.asset_class.value} is not a gilt",
                    details={"instrument_id": instrument.instrument_id},
                )
            mapped = instrument.venue_ids.get(GILT_KEY)
            if not mapped:
                raise ValidationFailure(
                    f"{instrument.instrument_id}: venue_ids['{GILT_KEY}'] must hold the gilt ISIN or ladder alias",
                )
            if isin is not None and isin != mapped:
                raise ValidationFailure("isin argument and instrument mapping differ")
            reference = mapped
        if not reference:
            raise ValidationFailure("an ISIN or a gilt instrument is required")
        if reference in service.gilts_by_isin:
            return reference
        matches = [g.isin for g in service.gilts_by_isin.values() if self._alias(g) == reference]
        if len(matches) > 1:
            raise ValidationFailure(f"gilt alias {reference!r} is ambiguous", details={"isins": matches})
        return matches[0] if matches else reference

    @staticmethod
    def _valuation_dict(val: GiltValuation) -> dict[str, Any]:
        return {
            "isin": val.isin,
            "short_name": val.short_name,
            "currency": val.currency,
            "trade_date": val.trade_date.isoformat(),
            "settlement_date": val.settlement_date.isoformat(),
            "is_ex_dividend": val.is_ex_dividend,
            "ex_dividend_date": val.ex_dividend_date.isoformat(),
            "next_coupon_date": val.next_coupon_date.isoformat(),
            "clean_price": str(val.clean_price),
            "accrued_interest": str(val.accrued_interest),
            "dirty_price": str(val.dirty_price),
            "yield_to_maturity": val.yield_to_maturity,
            "macaulay_duration": val.macaulay_duration,
            "modified_duration": val.modified_duration,
            "convexity": val.convexity,
            "dv01_per_100": str(val.dv01_per_100),
            "fd_dv01_per_100": str(val.fd_dv01_per_100),
            "dv01_fd_rel_error": val.dv01_fd_rel_error,
            "remaining_cash_flows": val.remaining_cash_flows,
            "z_spread_bps": val.z_spread_bps,
            "curve_clean_price": str(val.curve_clean_price) if val.curve_clean_price is not None else None,
            "curve_dirty_price": str(val.curve_dirty_price) if val.curve_dirty_price is not None else None,
        }

    # -- operations ----------------------------------------------------------

    def gilt_ladder(self) -> dict[str, Any]:
        """The sibling fixture's gilts (the only ISINs this adapter can price) with fixture provenance."""
        service = self._service()
        gilts = [
            {
                "isin": g.isin,
                "alias": self._alias(g),
                "short_name": g.short_name,
                "gilt_type": g.gilt_type.value,
                "supported": g.gilt_type.value == "CONVENTIONAL",
                "coupon_rate": str(g.coupon_rate),
                "issue_date": g.issue_date.isoformat(),
                "maturity_date": g.maturity_date.isoformat(),
                "market_clean_price": str(g.market_clean_price) if g.market_clean_price is not None else None,
            }
            for g in service.list_gilts(include_unsupported=True)
        ]
        return {
            "venue_ids_key": GILT_KEY,
            "gilts": gilts,
            "default_trade_date": service.default_trade_date.isoformat(),
            "default_portfolio": [
                {"position_id": p.position_id, "isin": p.isin, "nominal": str(p.nominal_gbp)}
                for p in service.default_positions
            ],
            "holiday_calendar_years": sorted({d.year for d in service.calendar.holidays}),
            "fixture": self._fixture_info(service),
            "conventions": self._conventions(service),
        }

    def price_gilt(
        self,
        isin: Optional[str] = None,
        *,
        instrument: Optional[Instrument] = None,
        trade_date: Optional[date] = None,
        settlement_date: Optional[date] = None,
        clean_price: Optional[Decimal] = None,
        ytm: Optional[float] = None,
    ) -> dict[str, Any]:
        """Clean/dirty price, accrued interest, yield, duration and DV01 for one conventional gilt.

        Price from a clean price (per 100, ``Decimal``), from a yield (``ytm``, decimal fraction), or
        from the fixture's market clean price when neither is given. ``trade_date`` defaults to the
        fixture trade date; settlement is T+1 on the sibling's London calendar unless an explicit
        ``settlement_date`` is given, which is then used as supplied (no business-day adjustment).
        """
        service = self._service()
        resolved = self._resolve_isin(service, isin, instrument)
        if clean_price is not None and ytm is not None:
            raise ValidationFailure("give either clean_price or ytm, not both")
        price = to_decimal(clean_price, field="clean_price") if clean_price is not None else None
        if price is not None and price <= 0:
            raise ValidationFailure("clean_price must be positive")
        if ytm is not None and (isinstance(ytm, bool) or not isinstance(ytm, (int, float)) or not math.isfinite(ytm)):
            raise ValidationFailure("ytm must be a finite decimal fraction such as 0.045")
        if settlement_date is None:
            val, _ = self._call(
                service.price_gilt,
                resolved,
                trade_date=trade_date,
                clean_price=price,
                ytm=float(ytm) if ytm is not None else None,
                correlation_id=f"ukt-gilt-{resolved}",
            )
        else:
            traded = trade_date if trade_date is not None else min(service.default_trade_date, settlement_date)
            if settlement_date < traded:
                raise ValidationFailure("settlement_date precedes trade_date")
            val = self._call(
                self._value_on_settlement, service, resolved, traded, settlement_date, price,
                float(ytm) if ytm is not None else None,
            )
        out = self._valuation_dict(val)
        out["price_source"] = (
            "input ytm" if ytm is not None else "input clean_price" if price is not None else "fixture market_clean_price"
        )
        out["conventions"] = self._conventions(service)
        out["fixture"] = self._fixture_info(service)
        out["disclaimer"] = "Model analytics on synthetic fixtures; not a tradable quote."
        return out

    @staticmethod
    def _value_on_settlement(
        service: GiltAnalyticsService,
        isin: str,
        trade_date: date,
        settlement_date: date,
        clean_price: Optional[Decimal],
        ytm: Optional[float],
    ) -> GiltValuation:
        """The same sibling calls as ``GiltAnalyticsService.price_gilt``, with an explicit settlement date."""
        service.check_freshness()
        if isin not in service.gilts_by_isin:
            raise SiblingValidationError(f"Unknown gilt ISIN '{isin}'.")
        gilt = service.gilts_by_isin[isin]
        validate_gilt_spec(gilt, controls=service.config.controls)
        cfg = service.config
        common: dict[str, Any] = dict(
            gilt=gilt,
            trade_date=trade_date,
            calendar=service.calendar,
            settlement_date=settlement_date,
            tolerances=cfg.numerical_tolerances,
            rounding=cfg.rounding,
        )
        if ytm is not None:
            val = value_gilt_from_yield(ytm=ytm, **common)
        else:
            price = clean_price if clean_price is not None else gilt.market_clean_price
            if price is None:
                raise SiblingValidationError(f"Provide clean_price or ytm for gilt {isin}.")
            val = value_gilt_from_clean_price(clean_price=price, **common)
        curve = service.boe_curve
        curve_clean, curve_dirty = curve.price_gilt(gilt, val.settlement_date, service.calendar, rounding=cfg.rounding)
        z_spread = curve.solve_z_spread_bps(
            gilt, val.settlement_date, val.dirty_price, service.calendar, tolerances=cfg.numerical_tolerances
        )
        return replace(val, z_spread_bps=z_spread, curve_clean_price=curve_clean, curve_dirty_price=curve_dirty)

    def _portfolio(
        self, positions: Optional[Sequence[dict[str, Any]]], trade_date: Optional[date]
    ) -> tuple[GiltAnalyticsService, PortfolioRiskSummary, dict[str, GiltSpec]]:
        service = self._service()
        self._call(service.check_freshness)
        gilts = dict(service.gilts_by_isin)
        if positions is None:
            sibling_positions = list(service.default_positions)
        else:
            sibling_positions = []
            overrides: dict[str, Decimal] = {}
            try:
                for index, row in enumerate(positions):
                    isin = self._resolve_isin(service, row.get("isin"), row.get("instrument"))
                    nominal = to_decimal(row["nominal"], field=f"positions[{index}].nominal")
                    sibling_positions.append(
                        PortfolioPosition(
                            position_id=str(row.get("position_id", f"POS-{index + 1}")),
                            isin=isin,
                            nominal_gbp=nominal,
                            book=str(row.get("book", "DEFAULT")),
                        )
                    )
                    if row.get("clean_price") is not None:
                        price = to_decimal(row["clean_price"], field=f"positions[{index}].clean_price")
                        if price <= 0:
                            raise ValidationFailure(f"positions[{index}].clean_price must be positive")
                        if overrides.get(isin, price) != price:
                            raise ValidationFailure(f"conflicting clean prices supplied for {isin}")
                        overrides[isin] = price
            except (KeyError, AttributeError, TypeError) as exc:
                raise ValidationFailure(f"malformed gilt position: {exc!r}") from exc
            for isin, price in overrides.items():
                if isin in gilts:
                    gilts[isin] = replace(gilts[isin], market_clean_price=price)
        summary = self._call(
            evaluate_portfolio,
            portfolio_id=service.default_portfolio_id if positions is None else "UKT-GILT-PORTFOLIO",
            trade_date=trade_date if trade_date is not None else service.default_trade_date,
            positions=sibling_positions,
            gilts_by_isin=gilts,
            curve=service.boe_curve,
            calendar=service.calendar,
            config=service.config,
        )
        return service, summary, gilts

    def portfolio_analytics(
        self,
        positions: Optional[list[dict[str, Any]]] = None,
        *,
        trade_date: Optional[date] = None,
    ) -> dict[str, Any]:
        """Dirty value and DV01 for a gilt portfolio; portfolio DV01 reconciles to the sum of position DV01s.

        ``positions`` rows: ``{"position_id", "isin" | "instrument", "nominal", "clean_price"?}``
        (nominal in GBP face value; ``isin`` may be a ladder alias). ``None`` uses the sibling's three-gilt fixture ladder.
        """
        service, summary, _ = self._portfolio(positions, trade_date)
        rows = []
        dv01_sum = Decimal("0")
        for pv in summary.positions:
            dv01_sum += pv.dv01_gbp
            row = self._valuation_dict(pv.valuation)
            row.update(
                {
                    "position_id": pv.position.position_id,
                    "nominal": str(pv.position.nominal_gbp),
                    "clean_value": str(pv.clean_market_value_gbp),
                    "accrued_value": str(pv.accrued_value_gbp),
                    "dirty_value": str(pv.dirty_market_value_gbp),
                    "dv01": str(pv.dv01_gbp),
                    "key_rate_dv01": {k: str(v) for k, v in pv.key_rate_dv01_gbp.items()},
                    "weight": pv.weight,
                }
            )
            rows.append(row)
        return {
            "portfolio_id": summary.portfolio_id,
            "trade_date": summary.trade_date.isoformat(),
            "settlement_date": summary.settlement_date.isoformat(),
            "currency": summary.currency,
            "total_nominal": str(summary.total_nominal_gbp),
            "total_clean_value": str(summary.total_clean_value_gbp),
            "total_accrued_value": str(summary.total_accrued_value_gbp),
            "total_dirty_value": str(summary.total_dirty_value_gbp),
            "total_dv01": str(summary.total_dv01_gbp),
            "sum_position_dv01": str(dv01_sum),
            "dv01_reconciliation_difference": str(summary.total_dv01_gbp - dv01_sum),
            "weighted_ytm": summary.weighted_ytm,
            "weighted_modified_duration": summary.weighted_modified_duration,
            "weighted_convexity": summary.weighted_convexity,
            "key_rate_dv01": {k: str(v) for k, v in summary.key_rate_dv01_gbp.items()},
            "limit_breaches": list(summary.limit_breaches),
            "positions": rows,
            "conventions": self._conventions(service),
            "fixture": self._fixture_info(service),
        }

    def curve_shock(
        self,
        bp: float,
        positions: Optional[list[dict[str, Any]]] = None,
        *,
        trade_date: Optional[date] = None,
    ) -> dict[str, Any]:
        """P&L of a parallel GBP curve shift of ``bp`` basis points (full revaluation at constant z-spread)."""
        if isinstance(bp, bool) or not isinstance(bp, (int, float)) or not math.isfinite(bp):
            raise ValidationFailure("bp must be a finite number of basis points")
        service, summary, gilts = self._portfolio(positions, trade_date)
        spec = ScenarioSpec(
            name=f"PARALLEL_{float(bp):+g}BP",
            description=f"Parallel {float(bp):+g}bp GBP curve shift",
            parallel_bps=float(bp),
        )
        outcome = self._call(
            run_curve_scenarios,
            summary=summary,
            gilts_by_isin=gilts,
            base_curve=service.boe_curve,
            calendar=service.calendar,
            config=service.config,
            scenarios=[spec],
        )[0]
        return {
            "scenario": outcome.scenario_name,
            "shift_bp": float(bp),
            "method": "full revaluation off the shifted curve, z-spreads held constant",
            "portfolio_id": summary.portfolio_id,
            "settlement_date": summary.settlement_date.isoformat(),
            "base_dirty_value": str(outcome.base_dirty_value_gbp),
            "stressed_dirty_value": str(outcome.stressed_dirty_value_gbp),
            "pnl": str(outcome.pnl_gbp),
            "pnl_pct": outcome.pnl_pct,
            "taylor_approx_pnl": str(outcome.taylor_approx_pnl_gbp),
            "unexplained_residual": str(outcome.unexplained_residual_gbp),
            "position_pnls": {k: str(v) for k, v in outcome.position_pnls_gbp.items()},
            "total_dv01": str(summary.total_dv01_gbp),
            "currency": summary.currency,
            "fixture": self._fixture_info(service),
        }

    # -- evidence ----------------------------------------------------------

    def self_check(self) -> AdapterEvidence:
        """Price the fixture 10Y gilt, reconcile DV01 across the fixture ladder, reject the linker."""
        try:
            ten_year = self.price_gilt("GB00SYN00104")
            portfolio = self.portfolio_analytics()
            up_25 = self.curve_shock(25.0)
            try:
                self.price_gilt(INDEX_LINKED_FIXTURE_ISIN)
                linker = "NOT REJECTED"
            except CapabilityUnsupported as exc:
                linker = exc.code
        except PlatformError:
            raise
        clean = Decimal(ten_year["clean_price"])
        accrued = Decimal(ten_year["accrued_interest"])
        dirty = Decimal(ten_year["dirty_price"])
        summary = {
            "isin": ten_year["isin"],
            "settlement_date": ten_year["settlement_date"],
            "clean_price": ten_year["clean_price"],
            "accrued_interest": ten_year["accrued_interest"],
            "dirty_price": ten_year["dirty_price"],
            "clean_plus_accrued_minus_dirty": str(clean + accrued - dirty),
            "yield_to_maturity": ten_year["yield_to_maturity"],
            "modified_duration": ten_year["modified_duration"],
            "dv01_per_100": ten_year["dv01_per_100"],
            "portfolio_dirty_value": portfolio["total_dirty_value"],
            "portfolio_dv01": portfolio["total_dv01"],
            "sum_position_dv01": portfolio["sum_position_dv01"],
            "parallel_plus_25bp_pnl": up_25["pnl"],
            "index_linked_rejection": linker,
            "fixture_clock": ten_year["fixture"]["clock"],
        }
        ok = (
            clean + accrued == dirty
            and portfolio["total_dv01"] == portfolio["sum_position_dv01"]
            and Decimal(up_25["pnl"]) < 0
            and linker == "CAPABILITY_UNSUPPORTED"
        )
        if not ok:
            raise IntegrationFailure(f"{self.capability}: self-check failed", details={"summary": summary})
        return self.evidence(
            invoked=[
                "gilt_analytics.config.load_config(configs/default.json)",
                "gilt_analytics.service.GiltAnalyticsService.price_gilt",
                "gilt_analytics.pricing.bond_pricer.value_gilt_from_yield / value_gilt_from_clean_price (explicit settlement)",
                "gilt_analytics.service.GiltAnalyticsService.check_freshness",
                "gilt_analytics.portfolio.analytics.evaluate_portfolio",
                "gilt_analytics.portfolio.scenarios.run_curve_scenarios",
                "gilt_analytics.validation.validate_gilt_spec (index-linked rejection)",
            ],
            summary=summary,
        )
