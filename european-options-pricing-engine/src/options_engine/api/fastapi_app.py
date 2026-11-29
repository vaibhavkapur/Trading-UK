"""Optional FastAPI application factory wrapping ApiRouter.

Install API extras with: `pip install -e ".[api]"`
Run with: `uvicorn options_engine.api.fastapi_app:create_fastapi_app --factory --host 127.0.0.1 --port 8000`
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from options_engine.api.handlers import ApiRouter
from options_engine.service import PricingService


def create_fastapi_app(service: Optional[PricingService] = None):
    """Create a FastAPI app exposing all European options pricing endpoints."""
    try:
        from fastapi import FastAPI, Header, Request  # type: ignore
        from fastapi.responses import JSONResponse  # type: ignore
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise ImportError(
            "FastAPI is not installed. Install optional API dependencies with "
            '`pip install -e ".[api]"` or use the built-in stdlib HTTP server.'
        ) from exc

    router = ApiRouter(service=service)
    app = FastAPI(
        title="European Options Pricing Engine",
        version="0.1.0",
        description="Offline-first pricing, IV inversion, volatility surface diagnostics, and scenario API.",
    )

    @app.get("/health")
    async def health(x_correlation_id: Optional[str] = Header(default=None)):
        status, data = router.dispatch("GET", "/health", correlation_id=x_correlation_id)
        return JSONResponse(status_code=status, content=data)

    @app.get("/v1/audit")
    async def audit(x_correlation_id: Optional[str] = Header(default=None)):
        status, data = router.dispatch("GET", "/v1/audit", correlation_id=x_correlation_id)
        return JSONResponse(status_code=status, content=data)

    async def _post_route(path: str, request: Request, x_correlation_id: Optional[str]):
        body: Dict[str, Any] = await request.json()
        status, data = router.dispatch("POST", path, body=body, correlation_id=x_correlation_id)
        return JSONResponse(status_code=status, content=data)

    @app.post("/v1/price")
    async def price_endpoint(request: Request, x_correlation_id: Optional[str] = Header(default=None)):
        return await _post_route("/v1/price", request, x_correlation_id)

    @app.post("/v1/implied-volatility")
    async def iv_endpoint(request: Request, x_correlation_id: Optional[str] = Header(default=None)):
        return await _post_route("/v1/implied-volatility", request, x_correlation_id)

    @app.post("/v1/surface/diagnostics")
    async def surface_endpoint(request: Request, x_correlation_id: Optional[str] = Header(default=None)):
        return await _post_route("/v1/surface/diagnostics", request, x_correlation_id)

    @app.post("/v1/portfolio/evaluate")
    async def portfolio_endpoint(request: Request, x_correlation_id: Optional[str] = Header(default=None)):
        return await _post_route("/v1/portfolio/evaluate", request, x_correlation_id)

    @app.post("/v1/portfolio/scenarios")
    async def scenarios_endpoint(request: Request, x_correlation_id: Optional[str] = Header(default=None)):
        return await _post_route("/v1/portfolio/scenarios", request, x_correlation_id)

    return app
