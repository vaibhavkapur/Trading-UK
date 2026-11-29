"""Optional FastAPI HTTP transport adapter (separated from domain logic).

Install optional dependencies with: pip install -e '.[api]'
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from .engine import run_daily_risk
from .report import report_to_dict
from .storage import RiskAuditStore


def create_app(
    config_path: Path,
    positions_path: Path,
    market_path: Path,
    returns_path: Path,
    stress_path: Path,
    db_path: Path,
) -> Any:
    """Create a FastAPI application exposing risk reports and breach acknowledgements."""
    try:
        from fastapi import FastAPI, HTTPException
        from pydantic import BaseModel
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise RuntimeError(
            "FastAPI transport requires optional dependencies: pip install -e '.[api]'"
        ) from exc

    app = FastAPI(
        title="Hedge Fund Portfolio Risk Management API",
        version="0.1.0",
        description="Read-only / offline-first risk reporting and breach acknowledgement API.",
    )
    store = RiskAuditStore(db_path)

    class BreachAckRequest(BaseModel):
        acknowledged_by: str
        rationale: str
        action_plan: str

    @app.get("/health")
    def health() -> Dict[str, str]:
        return {"status": "ok", "mode": "offline_simulation"}

    @app.post("/v1/risk-reports/run")
    def run_report(correlation_id: Optional[str] = None) -> Dict[str, Any]:
        report = run_daily_risk(
            config_path=config_path,
            positions_path=positions_path,
            market_path=market_path,
            returns_path=returns_path,
            stress_path=stress_path,
            correlation_id=correlation_id,
        )
        store.save_report(report)
        return report_to_dict(report)

    @app.get("/v1/risk-reports")
    def list_reports(limit: int = 20) -> Dict[str, Any]:
        return {"reports": store.list_reports(limit=limit)}

    @app.get("/v1/risk-reports/{correlation_id}")
    def get_report(correlation_id: str) -> Dict[str, Any]:
        payload = store.get_report_json(correlation_id)
        if payload is None:
            raise HTTPException(status_code=404, detail=f"Report {correlation_id} not found")
        return payload

    @app.get("/v1/breaches")
    def list_breaches(status: Optional[str] = None) -> Dict[str, Any]:
        breaches = store.list_breaches(status=status)
        return {"breaches": [b.__dict__ for b in breaches]}

    @app.post("/v1/breaches/{breach_id}/acknowledge")
    def ack_breach(breach_id: str, body: BreachAckRequest) -> Dict[str, Any]:
        try:
            updated = store.record_breach_acknowledgement(
                breach_id=breach_id,
                acknowledged_by=body.acknowledged_by,
                rationale=body.rationale,
                action_plan=body.action_plan,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"breach_id": updated.breach_id, "status": updated.status.value}

    return app
