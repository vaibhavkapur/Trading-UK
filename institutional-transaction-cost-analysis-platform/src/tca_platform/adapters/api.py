"""Optional FastAPI HTTP transport adapter exposing TCA runs and analysis endpoints."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from ..application.service import TCAPipelineService
from ..domain.config import TCAConfig
from .analytics_backends import backend_capabilities
from .sqlite_store import SQLiteTCAStore

try:
    from fastapi import FastAPI, HTTPException  # type: ignore
except ImportError:
    FastAPI = None
    HTTPException = None


def create_app(
    *,
    config_path: Optional[Path] = None,
    db_path: Optional[Path] = None,
) -> Any:
    """Create a FastAPI application wired to TCAPipelineService (requires optional 'api' extra)."""
    if FastAPI is None:
        raise RuntimeError(
            "Optional dependency 'fastapi' is not installed. Install with: pip install -e '.[api]'"
        )

    config = TCAConfig.from_json_file(config_path) if config_path and config_path.exists() else TCAConfig()
    store = SQLiteTCAStore(db_path or Path("artifacts/tca_store.sqlite3"))
    service = TCAPipelineService(config=config, store=store)

    app = FastAPI(
        title="Institutional Transaction Cost Analysis Platform",
        version="0.1.0",
        description="Read-only / offline simulation institutional TCA API.",
    )

    @app.get("/health")
    def health() -> Dict[str, Any]:
        return {
            "status": "ok",
            "config_version": config.config_version,
            "config_fingerprint": config.fingerprint(),
            "backends": backend_capabilities(),
        }

    @app.get("/runs")
    def list_runs() -> Dict[str, Any]:
        return {"runs": store.list_runs()}

    @app.get("/runs/{run_id}")
    def get_run(run_id: str) -> Dict[str, Any]:
        found = store.get_run_summary(run_id)
        if found is None:
            raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
        return found

    @app.post("/analyze")
    def analyze_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
        report = service.run_from_payload(payload)
        return report.to_dict()

    return app
