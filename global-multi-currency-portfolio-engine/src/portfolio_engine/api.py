"""Optional FastAPI transport layer cleanly separated from portfolio domain logic."""

from __future__ import annotations

from typing import Any, Dict, Optional

from portfolio_engine.engine import PortfolioEngine
from portfolio_engine.errors import PortfolioEngineError
from portfolio_engine.models import event_from_dict
from portfolio_engine.money import parse_utc_timestamp
from portfolio_engine.reconciliation import run_daily_reconciliation
from portfolio_engine.reporting import render_dashboard_html


def create_app(engine: PortfolioEngine, default_as_of: str = "2026-01-09T17:00:00Z") -> Any:
    """Build a FastAPI application wired to an existing PortfolioEngine instance."""
    try:
        from fastapi import FastAPI, HTTPException, Query
        from fastapi.responses import HTMLResponse
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise ImportError(
            "FastAPI is not installed. Install with: pip install -e '.[api]'"
        ) from exc

    app = FastAPI(
        title="Global Multi-Currency Portfolio Engine",
        version=engine.config.config_version,
        description="Read-only/offline-simulation GBP-base multi-currency accounting API.",
    )

    @app.get("/health")
    def health() -> Dict[str, Any]:
        return {
            "status": "ok",
            "portfolio_id": engine.config.portfolio_id,
            "base_currency": engine.config.base_currency,
            "cost_basis_method": engine.config.cost_basis_method,
            "mode": engine.config.mode,
            "event_count": len(engine.events),
        }

    @app.get("/nav")
    def get_nav(as_of: str = Query(default=default_as_of)) -> Dict[str, Any]:
        try:
            snap = engine.value_portfolio(parse_utc_timestamp(as_of))
            return snap.to_dict()
        except PortfolioEngineError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/attribution")
    def get_attribution(
        end_as_of: str = Query(default=default_as_of),
        start_as_of: Optional[str] = Query(default=None),
    ) -> Dict[str, Any]:
        try:
            start_dt = parse_utc_timestamp(start_as_of) if start_as_of else None
            end_dt = parse_utc_timestamp(end_as_of)
            report = engine.attribute_pnl(start_dt, end_dt)
            return report.to_dict()
        except PortfolioEngineError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/reconciliation")
    def get_reconciliation(
        as_of: str = Query(default=default_as_of),
        previous_as_of: Optional[str] = Query(default=None),
    ) -> Dict[str, Any]:
        try:
            prev_dt = parse_utc_timestamp(previous_as_of) if previous_as_of else None
            report, _, _ = run_daily_reconciliation(
                engine, parse_utc_timestamp(as_of), previous_as_of=prev_dt
            )
            return report.to_dict()
        except PortfolioEngineError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/events")
    def post_event(payload: Dict[str, Any]) -> Dict[str, Any]:
        try:
            evt = event_from_dict(payload)
            entries = engine.apply_event(evt)
            return {
                "event_id": evt.event_id,
                "entry_ids": [e.entry_id for e in entries],
            }
        except PortfolioEngineError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/dashboard", response_class=HTMLResponse)
    def get_dashboard(as_of: str = Query(default=default_as_of)) -> str:
        cutoff = parse_utc_timestamp(as_of)
        recon, snap, attr = run_daily_reconciliation(engine, cutoff)
        return render_dashboard_html([snap], [attr], attr, recon)

    return app
