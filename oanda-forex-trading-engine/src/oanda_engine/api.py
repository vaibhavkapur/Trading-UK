"""Optional FastAPI HTTP service wrapping OandaTradingEngine (practice-only)."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Optional

from oanda_engine.engine import OandaTradingEngine
from oanda_engine.models import OrderIntent
from oanda_engine.types import OrderType, TimeInForce, format_rfc3339


def create_app(engine: OandaTradingEngine) -> Any:
    """Create a FastAPI application bound to an OandaTradingEngine instance.

    Requires the optional `api` extra (`pip install -e .[api]`).
    """
    try:
        from fastapi import FastAPI, HTTPException  # type: ignore
        from pydantic import BaseModel  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "FastAPI is not installed. Install optional dependencies via `pip install -e '.[api]'`."
        ) from exc

    app = FastAPI(
        title="OANDA Forex Trading Engine (Practice Only)",
        version=engine.config.config_version,
        description="Practice-only FX order and portfolio engine with transaction stream reconciliation.",
    )

    class OrderRequest(BaseModel):
        instrument: str
        units: str
        order_type: str = "MARKET"
        time_in_force: str = "FOK"
        client_order_id: Optional[str] = None
        correlation_id: str = ""
        price_bound: Optional[str] = None
        close_trade_id: Optional[str] = None
        comment: str = ""

    @app.get("/health")
    async def health() -> dict[str, Any]:
        snap = engine.streams.health_snapshot()
        return {
            "status": "ok",
            "environment": engine.config.environment,
            "transport": engine.config.transport,
            "pricing_stream": snap.pricing_state.value,
            "transaction_stream": snap.transaction_state.value,
            "last_transaction_id": snap.last_transaction_id,
            "needs_reconciliation": snap.needs_reconciliation,
        }

    @app.get("/instruments")
    async def list_instruments() -> dict[str, Any]:
        return {
            "instruments": [
                {
                    "name": i.name,
                    "display_name": i.display_name,
                    "pip_location": i.pip_location,
                    "pip_size": str(i.pip_size),
                    "display_precision": i.display_precision,
                    "margin_rate": str(i.margin_rate),
                }
                for i in engine.catalog.list_instruments()
            ]
        }

    @app.get("/exposure")
    async def get_exposure() -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        exp = engine.exposure_report(now=now)
        return {
            "as_of": format_rfc3339(exp.as_of),
            "home_currency": exp.home_currency,
            "account_mode": exp.account_mode.value,
            "balance": str(exp.balance),
            "nav": str(exp.nav),
            "margin_used": str(exp.margin_used),
            "margin_available": str(exp.margin_available),
            "margin_utilization_pct": str(exp.margin_utilization_pct),
            "total_gross_exposure_home": str(exp.total_gross_exposure_home),
            "currency_exposures_home": {k: str(v) for k, v in exp.currency_exposures_home.items()},
        }

    @app.get("/pnl")
    async def get_pnl() -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        pnl = engine.pnl_attribution(now=now)
        return {
            "as_of": format_rfc3339(pnl.as_of),
            "home_currency": pnl.home_currency,
            "realised_trade_pnl": str(pnl.realised_trade_pnl),
            "unrealised_pnl": str(pnl.unrealised_pnl),
            "financing_pnl": str(pnl.financing_pnl),
            "commission": str(pnl.commission),
            "net_total_pnl": str(pnl.net_total_pnl),
        }

    @app.post("/orders")
    async def post_order(req: OrderRequest) -> dict[str, Any]:
        try:
            intent = OrderIntent(
                instrument=req.instrument,
                units=Decimal(req.units),
                order_type=OrderType(req.order_type.upper()),
                time_in_force=TimeInForce(req.time_in_force.upper()),
                correlation_id=req.correlation_id,
                client_order_id=req.client_order_id,
                price_bound=Decimal(req.price_bound) if req.price_bound else None,
                close_trade_id=req.close_trade_id,
                comment=req.comment,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        result = await engine.submit_order(intent, now=datetime.now(timezone.utc))
        return {
            "status": result.status.value,
            "correlation_id": result.correlation_id,
            "transaction_id": result.transaction_id,
            "filled_units": str(result.filled_units),
            "fill_price": str(result.fill_price) if result.fill_price is not None else None,
            "realised_pl_home": str(result.realised_pl_home),
            "rejection_code": result.rejection_code,
            "rejection_reason": result.rejection_reason,
        }

    @app.post("/reconcile")
    async def post_reconcile() -> dict[str, Any]:
        rep = await engine.reconcile_and_recover(now=datetime.now(timezone.utc))
        return {
            "in_sync": rep.in_sync,
            "previous_transaction_id": rep.previous_transaction_id,
            "new_transaction_id": rep.new_transaction_id,
            "applied_count": rep.applied_count,
            "snapshot_balance": str(rep.snapshot_balance),
            "ledger_balance": str(rep.ledger_balance),
            "discrepancies": list(rep.discrepancies),
        }

    @app.get("/audit")
    async def get_audit() -> dict[str, Any]:
        return {"events": [r.to_dict() for r in engine.audit.list_records()]}

    return app
