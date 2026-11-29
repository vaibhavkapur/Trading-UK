"""Application service layer orchestrating domain logic with audit trails and fixture loading."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from options_engine.benchmarks.quantlib_crosscheck import BenchmarkSuiteReport, run_benchmark_suite
from options_engine.config import EngineConfig, load_config
from options_engine.math_utils import quantize_decimal, quantize_money
from options_engine.models import (
    AuditRecord,
    ContractSpec,
    Currency,
    DayCountConvention,
    ExerciseStyle,
    ImpliedVolResult,
    MarketDataProvenance,
    MarketDataSnapshot,
    OptionType,
    PortfolioPosition,
    PricingModel,
    PricingRequest,
    PricingResult,
    UnderlyingType,
)
from options_engine.portfolio.aggregator import PortfolioValuationReport, aggregate_portfolio
from options_engine.portfolio.scenarios import ScenarioDashboard, run_scenario_grid
from options_engine.pricing.dispatcher import price_option
from options_engine.pricing.finite_diff import FiniteDiffReport, verify_greeks_finite_difference
from options_engine.pricing.implied_vol import solve_implied_volatility
from options_engine.surface.arbitrage import ArbitrageDiagnosticsReport, diagnose_surface_arbitrage
from options_engine.surface.vol_surface import VolatilitySlice, VolatilitySurface
from options_engine.validation import (
    OptionsEngineError,
    compute_time_to_expiry,
    ensure_utc,
    parse_utc_timestamp,
    resolve_pricing_model,
    validate_contract,
    validate_market_data,
)


def parse_provenance(data: Dict[str, Any]) -> MarketDataProvenance:
    return MarketDataProvenance(
        source=str(data["source"]),
        as_of=parse_utc_timestamp(str(data["as_of"]), "provenance.as_of"),
        revision=str(data["revision"]),
        licence=str(data["licence"]),
        adjustment_convention=str(data.get("adjustment_convention", "unadjusted_synthetic")),
    )


def parse_contract(data: Dict[str, Any]) -> ContractSpec:
    return ContractSpec(
        contract_id=str(data["contract_id"]),
        underlying=str(data["underlying"]),
        underlying_type=UnderlyingType(str(data["underlying_type"]).upper()),
        option_type=OptionType(str(data["option_type"]).upper()),
        strike=Decimal(str(data["strike"])),
        expiry=parse_utc_timestamp(str(data["expiry"]), "contract.expiry"),
        exercise_style=ExerciseStyle(str(data.get("exercise_style", "EUROPEAN")).upper()),
        currency=Currency(str(data.get("currency", "GBP")).upper()),
        multiplier=Decimal(str(data.get("multiplier", "10"))),
        exchange=str(data.get("exchange", "ICE_EUROPE")),
        day_count=DayCountConvention(str(data.get("day_count", "ACT/365F"))),
    )


def parse_market_snapshot(data: Dict[str, Any], default_provenance: Optional[MarketDataProvenance] = None) -> MarketDataSnapshot:
    prov = parse_provenance(data["provenance"]) if "provenance" in data else default_provenance
    if prov is None:
        raise OptionsEngineError("Market data snapshot requires provenance metadata.")
    return MarketDataSnapshot(
        underlying=str(data["underlying"]),
        spot_or_forward=float(data["spot_or_forward"]),
        risk_free_rate=float(data["risk_free_rate"]),
        dividend_yield=float(data.get("dividend_yield", 0.0)),
        volatility=float(data.get("volatility", 0.0)),
        provenance=prov,
        market_price=float(data["market_price"]) if data.get("market_price") is not None else None,
        bid=float(data["bid"]) if data.get("bid") is not None else None,
        ask=float(data["ask"]) if data.get("ask") is not None else None,
    )


class PricingService:
    """Transport-agnostic service with correlation IDs, audit logging, and domain controls."""

    def __init__(self, config: Optional[EngineConfig] = None) -> None:
        self.config = config or load_config()
        self._audit_log: List[AuditRecord] = []

    @property
    def audit_log(self) -> List[AuditRecord]:
        return list(self._audit_log)

    def _new_correlation_id(self, provided: Optional[str] = None) -> str:
        return provided.strip() if (provided and provided.strip()) else f"eope-{uuid.uuid4().hex[:12]}"

    def _record_audit(
        self,
        correlation_id: str,
        operation: str,
        status: str,
        inputs_summary: Dict[str, Any],
        outcome_summary: Dict[str, Any],
    ) -> None:
        self._audit_log.append(
            AuditRecord(
                correlation_id=correlation_id,
                timestamp_utc=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                operation=operation,
                config_version=self.config.config_version,
                status=status,
                inputs_summary=inputs_summary,
                outcome_summary=outcome_summary,
            )
        )

    def price(self, request: PricingRequest) -> PricingResult:
        corr_id = self._new_correlation_id(request.correlation_id)
        val_time = ensure_utc(request.valuation_time or request.market.provenance.as_of, "valuation_time")
        inputs_summary = {
            "contract_id": request.contract.contract_id,
            "underlying": request.contract.underlying,
            "underlying_type": request.contract.underlying_type.value,
            "exercise_style": request.contract.exercise_style.value,
            "strike": str(request.contract.strike),
            "spot_or_forward": request.market.spot_or_forward,
            "volatility": request.market.volatility,
            "valuation_time": val_time.isoformat(),
        }
        try:
            validate_contract(request.contract, self.config)
            md_warnings = validate_market_data(request.contract, request.market, val_time, self.config)
            model = resolve_pricing_model(request.contract, request.model_override)
            t_years, is_expired, exp_warnings = compute_time_to_expiry(request.contract, val_time)
            warnings = md_warnings + exp_warnings

            raw = price_option(
                model=model,
                spot_or_forward=request.market.spot_or_forward,
                strike=float(request.contract.strike),
                time_to_expiry=t_years,
                risk_free_rate=request.market.risk_free_rate,
                dividend_yield=request.market.dividend_yield,
                volatility=request.market.volatility,
                option_type=request.contract.option_type,
            )

            rounding_mode = self.config.money_rounding.rounding_mode
            unit_dec = quantize_money(raw.price, self.config.money_rounding.unit_price_decimals, rounding_mode)
            ccy_dec = self.config.money_rounding.currency_decimals.get(request.contract.currency.value, 2)
            contract_val = quantize_decimal(
                Decimal(str(raw.price)) * request.contract.multiplier, ccy_dec, rounding_mode
            )

            result = PricingResult(
                contract_id=request.contract.contract_id,
                model=model,
                currency=request.contract.currency,
                unit_price=raw.price,
                unit_price_decimal=unit_dec,
                contract_value=contract_val,
                intrinsic_value=raw.intrinsic_value,
                time_value=raw.time_value,
                time_to_expiry_years=t_years,
                forward_price=raw.forward_price,
                discount_factor=raw.discount_factor,
                greeks=raw.greeks,
                d1=raw.d1,
                d2=raw.d2,
                is_expired=is_expired,
                correlation_id=corr_id,
                config_version=self.config.config_version,
                warnings=warnings,
            )
            self._record_audit(
                corr_id,
                "price",
                "OK",
                inputs_summary,
                {"model": model.value, "unit_price": str(unit_dec), "contract_value": str(contract_val)},
            )
            return result
        except Exception as exc:
            self._record_audit(
                corr_id,
                "price",
                "ERROR",
                inputs_summary,
                {"error_type": type(exc).__name__, "message": str(exc)},
            )
            raise

    def implied_volatility(
        self,
        contract: ContractSpec,
        market: MarketDataSnapshot,
        market_price: float,
        valuation_time: Optional[datetime] = None,
        model_override: Optional[PricingModel] = None,
        correlation_id: Optional[str] = None,
    ) -> ImpliedVolResult:
        corr_id = self._new_correlation_id(correlation_id)
        val_time = ensure_utc(valuation_time or market.provenance.as_of, "valuation_time")
        inputs_summary = {
            "contract_id": contract.contract_id,
            "market_price": market_price,
            "spot_or_forward": market.spot_or_forward,
            "strike": str(contract.strike),
        }
        try:
            validate_contract(contract, self.config)
            validate_market_data(contract, market, val_time, self.config, require_volatility=False)
            model = resolve_pricing_model(contract, model_override)
            t_years, _, _ = compute_time_to_expiry(contract, val_time)
            tols = self.config.numerical_tolerances

            raw_iv = solve_implied_volatility(
                model=model,
                market_price=market_price,
                spot_or_forward=market.spot_or_forward,
                strike=float(contract.strike),
                time_to_expiry=t_years,
                risk_free_rate=market.risk_free_rate,
                dividend_yield=market.dividend_yield,
                option_type=contract.option_type,
                price_tol=tols.iv_price_tol,
                vol_tol=tols.iv_vol_tol,
                max_iterations=tols.iv_max_iterations,
                min_vol=tols.iv_min_vol,
                max_vol=tols.iv_max_vol,
            )
            result = ImpliedVolResult(
                contract_id=contract.contract_id,
                model=model,
                market_price=market_price,
                implied_volatility=raw_iv.implied_volatility,
                model_price=raw_iv.model_price,
                price_error=raw_iv.price_error,
                iterations=raw_iv.iterations,
                method=raw_iv.method,
                lower_bound=raw_iv.lower_bound,
                upper_bound=raw_iv.upper_bound,
                correlation_id=corr_id,
            )
            self._record_audit(
                corr_id,
                "implied_volatility",
                "OK",
                inputs_summary,
                {"implied_volatility": raw_iv.implied_volatility, "method": raw_iv.method},
            )
            return result
        except Exception as exc:
            self._record_audit(
                corr_id,
                "implied_volatility",
                "ERROR",
                inputs_summary,
                {"error_type": type(exc).__name__, "message": str(exc)},
            )
            raise

    def verify_greeks(
        self,
        contract: ContractSpec,
        market: MarketDataSnapshot,
        valuation_time: Optional[datetime] = None,
        model_override: Optional[PricingModel] = None,
    ) -> FiniteDiffReport:
        val_time = ensure_utc(valuation_time or market.provenance.as_of, "valuation_time")
        validate_contract(contract, self.config)
        validate_market_data(contract, market, val_time, self.config)
        model = resolve_pricing_model(contract, model_override)
        t_years, _, _ = compute_time_to_expiry(contract, val_time)
        return verify_greeks_finite_difference(
            model=model,
            spot_or_forward=market.spot_or_forward,
            strike=float(contract.strike),
            time_to_expiry=t_years,
            risk_free_rate=market.risk_free_rate,
            dividend_yield=market.dividend_yield,
            volatility=market.volatility,
            option_type=contract.option_type,
            tolerances=self.config.numerical_tolerances,
        )

    def diagnose_surface(self, surface: VolatilitySurface, correlation_id: Optional[str] = None) -> ArbitrageDiagnosticsReport:
        corr_id = self._new_correlation_id(correlation_id)
        report = diagnose_surface_arbitrage(surface, tolerance=self.config.numerical_tolerances.arbitrage_tol)
        self._record_audit(
            corr_id,
            "diagnose_surface",
            "OK" if report.is_arbitrage_free else "VIOLATIONS_FOUND",
            {"underlying": surface.underlying, "slice_count": len(surface.slices)},
            {"is_arbitrage_free": report.is_arbitrage_free, "violations": len(report.violations)},
        )
        return report

    def evaluate_portfolio(
        self,
        positions: Sequence[PortfolioPosition],
        valuation_time: datetime,
        correlation_id: Optional[str] = None,
    ) -> PortfolioValuationReport:
        corr_id = self._new_correlation_id(correlation_id)
        report = aggregate_portfolio(positions, ensure_utc(valuation_time, "valuation_time"), self.config, corr_id)
        self._record_audit(
            corr_id,
            "evaluate_portfolio",
            "OK" if not report.limit_breaches else "LIMIT_BREACH",
            {"position_count": len(positions)},
            {
                "currencies": list(report.totals_by_currency.keys()),
                "limit_breaches": report.limit_breaches,
            },
        )
        return report

    def run_scenarios(
        self,
        positions: Sequence[PortfolioPosition],
        valuation_time: datetime,
        spot_shocks_pct: Sequence[float] = (-0.10, -0.05, 0.0, 0.05, 0.10),
        vol_shocks_abs: Sequence[float] = (-0.03, 0.0, 0.03),
        horizon_days: int = 0,
        correlation_id: Optional[str] = None,
    ) -> ScenarioDashboard:
        corr_id = self._new_correlation_id(correlation_id)
        dashboard = run_scenario_grid(
            positions=positions,
            valuation_time=ensure_utc(valuation_time, "valuation_time"),
            config=self.config,
            correlation_id=corr_id,
            spot_shocks_pct=spot_shocks_pct,
            vol_shocks_abs=vol_shocks_abs,
            horizon_days=horizon_days,
        )
        self._record_audit(
            corr_id,
            "run_scenarios",
            "OK",
            {"position_count": len(positions), "horizon_days": horizon_days},
            {"cells": len(dashboard.cells), "currencies": dashboard.currencies},
        )
        return dashboard

    def run_benchmarks(self, fixture_path: Optional[Path] = None) -> BenchmarkSuiteReport:
        path = fixture_path or self.config.resolve_fixture_path("benchmarks")
        return run_benchmark_suite(path, tolerances=self.config.numerical_tolerances)

    # ---- Fixture loaders ----

    def load_option_chain_fixture(
        self, path: Optional[Path] = None
    ) -> Tuple[datetime, List[Tuple[ContractSpec, MarketDataSnapshot]]]:
        fx_path = path or self.config.resolve_fixture_path("option_chain")
        raw = json.loads(fx_path.read_text(encoding="utf-8"))
        provenance = parse_provenance(raw["provenance"])
        val_time = parse_utc_timestamp(raw["valuation_time"], "valuation_time")
        entries: List[Tuple[ContractSpec, MarketDataSnapshot]] = []
        for item in raw["contracts"]:
            contract = parse_contract(item["contract"])
            market = parse_market_snapshot(item["market"], default_provenance=provenance)
            entries.append((contract, market))
        return val_time, entries

    def load_vol_surface_fixture(
        self, path: Optional[Path] = None, key: str = "clean_surface"
    ) -> VolatilitySurface:
        fx_path = path or self.config.resolve_fixture_path("vol_surface")
        raw = json.loads(fx_path.read_text(encoding="utf-8"))
        provenance = parse_provenance(raw["provenance"])
        surf_data = raw[key]
        slices = [
            VolatilitySlice(
                expiry_years=float(s["expiry_years"]),
                strikes=tuple(float(k) for k in s["strikes"]),
                implied_vols=tuple(float(v) for v in s["implied_vols"]),
                risk_free_rate=float(s["risk_free_rate"]),
                dividend_yield=float(s.get("dividend_yield", 0.0)),
            )
            for s in surf_data["slices"]
        ]
        return VolatilitySurface(
            underlying=str(surf_data["underlying"]),
            spot=float(surf_data["spot"]),
            model=PricingModel(str(surf_data["model"])),
            slices=slices,
            provenance=provenance,
        )

    def load_portfolio_fixture(
        self, path: Optional[Path] = None
    ) -> Tuple[datetime, List[PortfolioPosition]]:
        fx_path = path or self.config.resolve_fixture_path("portfolio")
        raw = json.loads(fx_path.read_text(encoding="utf-8"))
        provenance = parse_provenance(raw["provenance"])
        val_time = parse_utc_timestamp(raw["valuation_time"], "valuation_time")
        positions: List[PortfolioPosition] = []
        for item in raw["positions"]:
            contract = parse_contract(item["contract"])
            market = parse_market_snapshot(item["market"], default_provenance=provenance)
            positions.append(
                PortfolioPosition(
                    position_id=str(item["position_id"]),
                    contract=contract,
                    market=market,
                    quantity=Decimal(str(item["quantity"])),
                    book=str(item.get("book", "UK_EU_INDEX_VOL")),
                )
            )
        return val_time, positions
