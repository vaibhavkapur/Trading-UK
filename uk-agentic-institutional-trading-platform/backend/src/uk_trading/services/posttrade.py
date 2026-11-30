"""Idempotent post-trade consumers: ledger, reservations, TCA, surveillance, risk.

Each consumer is registered on the outbox dispatcher and runs in its own
transaction with an inbox row, so a redelivered event is skipped. They also
carry natural idempotency keys (``posting_id``, TCA document id, surveillance
``(rule_id, evidence_hash)``), so replaying the whole event log cannot double
post, double count or open a second case.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any, Dict, List, Optional

from sqlalchemy.engine import Connection

from uk_trading.domain.errors import Forbidden, NotFound, PlatformError, ValidationFailure
from uk_trading.domain.hashing import canonical_json, utc_iso
from uk_trading.domain.models import (
    CaseStatus,
    EventEnvelope,
    Fill,
    Order,
    OrderStatus,
    RiskReport,
    SurveillanceCase,
    TCAReport,
)
from uk_trading.persistence.db import execute, fetch_all, fetch_one
from uk_trading.persistence.store import (
    OutboxDispatcher,
    Runtime,
    append_audit,
    append_event,
    get_document,
    list_documents,
    put_document,
)
from uk_trading.services.controls import Reservations, to_minor
from uk_trading.services.ledger import LedgerService
from uk_trading.services.market_data import MarketDataService
from uk_trading.services.oms import OrderManagementSystem
from uk_trading.services.policy import cash_bucket, notional_bucket
from uk_trading.services.security import SURVEILLANCE_REVIEW, Principal

ZERO = Decimal("0")
TERMINAL_EVENTS = ["OrderFilled", "OrderCancelled", "OrderRejected"]


class RiskService:
    def __init__(self, runtime: Runtime, adapter: Any, ledger: LedgerService) -> None:
        self.runtime = runtime
        self.adapter = adapter
        self.ledger = ledger

    def report(self, conn: Connection, *, portfolio_id: str, account_id: str, market: MarketDataService,
               correlation_id: Optional[str] = None, persist: bool = True) -> RiskReport:
        """Risk report on the current ledger snapshot. Raises if valuation inputs are missing."""
        snapshot = self.ledger.snapshot(conn, portfolio_id=portfolio_id, account_id=account_id, market=market,
                                        persist=persist, correlation_id=correlation_id)
        report_id = self.runtime.new_id(conn, "rr") if persist else f"rr-live-{portfolio_id}"
        report = self.adapter.risk_report(snapshot, market.instruments, report_id=report_id,
                                          created_at=self.runtime.now(conn))
        if persist:
            put_document(conn, self.runtime, kind="risk_report", doc_id=report.report_id,
                         body=report.model_dump(mode="json"), account_id=account_id, correlation_id=correlation_id)
        return report

    def price_shock(self, conn: Connection, *, portfolio_id: str, account_id: str, market: MarketDataService,
                    shocks: Dict[str, Decimal]) -> Dict[str, Any]:
        snapshot = self.ledger.snapshot(conn, portfolio_id=portfolio_id, account_id=account_id, market=market)
        return self.adapter.price_shock(snapshot, shocks)


class SurveillanceService:
    def __init__(self, runtime: Runtime, adapter: Any, oms: OrderManagementSystem) -> None:
        self.runtime = runtime
        self.adapter = adapter
        self.oms = oms

    # -- event translation ---------------------------------------------------------

    def lifecycle_events(self, conn: Connection, account_id: str) -> List[Dict[str, Any]]:
        """Normalised order lifecycle events for one account, built from durable OMS records."""
        events: List[Dict[str, Any]] = []
        for order in self.oms.list(conn, account_ids=[account_id]):
            if order.limit_price is None:
                continue
            base = {
                "order_id": order.order_id, "account_id": order.account_id, "instrument_id": order.instrument_id,
                "venue_id": order.venue_id, "side": order.side.value, "quote_unit": order.quote_unit,
                "correlation_id": order.correlation_id,
            }
            events.append(dict(base, event_id=f"{order.order_id}:placed", event_type="ORDER_PLACED",
                               quantity=str(order.quantity), price=str(order.limit_price),
                               timestamp=utc_iso(order.created_at)))
            for report in self.oms.reports(conn, order.order_id):
                kind = {"NEW": "ORDER_ACKNOWLEDGED", "PARTIAL_FILL": "ORDER_PARTIALLY_FILLED",
                        "FILL": "ORDER_FILLED", "CANCELLED": "ORDER_CANCELLED",
                        "REJECTED": "ORDER_REJECTED"}[report.exec_type]
                event = dict(base, event_id=f"{order.order_id}:{report.sequence}", event_type=kind,
                             quantity=str(report.last_quantity if report.last_quantity > 0 else
                                          (report.leaves_quantity if kind == "ORDER_CANCELLED" else order.quantity)),
                             price=str(report.last_price or order.limit_price),
                             timestamp=utc_iso(report.executed_at))
                if kind in ("ORDER_PARTIALLY_FILLED", "ORDER_FILLED"):
                    event["exec_id"] = report.exec_id
                events.append(event)
        return events

    # -- case storage (flagship-owned) ----------------------------------------------

    def _store(self, conn: Connection, case: SurveillanceCase, *, account_id: Optional[str],
               correlation_id: str) -> bool:
        if fetch_one(conn, "SELECT 1 AS x FROM surveillance_cases WHERE case_id = :c OR"
                           " (rule_id = :r AND evidence_hash = :h)",
                     {"c": case.case_id, "r": case.rule_id, "h": case.evidence_hash}):
            return False
        now = utc_iso(self.runtime.now(conn))
        execute(
            conn,
            "INSERT INTO surveillance_cases (case_id, rule_id, evidence_hash, status, created_at, updated_at, body)"
            " VALUES (:c, :r, :h, :s, :t, :t, :b)",
            {"c": case.case_id, "r": case.rule_id, "h": case.evidence_hash, "s": case.status.value, "t": now,
             "b": canonical_json({"case": case, "account_id": account_id})},
        )
        append_event(conn, self.runtime, event_type="SurveillanceCaseOpened", aggregate_id=case.case_id,
                     payload={"rule_id": case.rule_id, "indicator": case.indicator,
                              "evidence_hash": case.evidence_hash, "event_refs": len(case.event_refs)},
                     correlation_id=correlation_id)
        append_audit(conn, self.runtime, actor="svc.surveillance", actor_role="surveillance", action="case.open",
                     object_type="surveillance_case", object_id=case.case_id, outcome="OPEN",
                     correlation_id=correlation_id,
                     payload={"rule_id": case.rule_id, "rule_version": case.rule_version,
                              "indicator": case.indicator, "evidence_hash": case.evidence_hash,
                              "disclaimer": case.disclaimer})
        return True

    def analyse(self, conn: Connection, events: List[Dict[str, Any]], *, account_id: Optional[str],
                correlation_id: str, market_context: Optional[List[Dict[str, Any]]] = None) -> List[SurveillanceCase]:
        """Run the sibling detectors over events and store any new review cases (deduplicated)."""
        if not events:
            return []
        cases = self.adapter.analyse_events(events, market_context=market_context, correlation_id=correlation_id)
        return [case for case in cases if self._store(conn, case, account_id=account_id,
                                                      correlation_id=correlation_id)]

    def on_order_terminal(self, conn: Connection, envelope: EventEnvelope) -> None:
        account_id = envelope.payload.get("account_id")
        if not account_id:
            order = self.oms.get(conn, envelope.aggregate_id)
            account_id = order.account_id
        self.analyse(conn, self.lifecycle_events(conn, account_id), account_id=account_id,
                     correlation_id=envelope.correlation_id)

    def list_cases(self, conn: Connection, *, account_ids: Optional[List[str]] = None,
                   status: Optional[str] = None) -> List[Dict[str, Any]]:
        rows = fetch_all(conn, "SELECT * FROM surveillance_cases ORDER BY created_at, case_id")
        out = []
        for row in rows:
            body = json.loads(row["body"])
            if account_ids is not None and body.get("account_id") not in (None, *account_ids):
                continue
            if status is not None and row["status"] != status:
                continue
            out.append(dict(body["case"], account_id=body.get("account_id"), updated_at=row["updated_at"]))
        return out

    def get_case(self, conn: Connection, case_id: str) -> Dict[str, Any]:
        row = fetch_one(conn, "SELECT * FROM surveillance_cases WHERE case_id = :c", {"c": case_id})
        if row is None:
            raise NotFound(f"surveillance case {case_id!r} not found")
        body = json.loads(row["body"])
        return dict(body["case"], account_id=body.get("account_id"), updated_at=row["updated_at"])

    def review(self, conn: Connection, principal: Principal, case_id: str, *, disposition: str, note: str,
               correlation_id: str) -> Dict[str, Any]:
        """Record a human disposition. A case is a review flag, never a finding of misconduct."""
        principal.require(SURVEILLANCE_REVIEW)
        if not principal.is_human:
            raise Forbidden("only a human reviewer can disposition a surveillance case")
        try:
            status = CaseStatus(disposition)
        except ValueError as exc:
            raise ValidationFailure(f"unknown disposition {disposition!r}") from exc
        if status == CaseStatus.OPEN:
            raise ValidationFailure("a review must move the case out of OPEN")
        if not note or not note.strip():
            raise ValidationFailure("a review note is required")
        row = fetch_one(conn, "SELECT * FROM surveillance_cases WHERE case_id = :c", {"c": case_id})
        if row is None:
            raise NotFound(f"surveillance case {case_id!r} not found")
        body = json.loads(row["body"])
        if body.get("account_id") is not None:
            principal.require_account(body["account_id"])
        case = SurveillanceCase.model_validate(body["case"]).model_copy(update={
            "status": status, "disposition": status.value, "reviewer_id": principal.user_id,
            "review_note": note.strip()})
        execute(conn, "UPDATE surveillance_cases SET status = :s, updated_at = :t, body = :b WHERE case_id = :c",
                {"s": status.value, "t": utc_iso(self.runtime.now(conn)), "c": case_id,
                 "b": canonical_json({"case": case, "account_id": body.get("account_id")})})
        append_event(conn, self.runtime, event_type="SurveillanceCaseReviewed", aggregate_id=case_id,
                     payload={"status": status.value, "reviewer_id": principal.user_id},
                     correlation_id=correlation_id)
        append_audit(conn, self.runtime, actor=principal.user_id, actor_role=principal.role.value,
                     action="case.review", object_type="surveillance_case", object_id=case_id,
                     outcome=status.value, correlation_id=correlation_id,
                     payload={"note": note.strip(), "evidence_hash": case.evidence_hash})
        return dict(case.model_dump(mode="json"), account_id=body.get("account_id"))


class TCAService:
    def __init__(self, runtime: Runtime, adapter: Any, oms: OrderManagementSystem,
                 market: MarketDataService) -> None:
        self.runtime = runtime
        self.adapter = adapter
        self.oms = oms
        self.market = market

    @staticmethod
    def report_id(order_id: str) -> str:
        return f"tca-{order_id}"

    def analyse_order(self, conn: Connection, order: Order, fills: List[Fill]) -> Optional[TCAReport]:
        """Implementation shortfall against the arrival mid; stored once per order."""
        doc_id = self.report_id(order.order_id)
        if fetch_one(conn, "SELECT 1 AS x FROM documents WHERE kind = 'tca_report' AND doc_id = :d", {"d": doc_id}):
            return None
        if not fills:
            return None
        instrument = self.market.instrument(order.instrument_id)
        quote = self.market.quote(order.instrument_id)
        fx_to_base: Optional[Decimal] = None
        if instrument.settlement_currency != "GBP":
            fx_to_base = self.market.fx_rate(instrument.settlement_currency, "GBP")
        report = self.adapter.analyse(order, instrument, fills, arrival_quote=quote, fx_rate_to_base=fx_to_base,
                                      close_price=quote.mid if order.status != OrderStatus.FILLED else None)
        stored = report.model_copy(update={"report_id": doc_id})
        put_document(conn, self.runtime, kind="tca_report", doc_id=doc_id, body=stored.model_dump(mode="json"),
                     account_id=order.account_id, correlation_id=order.correlation_id)
        append_event(conn, self.runtime, event_type="TCAReportCreated", aggregate_id=order.order_id,
                     payload={"report_id": doc_id,
                              "implementation_shortfall_bps": str(stored.implementation_shortfall_bps),
                              "fee_amount": str(stored.fee_amount)},
                     correlation_id=order.correlation_id)
        return stored

    def on_order_done(self, conn: Connection, envelope: EventEnvelope) -> None:
        order = self.oms.get(conn, envelope.aggregate_id)
        try:
            self.analyse_order(conn, order, self.oms.fills(conn, order.order_id))
        except PlatformError as exc:
            # TCA is a derived report; its failure must not block settlement. Record why it is missing.
            append_audit(conn, self.runtime, actor="svc.tca", actor_role="tca", action="tca.analyse",
                         object_type="order", object_id=order.order_id, outcome="UNAVAILABLE",
                         correlation_id=order.correlation_id, payload={"code": exc.code, "message": exc.message})

    def get(self, conn: Connection, report_id: str) -> Dict[str, Any]:
        return get_document(conn, "tca_report", report_id)

    def list(self, conn: Connection, *, account_id: Optional[str] = None) -> List[Dict[str, Any]]:
        return list_documents(conn, "tca_report", account_id=account_id)


def register_consumers(
    dispatcher: OutboxDispatcher,
    *,
    runtime: Runtime,
    oms: OrderManagementSystem,
    ledger: LedgerService,
    reservations: Reservations,
    market: MarketDataService,
    tca: TCAService,
    surveillance: SurveillanceService,
) -> None:
    def post_fill(conn: Connection, envelope: EventEnvelope) -> None:
        fill = Fill.model_validate(envelope.payload["fill"])
        instrument = market.instrument(fill.instrument_id)
        ledger.post_fill(conn, fill, instrument, portfolio_id=envelope.payload["portfolio_id"],
                         correlation_id=envelope.correlation_id)

    def consume_reservation(conn: Connection, envelope: EventEnvelope) -> None:
        fill = Fill.model_validate(envelope.payload["fill"])
        order = oms.get(conn, fill.order_id)
        reservations.consume(conn, order_ref=order.order_id, bucket=notional_bucket(order.account_id),
                             amount_minor=to_minor(fill.gross_amount))
        reservations.consume(conn, order_ref=order.order_id,
                             bucket=cash_bucket(order.portfolio_id, fill.settlement_currency),
                             amount_minor=to_minor(fill.gross_amount + fill.fee_amount))

    def release_reservation(conn: Connection, envelope: EventEnvelope) -> None:
        # Only a verified terminal outcome releases what is still held.
        reservations.release(conn, order_ref=envelope.aggregate_id)

    dispatcher.register("ledger", ["FillRecorded"], post_fill)
    dispatcher.register("reservations.consume", ["FillRecorded"], consume_reservation)
    dispatcher.register("reservations.release", TERMINAL_EVENTS, release_reservation)
    dispatcher.register("tca", ["OrderFilled", "OrderCancelled"], tca.on_order_done)
    dispatcher.register("surveillance", TERMINAL_EVENTS, surveillance.on_order_terminal)
