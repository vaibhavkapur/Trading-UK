"""Transport-agnostic JSON request handlers shared by FastAPI and stdlib HTTP server."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from options_engine.models import (
    PortfolioPosition,
    PricingModel,
    PricingRequest,
)
from options_engine.service import (
    PricingService,
    parse_contract,
    parse_market_snapshot,
    parse_provenance,
)
from options_engine.surface.vol_surface import VolatilitySlice, VolatilitySurface
from options_engine.validation import (
    ImpliedVolConvergenceError,
    ModelMismatchError,
    NoArbitrageViolationError,
    OptionsEngineError,
    StaleMarketDataError,
    UnsupportedExerciseStyleError,
    ValidationError,
    parse_utc_timestamp,
)

ERROR_STATUS_MAP = {
    UnsupportedExerciseStyleError: 422,
    ModelMismatchError: 422,
    ValidationError: 422,
    NoArbitrageViolationError: 422,
    ImpliedVolConvergenceError: 422,
    StaleMarketDataError: 409,
    OptionsEngineError: 400,
}


def _status_for_exception(exc: Exception) -> int:
    for exc_type, code in ERROR_STATUS_MAP.items():
        if isinstance(exc, exc_type):
            return code
    return 500


class ApiRouter:
    """Clean JSON route dispatcher delegating all calculations to PricingService."""

    def __init__(self, service: Optional[PricingService] = None) -> None:
        self.service = service or PricingService()

    def dispatch(
        self,
        method: str,
        path: str,
        body: Optional[Dict[str, Any]] = None,
        correlation_id: Optional[str] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        payload = body or {}
        corr_id = correlation_id or payload.get("correlation_id")

        try:
            if method == "GET" and path == "/health":
                return 200, {
                    "status": "ok",
                    "mode": self.service.config.mode,
                    "config_version": self.service.config.config_version,
                    "timestamp_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                }

            if method == "GET" and path == "/v1/audit":
                return 200, {
                    "count": len(self.service.audit_log),
                    "records": [r.to_dict() for r in self.service.audit_log[-50:]],
                }

            if method == "POST" and path == "/v1/price":
                return 200, self._handle_price(payload, corr_id)

            if method == "POST" and path == "/v1/implied-volatility":
                return 200, self._handle_iv(payload, corr_id)

            if method == "POST" and path == "/v1/surface/diagnostics":
                return 200, self._handle_surface_diagnostics(payload, corr_id)

            if method == "POST" and path == "/v1/portfolio/evaluate":
                return 200, self._handle_portfolio(payload, corr_id)

            if method == "POST" and path == "/v1/portfolio/scenarios":
                return 200, self._handle_scenarios(payload, corr_id)

            return 404, {"error_code": "NOT_FOUND", "message": f"Unknown route {method} {path}"}

        except KeyError as exc:
            return 422, {
                "error_code": "MISSING_FIELD",
                "message": f"Missing required field: {exc}",
                "correlation_id": corr_id,
            }
        except (ValueError, TypeError) as exc:
            return 422, {
                "error_code": "INVALID_INPUT",
                "message": str(exc),
                "correlation_id": corr_id,
            }
        except OptionsEngineError as exc:
            return _status_for_exception(exc), {
                "error_code": exc.error_code,
                "message": str(exc),
                "correlation_id": corr_id,
            }

    def _handle_price(self, payload: Dict[str, Any], corr_id: Optional[str]) -> Dict[str, Any]:
        contract = parse_contract(payload["contract"])
        market = parse_market_snapshot(payload["market"])
        val_time = (
            parse_utc_timestamp(payload["valuation_time"], "valuation_time")
            if payload.get("valuation_time")
            else None
        )
        model_override = PricingModel(payload["model_override"]) if payload.get("model_override") else None
        req = PricingRequest(
            contract=contract,
            market=market,
            valuation_time=val_time,
            model_override=model_override,
            correlation_id=corr_id,
        )
        return self.service.price(req).to_dict()

    def _handle_iv(self, payload: Dict[str, Any], corr_id: Optional[str]) -> Dict[str, Any]:
        contract = parse_contract(payload["contract"])
        market = parse_market_snapshot(payload["market"])
        market_price = float(payload["market_price"])
        val_time = (
            parse_utc_timestamp(payload["valuation_time"], "valuation_time")
            if payload.get("valuation_time")
            else None
        )
        model_override = PricingModel(payload["model_override"]) if payload.get("model_override") else None
        return self.service.implied_volatility(
            contract=contract,
            market=market,
            market_price=market_price,
            valuation_time=val_time,
            model_override=model_override,
            correlation_id=corr_id,
        ).to_dict()

    def _handle_surface_diagnostics(self, payload: Dict[str, Any], corr_id: Optional[str]) -> Dict[str, Any]:
        prov = parse_provenance(payload["provenance"]) if payload.get("provenance") else None
        slices = [
            VolatilitySlice(
                expiry_years=float(s["expiry_years"]),
                strikes=tuple(float(k) for k in s["strikes"]),
                implied_vols=tuple(float(v) for v in s["implied_vols"]),
                risk_free_rate=float(s["risk_free_rate"]),
                dividend_yield=float(s.get("dividend_yield", 0.0)),
            )
            for s in payload["slices"]
        ]
        surface = VolatilitySurface(
            underlying=str(payload["underlying"]),
            spot=float(payload["spot"]),
            model=PricingModel(str(payload.get("model", "BSM")).upper()),
            slices=slices,
            provenance=prov,
        )
        diag = self.service.diagnose_surface(surface, correlation_id=corr_id).to_dict()
        if payload.get("query"):
            q = payload["query"]
            diag["interpolated_query"] = surface.implied_volatility(
                strike=float(q["strike"]),
                expiry_years=float(q["expiry_years"]),
            ).to_dict()
        return diag

    def _parse_positions(self, payload: Dict[str, Any]) -> Tuple[datetime, List[PortfolioPosition]]:
        val_time = parse_utc_timestamp(payload["valuation_time"], "valuation_time")
        default_prov = parse_provenance(payload["provenance"]) if payload.get("provenance") else None
        positions: List[PortfolioPosition] = []
        for item in payload["positions"]:
            positions.append(
                PortfolioPosition(
                    position_id=str(item["position_id"]),
                    contract=parse_contract(item["contract"]),
                    market=parse_market_snapshot(item["market"], default_provenance=default_prov),
                    quantity=Decimal(str(item["quantity"])),
                    book=str(item.get("book", "UK_EU_INDEX_VOL")),
                )
            )
        return val_time, positions

    def _handle_portfolio(self, payload: Dict[str, Any], corr_id: Optional[str]) -> Dict[str, Any]:
        val_time, positions = self._parse_positions(payload)
        return self.service.evaluate_portfolio(positions, val_time, correlation_id=corr_id).to_dict()

    def _handle_scenarios(self, payload: Dict[str, Any], corr_id: Optional[str]) -> Dict[str, Any]:
        val_time, positions = self._parse_positions(payload)
        spot_shocks = [float(x) for x in payload.get("spot_shocks_pct", [-0.10, -0.05, 0.0, 0.05, 0.10])]
        vol_shocks = [float(x) for x in payload.get("vol_shocks_abs", [-0.03, 0.0, 0.03])]
        horizon_days = int(payload.get("horizon_days", 0))
        return self.service.run_scenarios(
            positions=positions,
            valuation_time=val_time,
            spot_shocks_pct=spot_shocks,
            vol_shocks_abs=vol_shocks,
            horizon_days=horizon_days,
            correlation_id=corr_id,
        ).to_dict()


def handle_request(
    router: ApiRouter,
    method: str,
    path: str,
    body: Optional[Dict[str, Any]] = None,
    correlation_id: Optional[str] = None,
) -> Tuple[int, Dict[str, Any]]:
    return router.dispatch(method=method, path=path, body=body, correlation_id=correlation_id)
