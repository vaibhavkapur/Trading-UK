"""Deterministic recorded session replay runner using FakeClock."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from ib_engine.clock import FakeClock, parse_utc
from ib_engine.config import EngineConfig
from ib_engine.engine import TradingEngine
from ib_engine.models import (
    ContractQuery,
    OrderIntent,
    OrderSide,
    OrderType,
    RawQuote,
    TimeInForce,
)
from ib_engine.simulator import LocalExchangeSimulator


@dataclass(frozen=True)
class ReplaySummary:
    events_processed: int
    orders_submitted: int
    fills_recorded: int
    duplicate_executions_suppressed: int
    reconnects: int
    reconciliation_matched: bool
    final_cash: Dict[str, str]
    positions: List[Dict[str, Any]]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "events_processed": self.events_processed,
            "orders_submitted": self.orders_submitted,
            "fills_recorded": self.fills_recorded,
            "duplicate_executions_suppressed": self.duplicate_executions_suppressed,
            "reconnects": self.reconnects,
            "reconciliation_matched": self.reconciliation_matched,
            "final_cash": dict(self.final_cash),
            "positions": list(self.positions),
        }


class ReplayRunner:
    """Replays recorded JSONL LSE market/execution/fault events deterministically."""

    def __init__(self, config: EngineConfig) -> None:
        self._config = config
        self.engine: Optional[TradingEngine] = None

    def run(self, replay_path: str | Path) -> ReplaySummary:
        path = Path(replay_path)
        events: List[Dict[str, Any]] = []
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                stripped = line.strip()
                if stripped:
                    events.append(json.loads(stripped))

        start_ts = parse_utc(events[0]["timestamp"]) if events else parse_utc("2026-10-15T09:00:00Z")
        clock = FakeClock(start_ts)
        engine = TradingEngine(self._config, clock=clock, auto_fill=False, sleep_on_reconnect=False)
        engine.connect(correlation_id="replay-connect")
        self.engine = engine

        if not isinstance(engine.transport, LocalExchangeSimulator):
            raise RuntimeError("ReplayRunner requires LocalExchangeSimulator transport.")
        sim = engine.transport

        orders_submitted = 0
        reconcile_matched = False

        for ev in events:
            clock.set(ev["timestamp"])
            ev_type = ev["type"]

            if ev_type == "quote":
                contract = engine.resolver.get_by_con_id(int(ev["con_id"]))
                raw = RawQuote(
                    con_id=contract.con_id,
                    bid=Decimal(str(ev["bid"])),
                    ask=Decimal(str(ev["ask"])),
                    last=Decimal(str(ev["last"])),
                    bid_size=Decimal(str(ev.get("bid_size", "0"))),
                    ask_size=Decimal(str(ev.get("ask_size", "0"))),
                    timestamp=clock.now(),
                    currency=contract.currency,
                    source="REPLAY_TAPE",
                )
                sim.publish_quote(raw)

            elif ev_type == "submit_order":
                sim.set_auto_fill(bool(ev.get("auto_fill", False)))
                intent = OrderIntent(
                    intent_id=str(ev["intent_id"]),
                    correlation_id=str(ev.get("correlation_id", ev["intent_id"])),
                    contract_query=ContractQuery(
                        symbol=ev.get("symbol"),
                        primary_exchange=ev.get("primary_exchange"),
                        currency=ev.get("currency"),
                        con_id=ev.get("con_id"),
                    ),
                    side=OrderSide(str(ev["side"]).upper()),
                    order_type=OrderType(str(ev["order_type"]).upper()),
                    quantity=Decimal(str(ev["quantity"])),
                    limit_price=Decimal(str(ev["limit_price"])) if ev.get("limit_price") is not None else None,
                    tif=TimeInForce(str(ev.get("tif", "DAY")).upper()),
                    created_at=clock.now(),
                )
                rec, decision = engine.submit_order(intent)
                if decision.approved:
                    orders_submitted += 1
                sim.set_auto_fill(False)

            elif ev_type == "inject_disconnect":
                sim.inject_disconnect(str(ev.get("reason", "replay_disconnect")))

            elif ev_type == "reconnect":
                engine.reconnect(correlation_id="replay-reconnect")

            elif ev_type == "simulate_fill":
                rec = engine.oms.get_by_intent(str(ev["intent_id"]))
                if rec is None or rec.order_id is None:
                    raise RuntimeError(f"Replay fill references unknown intent {ev['intent_id']!r}")
                sim.simulate_fill(
                    rec.order_id,
                    Decimal(str(ev["fill_qty"])),
                    Decimal(str(ev["fill_price"])),
                    exec_id=str(ev["exec_id"]),
                )

            elif ev_type == "simulate_duplicate_fill":
                sim.redeliver_execution(str(ev["exec_id"]))

            elif ev_type == "cancel_order":
                rec = engine.oms.get_by_intent(str(ev["intent_id"]))
                if rec is None or rec.order_id is None:
                    raise RuntimeError(f"Replay cancel references unknown intent {ev['intent_id']!r}")
                engine.cancel_order(rec.order_id)

            elif ev_type == "reconcile":
                report = engine.reconcile_portfolio(correlation_id="replay-reconcile")
                reconcile_matched = report.matched

            else:
                raise ValueError(f"Unsupported replay event type: {ev_type!r}")

        portfolio_snap = engine.portfolio_snapshot()
        health = engine.health_snapshot()
        return ReplaySummary(
            events_processed=len(events),
            orders_submitted=orders_submitted,
            fills_recorded=len(engine.oms.all_executions()),
            duplicate_executions_suppressed=engine.oms.duplicate_executions_suppressed,
            reconnects=int(health["reconnect_count"]),
            reconciliation_matched=reconcile_matched,
            final_cash=portfolio_snap["cash"],
            positions=portfolio_snap["positions"],
        )
