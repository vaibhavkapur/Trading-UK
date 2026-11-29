"""Transport-agnostic request handlers powering both stdlib HTTP and optional FastAPI."""

from __future__ import annotations

from dataclasses import asdict
from datetime import date, datetime
from decimal import Decimal
import json
from typing import Any, Dict, Optional, Tuple

from gilt_analytics.errors import (
    ConvergenceError,
    CurveBootstrapError,
    GiltAnalyticsError,
    StaleDataError,
    UnsupportedInstrumentError,
    ValidationError,
)
from gilt_analytics.models import PortfolioPosition
from gilt_analytics.portfolio.scenarios import ScenarioSpec
from gilt_analytics.service import GiltAnalyticsService, _json_default


def _clean_json(obj: Any) -> Any:
    return json.loads(json.dumps(obj, default=_json_default))


def _error_status(exc: Exception) -> int:
    if isinstance(exc, UnsupportedInstrumentError):
        return 422
    if isinstance(exc, ValidationError):
        return 400
    if isinstance(exc, StaleDataError):
        return 409
    if isinstance(exc, (ConvergenceError, CurveBootstrapError)):
        return 422
    return 500


class GiltAPIHandlers:
    """Pure Python JSON handlers returning (http_status, response_dict)."""

    def __init__(self, service: Optional[GiltAnalyticsService] = None) -> None:
        self.service = service if service is not None else GiltAnalyticsService()

    def health(self) -> Tuple[int, Dict[str, Any]]:
        return 200, {
            "status": "ok",
            "mode": self.service.config.mode,
            "config_version": self.service.config.config_version,
            "currency": self.service.config.currency,
            "gilt_count": len(self.service.list_gilts()),
            "curve_id": self.service.boe_curve.curve_id,
        }

    def list_gilts(self, include_unsupported: bool = False) -> Tuple[int, Dict[str, Any]]:
        gilts = self.service.list_gilts(include_unsupported=include_unsupported)
        return 200, {
            "provenance": asdict(self.service.gilt_provenance),
            "gilts": [_clean_json(asdict(g)) for g in gilts],
        }

    def price_gilt(self, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        try:
            isin = str(body["isin"])
            td = date.fromisoformat(str(body["trade_date"])) if body.get("trade_date") else None
            clean_px = Decimal(str(body["clean_price"])) if body.get("clean_price") is not None else None
            ytm = float(body["ytm"]) if body.get("ytm") is not None else None
            corr_id = str(body["correlation_id"]) if body.get("correlation_id") else None
            now_utc = (
                datetime.fromisoformat(str(body["reference_time_utc"]).replace("Z", "+00:00"))
                if body.get("reference_time_utc")
                else None
            )
            _, audit = self.service.price_gilt(
                isin=isin,
                trade_date=td,
                clean_price=clean_px,
                ytm=ytm,
                correlation_id=corr_id,
                now_utc=now_utc,
            )
            return 200, _clean_json(asdict(audit))
        except KeyError as exc:
            return 400, {"error": f"Missing required field: {exc}", "error_type": "ValidationError"}
        except GiltAnalyticsError as exc:
            return _error_status(exc), {"error": str(exc), "error_type": type(exc).__name__}
        except (ValueError, ArithmeticError) as exc:
            return 400, {"error": str(exc), "error_type": "ValidationError"}

    def get_curve(self, source: str = "boe", interpolation: Optional[str] = None) -> Tuple[int, Dict[str, Any]]:
        try:
            interp = interpolation or self.service.config.curve.default_interpolation
            if source == "bootstrap":
                curve, audit = self.service.build_bootstrapped_curve(interpolation=interp)
                return 200, _clean_json(asdict(audit))
            if source == "boe":
                from gilt_analytics.curve.yield_curve import GBPYieldCurve

                curve = GBPYieldCurve.from_boe_fixture(
                    self.service.config.resolve_fixture("boe_yield_curve"),
                    interpolation=interp,
                )
                return 200, _clean_json(
                    {
                        "curve_id": curve.curve_id,
                        "valuation_date": curve.valuation_date.isoformat(),
                        "interpolation": curve.interpolation,
                        "provenance": asdict(curve.provenance) if curve.provenance else None,
                        "pillars": [
                            {
                                "tenor_label": p.tenor_label,
                                "maturity_years": p.maturity_years,
                                "zero_rate": p.zero_rate,
                                "discount_factor": curve.discount_factor(p.maturity_years),
                                "par_yield": curve.par_yield(p.maturity_years),
                            }
                            for p in curve.pillars
                        ],
                    }
                )
            return 400, {"error": f"Unknown curve source '{source}'; use 'boe' or 'bootstrap'."}
        except GiltAnalyticsError as exc:
            return _error_status(exc), {"error": str(exc), "error_type": type(exc).__name__}

    def run_scenarios(self, body: Optional[Dict[str, Any]] = None) -> Tuple[int, Dict[str, Any]]:
        try:
            req = body or {}
            td = date.fromisoformat(str(req["trade_date"])) if req.get("trade_date") else None
            positions = (
                [PortfolioPosition.from_dict(p) for p in req["positions"]]
                if req.get("positions")
                else None
            )
            custom_scenarios = None
            if req.get("scenarios"):
                custom_scenarios = [
                    ScenarioSpec(
                        name=str(s["name"]),
                        description=str(s.get("description", s["name"])),
                        parallel_bps=float(s["parallel_bps"]) if s.get("parallel_bps") is not None else None,
                        pillar_shifts_bps=(
                            {float(k): float(v) for k, v in s["pillar_shifts_bps"].items()}
                            if s.get("pillar_shifts_bps") is not None
                            else None
                        ),
                    )
                    for s in req["scenarios"]
                ]
            corr_id = str(req["correlation_id"]) if req.get("correlation_id") else None
            _, _, audit = self.service.run_portfolio_and_scenarios(
                trade_date=td,
                positions=positions,
                scenarios=custom_scenarios,
                correlation_id=corr_id,
            )
            return 200, _clean_json(asdict(audit))
        except GiltAnalyticsError as exc:
            return _error_status(exc), {"error": str(exc), "error_type": type(exc).__name__}
        except (KeyError, ValueError) as exc:
            return 400, {"error": str(exc), "error_type": "ValidationError"}
