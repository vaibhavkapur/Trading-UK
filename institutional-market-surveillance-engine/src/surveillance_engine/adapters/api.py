"""Service facade and optional FastAPI adapter for the reviewer queue API.

Domain logic remains decoupled from HTTP transport. FastAPI is an optional
dependency; SurveillanceServiceFacade works with standard-library Python only.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from surveillance_engine.adapters.fixtures_loader import load_json_file
from surveillance_engine.adapters.sqlite_store import JsonlAuditSink, SqliteCaseRepository
from surveillance_engine.application.engine import SurveillanceEngine
from surveillance_engine.domain.cases import build_reviewer_queue
from surveillance_engine.domain.models import (
    CaseStatus,
    INDICATOR_DISCLAIMER,
    ReviewDisposition,
)


class SurveillanceServiceFacade:
    """Transport-agnostic service facade for querying cases and recording reviewer dispositions."""

    def __init__(
        self,
        db_path: Path,
        config_path: Path,
        audit_path: Optional[Path] = None,
    ) -> None:
        self._config = load_json_file(config_path)
        self._repo = SqliteCaseRepository(db_path)
        self._audit = JsonlAuditSink(audit_path) if audit_path else None
        self._engine = SurveillanceEngine(
            config=self._config,
            repository=self._repo,
            audit_sink=self._audit,
        )

    def health(self) -> Dict[str, Any]:
        return {
            "status": "ok",
            "mode": "offline-research-prototype",
            "config_version": self._engine.config_version,
            "disclaimer": INDICATOR_DISCLAIMER,
        }

    def list_queue(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        status_enum = CaseStatus(status.upper()) if status else None
        cases = self._repo.list_cases(status=status_enum)
        return build_reviewer_queue(cases, status_filter=status_enum)

    def get_case(self, case_id: str) -> Optional[Dict[str, Any]]:
        case = self._repo.get_case(case_id)
        return case.to_dict() if case is not None else None

    def submit_disposition(
        self,
        case_id: str,
        reviewer_id: str,
        disposition: str,
        rationale: str,
        correlation_id: str = "CORR-API-REVIEW",
    ) -> Dict[str, Any]:
        case = self._repo.get_case(case_id)
        if case is None:
            raise KeyError(f"Case not found: {case_id}")
        disp_enum = ReviewDisposition(disposition.upper())
        action = self._engine.record_disposition(
            case=case,
            reviewer_id=reviewer_id,
            disposition=disp_enum,
            rationale=rationale,
            recorded_ts_utc=datetime.now(timezone.utc),
            correlation_id=correlation_id,
        )
        return {
            "case_id": case.case_id,
            "status": case.status.value,
            "disposition": case.disposition.value,
            "action": action.to_dict(),
            "indicator_only": case.indicator_only,
            "classification_disclaimer": case.classification_disclaimer,
        }


def create_fastapi_app(db_path: Path, config_path: Path, audit_path: Optional[Path] = None) -> Any:
    """Create a FastAPI app wrapping SurveillanceServiceFacade (requires optional `api` extra)."""
    try:
        from fastapi import FastAPI, HTTPException
        from pydantic import BaseModel
    except ImportError as exc:
        raise RuntimeError(
            "FastAPI is not installed. Install optional dependencies with `pip install -e '.[api]'`."
        ) from exc

    facade = SurveillanceServiceFacade(db_path=db_path, config_path=config_path, audit_path=audit_path)
    app = FastAPI(
        title="Institutional Market Surveillance Engine (Prototype)",
        version="0.1.0",
        description=INDICATOR_DISCLAIMER,
    )

    class DispositionRequest(BaseModel):
        reviewer_id: str
        disposition: str
        rationale: str
        correlation_id: str = "CORR-API-REVIEW"

    @app.get("/health")
    def health() -> Dict[str, Any]:
        return facade.health()

    @app.get("/queue")
    def queue(status: Optional[str] = None) -> List[Dict[str, Any]]:
        try:
            return facade.list_queue(status=status)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/cases/{case_id}")
    def get_case(case_id: str) -> Dict[str, Any]:
        result = facade.get_case(case_id)
        if result is None:
            raise HTTPException(status_code=404, detail=f"Case not found: {case_id}")
        return result

    @app.post("/cases/{case_id}/disposition")
    def post_disposition(case_id: str, body: DispositionRequest) -> Dict[str, Any]:
        try:
            return facade.submit_disposition(
                case_id=case_id,
                reviewer_id=body.reviewer_id,
                disposition=body.disposition,
                rationale=body.rationale,
                correlation_id=body.correlation_id,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return app
