"""Read-only HTTP API transport layer (optional FastAPI + Pydantic app AND zero-dependency stdlib fallback)."""

from __future__ import annotations

import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from investment_research.evaluator import ResearchEvaluator
from investment_research.models import parse_utc, to_plain_dict
from investment_research.workflow import ResearchWorkflow, build_fixture_store, load_config


def handle_research_request(
    fixtures_dir: Path,
    config_path: Path,
    ticker: str,
    as_of_utc_str: str,
    include_adversarial: bool = False,
    correlation_id: Optional[str] = None,
) -> Tuple[int, Dict[str, Any]]:
    """Pure transport-agnostic handler shared by both FastAPI and stdlib HTTP server."""
    try:
        as_of_dt = parse_utc(as_of_utc_str)
    except ValueError as exc:
        return int(HTTPStatus.BAD_REQUEST), {"error": f"Invalid as_of_utc: {exc}"}

    config = load_config(config_path)
    store = build_fixture_store(fixtures_dir, include_adversarial=include_adversarial)
    try:
        workflow = ResearchWorkflow(store=store, config=config)
        report = workflow.run(
            issuer_ticker=ticker.strip().upper(),
            as_of_utc=as_of_dt,
            correlation_id=correlation_id,
        )
        return int(HTTPStatus.OK), to_plain_dict(report)
    finally:
        store.close()


def handle_evaluate_request(fixtures_dir: Path, config_path: Path) -> Tuple[int, Dict[str, Any]]:
    config = load_config(config_path)
    evaluator = ResearchEvaluator(fixtures_dir=fixtures_dir, config=config)
    suite = evaluator.run_suite()
    return int(HTTPStatus.OK), to_plain_dict(suite)


def create_fastapi_app(fixtures_dir: Path, config_path: Path) -> Any:
    """Create optional FastAPI application (requires `pip install -e .[api]`)."""
    from fastapi import FastAPI, HTTPException, Query  # type: ignore
    from pydantic import BaseModel, Field  # type: ignore

    class ResearchRequest(BaseModel):
        ticker: str = Field(default="ALB.L", description="UK equity ticker (e.g. ALB.L)")
        as_of_utc: str = Field(default="2026-09-15T17:00:00Z", description="Point-in-time UTC cutoff")
        include_adversarial: bool = Field(default=False)
        correlation_id: Optional[str] = Field(default=None)

    app = FastAPI(
        title="Multi-Agent UK Equity Investment Research API",
        version="0.1.0",
        description="Read-only offline research API. Broker execution is strictly disabled.",
    )

    @app.get("/health")
    def health() -> Dict[str, Any]:
        return {"status": "ok", "mode": "OFFLINE_SIMULATION_READ_ONLY", "broker_execution_enabled": False}

    @app.post("/api/v1/research")
    def run_research(req: ResearchRequest) -> Dict[str, Any]:
        code, body = handle_research_request(
            fixtures_dir=fixtures_dir,
            config_path=config_path,
            ticker=req.ticker,
            as_of_utc_str=req.as_of_utc,
            include_adversarial=req.include_adversarial,
            correlation_id=req.correlation_id,
        )
        if code != 200:
            raise HTTPException(status_code=code, detail=body)
        return body

    @app.get("/api/v1/research")
    def get_research(
        ticker: str = Query("ALB.L"),
        as_of_utc: str = Query("2026-09-15T17:00:00Z"),
        include_adversarial: bool = Query(False),
    ) -> Dict[str, Any]:
        code, body = handle_research_request(
            fixtures_dir=fixtures_dir,
            config_path=config_path,
            ticker=ticker,
            as_of_utc_str=as_of_utc,
            include_adversarial=include_adversarial,
        )
        if code != 200:
            raise HTTPException(status_code=code, detail=body)
        return body

    @app.get("/api/v1/evaluate")
    def evaluate() -> Dict[str, Any]:
        _, body = handle_evaluate_request(fixtures_dir=fixtures_dir, config_path=config_path)
        return body

    @app.post("/api/v1/execute")
    def execute_forbidden() -> Dict[str, Any]:
        raise HTTPException(
            status_code=403,
            detail="Broker execution is strictly prohibited in multi-agent-investment-research-system.",
        )

    return app


def dispatch_http_request(
    method: str,
    raw_path: str,
    fixtures_dir: Path,
    config_path: Path,
) -> Tuple[int, Dict[str, Any]]:
    """Pure in-process HTTP router shared by StdlibResearchHTTPServer and zero-socket tests."""
    parsed = urlparse(raw_path)
    verb = method.upper()
    if verb == "GET":
        if parsed.path == "/health":
            return 200, {
                "status": "ok",
                "mode": "OFFLINE_SIMULATION_READ_ONLY",
                "broker_execution_enabled": False,
            }
        if parsed.path == "/api/v1/research":
            qs = parse_qs(parsed.query)
            ticker = qs.get("ticker", ["ALB.L"])[0]
            as_of = qs.get("as_of_utc", ["2026-09-15T17:00:00Z"])[0]
            adv = qs.get("include_adversarial", ["false"])[0].lower() == "true"
            corr = qs.get("correlation_id", [None])[0]
            return handle_research_request(
                fixtures_dir=fixtures_dir,
                config_path=config_path,
                ticker=ticker,
                as_of_utc_str=as_of,
                include_adversarial=adv,
                correlation_id=corr,
            )
        if parsed.path == "/api/v1/evaluate":
            return handle_evaluate_request(fixtures_dir=fixtures_dir, config_path=config_path)
        return 404, {"error": f"Route not found: {parsed.path}"}

    if verb == "POST":
        if "execute" in parsed.path.lower() or "order" in parsed.path.lower():
            return 403, {
                "error": "Broker execution is strictly prohibited in multi-agent-investment-research-system."
            }
        return 405, {"error": "Read-only research server; use GET /api/v1/research."}

    return 405, {"error": f"Unsupported method: {verb}"}


def create_stdlib_server(
    host: str,
    port: int,
    fixtures_dir: Path,
    config_path: Path,
) -> HTTPServer:
    """Create a zero-dependency local read-only HTTP server."""

    class Handler(BaseHTTPRequestHandler):
        def _send_json(self, status_code: int, payload: Dict[str, Any]) -> None:
            raw = json.dumps(payload, indent=2, sort_keys=True).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            code, payload = dispatch_http_request("GET", self.path, fixtures_dir, config_path)
            self._send_json(code, payload)

        def do_POST(self) -> None:
            code, payload = dispatch_http_request("POST", self.path, fixtures_dir, config_path)
            self._send_json(code, payload)

    return HTTPServer((host, port), Handler)
