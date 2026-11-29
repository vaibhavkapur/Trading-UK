"""Transport-decoupled HTTP controller and optional FastAPI application factory."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any, Dict, List, Optional

from .catalogue import InstrumentCatalogue
from .execution import ExecutionService
from .store import ExecutionStore
from .streaming import MockLightstreamerClient
from .types import (
    Direction,
    OrderAction,
    OrderIntent,
    OrderType,
    PositionStatus,
    format_utc,
    utc_now,
)


class EngineAPIController:
    """Framework-agnostic HTTP controller backed by the IG domain services."""

    def __init__(
        self,
        catalogue: InstrumentCatalogue,
        stream_client: MockLightstreamerClient,
        execution_service: ExecutionService,
        store: ExecutionStore,
    ) -> None:
        self.catalogue = catalogue
        self.stream_client = stream_client
        self.execution_service = execution_service
        self.store = store

    def health(self) -> Dict[str, Any]:
        snap = self.stream_client.health_snapshot()
        return {
            "status": "ok" if self.stream_client.is_connected else "degraded",
            "config_version": self.execution_service.config.config_version,
            "environment": self.execution_service.config.environment,
            "stream_state": snap.state.value,
            "subscribed_markets": snap.subscribed_markets,
            "reconnect_count": snap.reconnect_count,
        }

    def list_markets(self) -> List[Dict[str, Any]]:
        return [
            {
                "epic": m.epic,
                "instrument_name": m.instrument_name,
                "product_type": m.product_type.value,
                "market_status": m.market_status.value,
                "currency_code": m.currency_code,
                "bid": str(m.snapshot.bid),
                "offer": str(m.snapshot.offer),
                "min_deal_size": str(m.dealing_rules.min_deal_size),
                "min_normal_stop_distance": str(
                    m.dealing_rules.min_normal_stop_or_limit_distance
                ),
            }
            for m in self.catalogue.list_all()
        ]

    def get_exposure(self) -> Dict[str, Any]:
        summary = self.execution_service.portfolio_exposure()
        return {
            "account_currency": summary.account_currency,
            "open_position_count": summary.open_position_count,
            "total_gross_notional_gbp": str(summary.total_gross_notional_gbp),
            "total_margin_gbp": str(summary.total_margin_gbp),
            "total_stop_risk_gbp": str(summary.total_stop_risk_gbp),
            "by_epic_notional_gbp": {
                k: str(v) for k, v in summary.by_epic_notional_gbp.items()
            },
        }

    def list_positions(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        st = PositionStatus(status) if status else None
        return [
            {
                "deal_id": p.deal_id,
                "deal_reference": p.deal_reference,
                "epic": p.epic,
                "product_type": p.product_type.value,
                "direction": p.direction.value,
                "size": str(p.size),
                "open_level": str(p.open_level),
                "stop_level": str(p.stop_level) if p.stop_level is not None else None,
                "limit_level": str(p.limit_level) if p.limit_level is not None else None,
                "notional_gbp": str(p.notional_gbp),
                "margin_gbp": str(p.margin_gbp),
                "status": p.status.value,
                "realized_pnl_gbp": str(p.realized_pnl_gbp)
                if p.realized_pnl_gbp is not None
                else None,
            }
            for p in self.store.list_positions(status=st)
        ]

    def submit_open_intent(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        intent = OrderIntent(
            intent_id=str(payload.get("intent_id") or f"intent-{uuid.uuid4().hex[:10]}"),
            correlation_id=str(
                payload.get("correlation_id") or f"corr-{uuid.uuid4().hex[:10]}"
            ),
            action=OrderAction.OPEN,
            epic=str(payload["epic"]),
            direction=Direction(str(payload["direction"]).upper()),
            size=Decimal(str(payload["size"])),
            order_type=OrderType(str(payload.get("order_type", "MARKET")).upper()),
            stop_level=Decimal(str(payload["stop_level"]))
            if payload.get("stop_level") is not None
            else None,
            stop_distance=Decimal(str(payload["stop_distance"]))
            if payload.get("stop_distance") is not None
            else None,
            limit_level=Decimal(str(payload["limit_level"]))
            if payload.get("limit_level") is not None
            else None,
            limit_distance=Decimal(str(payload["limit_distance"]))
            if payload.get("limit_distance") is not None
            else None,
            guaranteed_stop=bool(payload.get("guaranteed_stop", False)),
            created_at_utc=utc_now(),
        )
        res = self.execution_service.submit_intent(intent)
        return self._serialize_result(res)

    def submit_close_intent(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        intent = OrderIntent(
            intent_id=str(payload.get("intent_id") or f"intent-{uuid.uuid4().hex[:10]}"),
            correlation_id=str(
                payload.get("correlation_id") or f"corr-{uuid.uuid4().hex[:10]}"
            ),
            action=OrderAction.CLOSE,
            epic=str(payload["epic"]),
            direction=Direction(str(payload["direction"]).upper()),
            size=Decimal(str(payload["size"])),
            target_deal_id=payload.get("target_deal_id"),
            created_at_utc=utc_now(),
        )
        res = self.execution_service.submit_intent(intent)
        return self._serialize_result(res)

    def audit_trace(self) -> Dict[str, Any]:
        return self.store.export_trace()

    @staticmethod
    def _serialize_result(res) -> Dict[str, Any]:
        return {
            "intent_id": res.intent.intent_id,
            "correlation_id": res.intent.correlation_id,
            "approved": res.risk_decision.approved,
            "rejection_reasons": res.risk_decision.reasons,
            "deal_reference": res.deal_reference,
            "accepted": res.accepted,
            "reconciled": res.reconciled,
            "confirmation": (
                {
                    "deal_reference": res.confirmation.deal_reference,
                    "deal_id": res.confirmation.deal_id,
                    "deal_status": res.confirmation.deal_status.value,
                    "status": res.confirmation.status,
                    "reason": res.confirmation.reason,
                    "level": str(res.confirmation.level)
                    if res.confirmation.level is not None
                    else None,
                    "size": str(res.confirmation.size),
                    "profit": str(res.confirmation.profit)
                    if res.confirmation.profit is not None
                    else None,
                    "confirmed_at_utc": format_utc(res.confirmation.confirmed_at_utc),
                }
                if res.confirmation
                else None
            ),
            "error": res.error,
        }


def create_fastapi_app(controller: EngineAPIController):
    """Build a FastAPI application wrapping EngineAPIController (optional dependency)."""
    try:
        from fastapi import FastAPI
    except ImportError as exc:
        raise RuntimeError(
            "FastAPI is an optional dependency. Install with `pip install '.[api]'` to run the HTTP server."
        ) from exc

    app = FastAPI(
        title="IG Algorithmic Trading Engine (Demo-Only)",
        version="0.1.0",
        description="Demo-only IG derivatives execution prototype with deal confirmation and exposure controls.",
    )

    app.get("/health")(controller.health)
    app.get("/markets")(controller.list_markets)
    app.get("/exposure")(controller.get_exposure)
    app.get("/positions")(controller.list_positions)
    app.post("/intents/open")(controller.submit_open_intent)
    app.post("/intents/close")(controller.submit_close_intent)
    app.get("/audit/trace")(controller.audit_trace)
    return app
