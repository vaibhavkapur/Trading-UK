"""Optional FastAPI application exposing ComplianceApiRouter with OpenAPI documentation."""

from __future__ import annotations

from typing import Any, Dict, Optional

from compliance_agent.api.handlers import ComplianceApiRouter
from compliance_agent.services.compliance_service import ComplianceService


def create_fastapi_app(service: ComplianceService) -> Any:
    """Build a FastAPI app when `fastapi` is installed (`pip install .[api]`)."""
    try:
        from fastapi import FastAPI, HTTPException, Request  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "FastAPI is not installed. Install optional extra `[api]` or run the "
            "built-in zero-dependency stdlib HTTP server via `python3 scripts/run_demo.py --serve`."
        ) from exc

    router = ComplianceApiRouter(service)
    app = FastAPI(
        title="AI Trading Compliance Agent",
        version="0.1.0",
        description=(
            "Offline-first internal trading compliance review prototype mapping deterministic "
            "controls to selected FCA algorithmic-control themes. Not legal certification."
        ),
    )

    def _unwrap(status: int, payload: Dict[str, Any]) -> Dict[str, Any]:
        if status >= 400:
            raise HTTPException(status_code=status, detail=payload.get("error", payload))
        return payload

    @app.get("/health")
    def health() -> Dict[str, Any]:
        return _unwrap(*router.dispatch("GET", "/health"))

    @app.get("/v1/policies")
    def policies() -> Dict[str, Any]:
        return _unwrap(*router.dispatch("GET", "/v1/policies"))

    @app.post("/v1/evaluate")
    async def evaluate(request: Request) -> Dict[str, Any]:
        body = await request.json()
        return _unwrap(*router.dispatch("POST", "/v1/evaluate", body=body))

    @app.get("/v1/queue")
    def queue(status: Optional[str] = None) -> Dict[str, Any]:
        q = {"status": status} if status else {}
        return _unwrap(*router.dispatch("GET", "/v1/queue", query=q))

    @app.get("/v1/cases/{case_id}")
    def case_detail(case_id: str) -> Dict[str, Any]:
        return _unwrap(*router.dispatch("GET", f"/v1/cases/{case_id}"))

    @app.post("/v1/cases/{case_id}/review")
    async def review_case(case_id: str, request: Request) -> Dict[str, Any]:
        body = await request.json()
        return _unwrap(*router.dispatch("POST", f"/v1/cases/{case_id}/review", body=body))

    @app.get("/v1/kill-switch")
    def get_kill_switches() -> Dict[str, Any]:
        return _unwrap(*router.dispatch("GET", "/v1/kill-switch"))

    @app.post("/v1/kill-switch")
    async def set_kill_switch(request: Request) -> Dict[str, Any]:
        body = await request.json()
        return _unwrap(*router.dispatch("POST", "/v1/kill-switch", body=body))

    @app.get("/v1/audit")
    def audit(case_id: Optional[str] = None, correlation_id: Optional[str] = None) -> Dict[str, Any]:
        q = {}
        if case_id:
            q["case_id"] = case_id
        if correlation_id:
            q["correlation_id"] = correlation_id
        return _unwrap(*router.dispatch("GET", "/v1/audit", query=q))

    return app
