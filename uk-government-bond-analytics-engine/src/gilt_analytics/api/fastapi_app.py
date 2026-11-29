"""Optional FastAPI application exposing the transport-agnostic GiltAPIHandlers."""

from __future__ import annotations

from typing import Any, Dict, Optional

from gilt_analytics.api.handlers import GiltAPIHandlers


def create_fastapi_app(handlers: Optional[GiltAPIHandlers] = None) -> Any:
    """Build a FastAPI app if optional dependency 'fastapi' is installed."""
    try:
        from fastapi import FastAPI
        from fastapi.responses import JSONResponse
    except ImportError as exc:
        raise RuntimeError(
            "FastAPI is not installed. Install optional extra '.[api]' or use the built-in stdlib HTTP server."
        ) from exc

    api = handlers if handlers is not None else GiltAPIHandlers()
    app = FastAPI(
        title="UK Government Bond Analytics Engine",
        version="0.1.0",
        description="Offline conventional UK gilt pricing, GBP yield curve, and scenario risk API.",
    )

    @app.get("/health")
    def health() -> JSONResponse:
        status, data = api.health()
        return JSONResponse(status_code=status, content=data)

    @app.get("/gilts")
    def list_gilts(include_unsupported: bool = False) -> JSONResponse:
        status, data = api.list_gilts(include_unsupported=include_unsupported)
        return JSONResponse(status_code=status, content=data)

    @app.get("/curve")
    def get_curve(source: str = "boe", interpolation: Optional[str] = None) -> JSONResponse:
        status, data = api.get_curve(source=source, interpolation=interpolation)
        return JSONResponse(status_code=status, content=data)

    @app.post("/price")
    def price_gilt(body: Dict[str, Any]) -> JSONResponse:
        status, data = api.price_gilt(body)
        return JSONResponse(status_code=status, content=data)

    @app.post("/scenarios")
    def run_scenarios(body: Optional[Dict[str, Any]] = None) -> JSONResponse:
        status, data = api.run_scenarios(body)
        return JSONResponse(status_code=status, content=data)

    return app
