"""Optional FastAPI read-only/SIM inspection service (requires `fastapi` extra)."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from saxo_engine.audit import new_correlation_id
from saxo_engine.config import EngineConfig
from saxo_engine.engine import SaxoTradingEngine


def create_app(config_path: Optional[str] = None):
    """Build a FastAPI application backed by the SIM-only SaxoTradingEngine."""
    try:
        from fastapi import FastAPI  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "Optional dependency 'fastapi' is required to run the HTTP API. "
            "Install with: pip install -e '.[api]'"
        ) from exc

    resolved_config = Path(config_path) if config_path else Path("configs/sim_config.json")
    config = EngineConfig.from_file(resolved_config)
    engine = SaxoTradingEngine(config=config)
    corr = new_correlation_id("api-boot")
    engine.reference_data.discover_client_and_accounts(correlation_id=corr)
    engine.reference_data.discover_instruments(correlation_id=corr)

    app = FastAPI(
        title="Saxo Multi-Asset SIM Trading Engine",
        version="0.1.0",
        description="SIM-only offline-first engineering prototype for Saxo OpenAPI multi-asset workflows.",
    )

    @app.get("/health")
    def health() -> dict:
        return {
            "status": "ok",
            "environment": engine.config.environment,
            "transport_mode": engine.config.transport_mode,
            "config_version": engine.config.config_version,
            "auth": engine.token_manager.current_token_metadata,
        }

    @app.get("/accounts")
    def accounts() -> dict:
        cid = new_correlation_id("api")
        items = engine.reference_data.list_accounts(refresh=True, correlation_id=cid)
        return {
            "correlation_id": cid,
            "accounts": [
                {
                    "account_key": a.account_key,
                    "account_id": a.account_id,
                    "display_name": a.display_name,
                    "account_type": a.account_type,
                    "active": a.active,
                    "allowed_asset_types": [t.value for t in a.allowed_asset_types],
                    "balances": engine.rest_adapter.get_account_balances(
                        a.account_key, correlation_id=cid
                    ).to_dict(),
                }
                for a in items
            ],
        }

    @app.get("/instruments")
    def instruments() -> dict:
        cid = new_correlation_id("api")
        items = engine.reference_data.discover_instruments(correlation_id=cid)
        return {
            "correlation_id": cid,
            "instruments": [
                {
                    "uic": i.key.uic,
                    "asset_type": i.key.asset_type.value,
                    "canonical_id": i.key.canonical_id,
                    "symbol": i.symbol,
                    "currency": i.currency,
                    "tradable": i.tradable,
                    "sim_entitlement": i.sim_market_data_entitlement.value,
                }
                for i in items
            ],
        }

    @app.get("/books")
    def books() -> dict:
        return {
            "books": [b.to_summary_dict() for b in engine.streaming.all_books().values()],
            "stream_trace": [t.to_dict() for t in engine.streaming.trace],
        }

    @app.get("/orders")
    def orders(account_key: Optional[str] = None) -> dict:
        return {
            "orders": [o.to_dict() for o in engine.oms.list_orders(account_key=account_key)]
        }

    @app.post("/reconcile/{account_key}")
    def reconcile(account_key: str) -> dict:
        cid = new_correlation_id("api-recon")
        return engine.oms.reconcile_account(account_key, correlation_id=cid).to_dict()

    return app
