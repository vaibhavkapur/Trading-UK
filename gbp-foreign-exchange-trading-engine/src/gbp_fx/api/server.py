from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
from typing import Any, Dict

from gbp_fx.config import EngineConfig
from gbp_fx.data.store import FXQuoteStore
from gbp_fx.execution.simulator import FXBacktestSimulator
from gbp_fx.models import format_utc


def create_api_payloads(config: EngineConfig, strategy: str = "hybrid_regime") -> Dict[str, Any]:
    """Run an offline simulation and prepare JSON payloads for read-only HTTP endpoints."""
    store = FXQuoteStore()
    try:
        meta = store.load_fixture_directory(Path(config.fixture_dir))
        sim = FXBacktestSimulator(config)
        result = sim.run(store, strategy=strategy)
    finally:
        store.close()

    last_snap = result.snapshots[-1]
    return {
        "/health": {
            "status": "ok",
            "mode": config.mode,
            "account_currency": config.account_currency,
            "dataset_hash": meta.get("dataset_hash", "unknown"),
            "config_hash": config.config_hash(),
        },
        "/summary": {
            "run_id": result.run_id,
            "correlation_id": result.correlation_id,
            "strategy": result.strategy,
            "regime": result.regime_name,
            "pairs": list(result.pairs),
            "start_utc": format_utc(result.start_utc),
            "end_utc": format_utc(result.end_utc),
            "initial_cash_gbp": str(result.initial_cash_gbp),
            "final_cash_gbp": str(result.final_cash_gbp),
            "final_equity_gbp": str(result.final_equity_gbp),
            "reconciliation_ok": result.reconciliation_ok,
            "fills_count": len(result.fills),
            "rollover_events_count": len(result.rollover_events),
            "disclaimer": "Synthetic offline simulation only; not live returns.",
        },
        "/exposure": {
            "as_of_utc": format_utc(last_snap.timestamp_utc),
            "equity_gbp": str(last_snap.equity_gbp),
            "used_margin_gbp": str(last_snap.used_margin_gbp),
            "free_margin_gbp": str(last_snap.free_margin_gbp),
            "gross_exposure_gbp": str(last_snap.gross_exposure_gbp),
            "net_gbp_exposure": str(last_snap.net_gbp_exposure),
            "circuit_breaker_active": last_snap.circuit_breaker_active,
            "currency_exposures": [
                {
                    "currency": e.currency,
                    "native_amount": str(e.native_amount),
                    "gbp_equivalent": str(e.gbp_equivalent),
                }
                for e in last_snap.currency_exposures
            ],
        },
    }


def create_optional_fastapi_app(config: EngineConfig, strategy: str = "hybrid_regime") -> Any:
    """Create a FastAPI app if optional `fastapi` extra is installed."""
    try:
        from fastapi import FastAPI  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "FastAPI is an optional extra (`pip install -e .[api]`). "
            "Use `run_stdlib_api_server` for zero-dependency local inspection."
        ) from exc

    payloads = create_api_payloads(config, strategy=strategy)
    app = FastAPI(title="GBP FX Trading Engine (Offline Read-Only Prototype)")

    @app.get("/health")
    def health() -> Dict[str, Any]:
        return payloads["/health"]

    @app.get("/summary")
    def summary() -> Dict[str, Any]:
        return payloads["/summary"]

    @app.get("/exposure")
    def exposure() -> Dict[str, Any]:
        return payloads["/exposure"]

    return app


def run_stdlib_api_server(
    config: EngineConfig,
    strategy: str = "hybrid_regime",
    host: str = "127.0.0.1",
    port: int = 8088,
) -> None:
    """Serve read-only offline simulation endpoints using Python stdlib HTTPServer."""
    payloads = create_api_payloads(config, strategy=strategy)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            body = payloads.get(self.path)
            if body is None:
                self.send_response(404)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"error": "not_found", "endpoints": sorted(payloads.keys())}).encode("utf-8"))
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(body, indent=2).encode("utf-8"))

        def log_message(self, fmt: str, *args: object) -> None:
            return

    server = HTTPServer((host, port), Handler)
    try:
        server.serve_forever()
    finally:
        server.server_close()
