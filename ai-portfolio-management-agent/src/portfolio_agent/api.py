"""Transport-agnostic API handlers with optional FastAPI app and zero-dependency HTTP server."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Tuple

from portfolio_agent.audit import AuditLogger, generate_rebalance_proposal
from portfolio_agent.io_loader import (
    parse_market_data,
    parse_policy_config,
    parse_portfolio,
    parse_scenarios,
)
from portfolio_agent.models import to_serializable
from portfolio_agent.risk import compute_risk_metrics, evaluate_constraints
from portfolio_agent.scenarios import run_scenario_suite
from portfolio_agent.valuation import evaluate_portfolio_valuation


def handle_health() -> Dict[str, Any]:
    return {
        "status": "ok",
        "service": "ai-portfolio-management-agent",
        "execution_mode": "OFFLINE_SIMULATION_READ_ONLY",
        "allow_model_approval": False,
    }


def handle_analyze(payload: Mapping[str, Any]) -> Tuple[int, Dict[str, Any]]:
    try:
        portfolio = parse_portfolio(payload["portfolio"])
        market_data = parse_market_data(payload["market_data"])
        policy = parse_policy_config(payload["policy"])
    except (KeyError, ValueError, TypeError) as exc:
        return 400, {"error": f"Invalid request payload: {exc}"}

    valuation = evaluate_portfolio_valuation(portfolio, market_data, policy)
    risk = None
    constraints = None
    if valuation.is_valid_for_nav and valuation.nav_gbp is not None:
        risk = compute_risk_metrics(
            valuation.weights, valuation.holdings, market_data, policy, valuation.nav_gbp
        )
        constraints = evaluate_constraints(
            valuation.weights, valuation.holdings, policy, valuation.weights
        )
    return 200, to_serializable(
        {
            "valuation": valuation,
            "risk": risk,
            "constraints": constraints,
        }
    )


def handle_propose(
    payload: Mapping[str, Any],
    audit_log_path: Optional[Path] = None,
) -> Tuple[int, Dict[str, Any]]:
    try:
        portfolio = parse_portfolio(payload["portfolio"])
        market_data = parse_market_data(payload["market_data"])
        policy = parse_policy_config(payload["policy"])
    except (KeyError, ValueError, TypeError) as exc:
        return 400, {"error": f"Invalid request payload: {exc}"}

    audit_logger = AuditLogger(audit_log_path) if audit_log_path else None
    proposal = generate_rebalance_proposal(
        portfolio,
        market_data,
        policy,
        correlation_id=payload.get("correlation_id"),
        audit_logger=audit_logger,
        include_paper_intent=bool(payload.get("include_paper_intent", False)),
    )
    return 200, to_serializable(proposal)


def handle_scenarios(payload: Mapping[str, Any]) -> Tuple[int, Dict[str, Any]]:
    try:
        portfolio = parse_portfolio(payload["portfolio"])
        market_data = parse_market_data(payload["market_data"])
        policy = parse_policy_config(payload["policy"])
        scenarios = parse_scenarios(payload["scenarios"])
    except (KeyError, ValueError, TypeError) as exc:
        return 400, {"error": f"Invalid request payload: {exc}"}

    proposal = generate_rebalance_proposal(portfolio, market_data, policy)
    if not proposal.valuation.is_valid_for_nav:
        return 422, {
            "error": "Scenario analysis blocked because valuation is invalid.",
            "proposal": to_serializable(proposal),
        }
    suite = run_scenario_suite(proposal, market_data, policy, scenarios)
    return 200, to_serializable({"proposal": proposal, "scenario_suite": suite})


def create_fastapi_app(audit_log_path: Optional[Path] = None) -> Any:
    """Create a FastAPI application when optional ``fastapi`` dependency is installed."""
    try:
        from fastapi import FastAPI, HTTPException
    except ImportError as exc:
        raise ImportError(
            "FastAPI is not installed. Install optional extras with "
            "`pip install -e '.[api]'` or use `portfolio_agent.api.serve_http`."
        ) from exc

    app = FastAPI(
        title="AI Portfolio Management Agent API",
        description="Deterministic GBP portfolio analysis and constrained rebalance proposals (read-only simulation).",
        version="0.1.0",
    )

    @app.get("/health")
    def _health() -> Dict[str, Any]:
        return handle_health()

    @app.post("/v1/analyze")
    def _analyze(payload: Dict[str, Any]) -> Dict[str, Any]:
        code, body = handle_analyze(payload)
        if code >= 400:
            raise HTTPException(status_code=code, detail=body)
        return body

    @app.post("/v1/propose")
    def _propose(payload: Dict[str, Any]) -> Dict[str, Any]:
        code, body = handle_propose(payload, audit_log_path=audit_log_path)
        if code >= 400:
            raise HTTPException(status_code=code, detail=body)
        return body

    @app.post("/v1/scenarios")
    def _scenarios(payload: Dict[str, Any]) -> Dict[str, Any]:
        code, body = handle_scenarios(payload)
        if code >= 400:
            raise HTTPException(status_code=code, detail=body)
        return body

    return app


def serve_http(
    host: str = "127.0.0.1",
    port: int = 8080,
    audit_log_path: Optional[Path] = None,
) -> None:
    """Zero-dependency local HTTP JSON server exposing the same read-only endpoints."""

    class _Handler(BaseHTTPRequestHandler):
        def _write_json(self, code: int, body: Dict[str, Any]) -> None:
            raw = json.dumps(body, indent=2).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/health":
                self._write_json(200, handle_health())
            else:
                self._write_json(404, {"error": "Not found"})

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except json.JSONDecodeError as exc:
                self._write_json(400, {"error": f"Malformed JSON: {exc}"})
                return

            if self.path == "/v1/analyze":
                code, body = handle_analyze(payload)
            elif self.path == "/v1/propose":
                code, body = handle_propose(payload, audit_log_path=audit_log_path)
            elif self.path == "/v1/scenarios":
                code, body = handle_scenarios(payload)
            else:
                code, body = 404, {"error": "Not found"}
            self._write_json(code, body)

    server = HTTPServer((host, port), _Handler)
    print(f"Serving read-only Portfolio Agent API on http://{host}:{port} (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
