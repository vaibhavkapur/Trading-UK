"""Optional FastAPI HTTP API surface over Trading212EngineService.

Core package imports cleanly without FastAPI installed; install the optional `[api]`
extra (`pip install -e ".[api]"`) to serve the ASGI app via uvicorn.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from t212_engine.errors import (
    BrokerAPIError,
    RateLimitExceededError,
    T212EngineError,
    UnsupportedCapabilityError,
    ValidationError,
)
from t212_engine.service import Trading212EngineService

try:
    from fastapi import FastAPI, HTTPException  # type: ignore[import-not-found]
    from pydantic import BaseModel  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - optional dependency
    FastAPI = None  # type: ignore[assignment]
    HTTPException = None  # type: ignore[assignment]
    BaseModel = None  # type: ignore[assignment]


class ApiRouterFacade:
    """Framework-agnostic handler layer mapping REST-style calls to Trading212EngineService."""

    def __init__(self, service: Trading212EngineService) -> None:
        self.service = service

    def health(self) -> Dict[str, Any]:
        return self.service.health()

    def capabilities(self) -> Dict[str, Any]:
        return self.service.get_capabilities()

    def instruments(self) -> Dict[str, Any]:
        items = self.service.list_instruments()
        return {"count": len(items), "instruments": items}

    def portfolio(self) -> Dict[str, Any]:
        return self.service.get_portfolio_summary().to_dict()

    def reconcile_cash(self) -> Dict[str, Any]:
        return self.service.reconcile_cash().to_dict()

    def history(self) -> Dict[str, Any]:
        return self.service.get_trade_history().to_dict()

    def orders(self) -> Dict[str, Any]:
        active = [o.to_dict() for o in self.service.client.get_orders()]
        journal = [j.to_dict() for j in self.service.journal.list_orders()]
        return {"active_orders": active, "journal_records": journal}

    def create_order(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        res = self.service.submit_order(
            ticker=str(payload["ticker"]),
            side=str(payload["side"]),
            order_type=str(payload["order_type"]),
            quantity=payload["quantity"],
            limit_price=payload.get("limit_price"),
            stop_price=payload.get("stop_price"),
            time_validity=str(payload.get("time_validity", "DAY")),
            extended_hours=bool(payload.get("extended_hours", False)),
            account_type=str(payload.get("account_type", "INVEST_DEMO")),
            correlation_id=payload.get("correlation_id"),
        )
        return res.to_dict()

    def delete_order(self, order_id: int, *, correlation_id: Optional[str] = None) -> Dict[str, Any]:
        return self.service.cancel_order(order_id, correlation_id=correlation_id).to_dict()

    def audit_events(self, *, correlation_id: Optional[str] = None) -> Dict[str, Any]:
        events = [e.to_dict() for e in self.service.journal.list_audit_events(correlation_id=correlation_id)]
        return {"count": len(events), "events": events}


def create_fastapi_app(service: Optional[Trading212EngineService] = None) -> Any:
    """Create a FastAPI ASGI application when FastAPI is installed."""
    if FastAPI is None:  # pragma: no cover - optional dependency
        raise RuntimeError(
            "FastAPI is not installed. Install optional dependencies with: pip install -e '.[api]'"
        )
    if service is None:  # pragma: no cover
        default_cfg = Path(__file__).resolve().parents[2] / "configs" / "default.json"
        service = Trading212EngineService.from_config_file(default_cfg)

    facade = ApiRouterFacade(service)
    app = FastAPI(
        title="Trading 212 Demo Trading Engine",
        version="0.1.0",
        description="Demo-only retail equity/ETF order, polling, and reconciliation service.",
    )

    class OrderCreatePayload(BaseModel):  # type: ignore[misc,valid-type]
        ticker: str
        side: str
        order_type: str
        quantity: str
        limit_price: Optional[str] = None
        stop_price: Optional[str] = None
        time_validity: str = "DAY"
        extended_hours: bool = False
        account_type: str = "INVEST_DEMO"
        correlation_id: Optional[str] = None

    def _run(fn: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except (ValidationError, UnsupportedCapabilityError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except RateLimitExceededError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc
        except BrokerAPIError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        except T212EngineError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.get("/health")
    def get_health() -> Dict[str, Any]:
        return _run(facade.health)

    @app.get("/capabilities")
    def get_capabilities() -> Dict[str, Any]:
        return _run(facade.capabilities)

    @app.get("/instruments")
    def get_instruments() -> Dict[str, Any]:
        return _run(facade.instruments)

    @app.get("/portfolio")
    def get_portfolio() -> Dict[str, Any]:
        return _run(facade.portfolio)

    @app.get("/reconcile/cash")
    def get_reconcile_cash() -> Dict[str, Any]:
        return _run(facade.reconcile_cash)

    @app.get("/history")
    def get_history() -> Dict[str, Any]:
        return _run(facade.history)

    @app.get("/orders")
    def get_orders() -> Dict[str, Any]:
        return _run(facade.orders)

    @app.post("/orders")
    def post_order(body: OrderCreatePayload) -> Dict[str, Any]:
        return _run(facade.create_order, body.model_dump())

    @app.delete("/orders/{order_id}")
    def cancel_order(order_id: int) -> Dict[str, Any]:
        return _run(facade.delete_order, order_id)

    @app.get("/audit")
    def get_audit(correlation_id: Optional[str] = None) -> Dict[str, Any]:
        return _run(facade.audit_events, correlation_id=correlation_id)

    return app
