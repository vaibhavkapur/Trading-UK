"""High-level OANDA v20 practice FX trading engine facade."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from oanda_engine.audit import AuditStore
from oanda_engine.config import EngineConfig
from oanda_engine.instruments import InstrumentCatalog
from oanda_engine.models import (
    AccountSnapshot,
    ExposureReport,
    OrderIntent,
    OrderResult,
    PnLAttribution,
    ReconciliationReport,
    TransactionEvent,
)
from oanda_engine.portfolio import PortfolioLedger
from oanda_engine.risk import PreTradeRiskEngine
from oanda_engine.streams import StreamCoordinator
from oanda_engine.transport import OandaTransport, create_transport
from oanda_engine.types import (
    OrderStatus,
    StreamDisconnectedError,
    parse_rfc3339,
)


def _new_corr_id(prefix: str = "corr") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


class OandaTradingEngine:
    """Practice-only FX order and portfolio engine with stream reconciliation and auditability."""

    def __init__(
        self,
        config: EngineConfig,
        *,
        transport: Optional[OandaTransport] = None,
        audit_jsonl_path: Optional[Path] = None,
        audit_sqlite_path: Optional[Path] = None,
    ) -> None:
        self.config = config
        self.transport: OandaTransport = transport or create_transport(config)
        self.catalog = InstrumentCatalog()
        self.streams = StreamCoordinator(
            heartbeat_timeout_seconds=config.risk_limits.heartbeat_timeout_seconds,
            max_quote_age_seconds=config.risk_limits.max_quote_age_seconds,
            require_fresh_quote_after_recovery=config.execution.require_fresh_quote_after_recovery,
            block_orders_on_disconnect=config.execution.block_orders_on_stream_disconnect,
        )
        self.ledger = PortfolioLedger(
            account_id=config.account_id,
            home_currency=config.home_currency,
            account_mode=config.account_mode,
            catalog=self.catalog,
            risk_limits=config.risk_limits,
            financing_settings=config.financing,
        )
        self.risk = PreTradeRiskEngine(
            config=config,
            catalog=self.catalog,
            streams=self.streams,
            ledger=self.ledger,
        )
        self.audit = AuditStore(
            config_version=config.config_version,
            account_id=config.account_id,
            jsonl_path=audit_jsonl_path,
            sqlite_path=audit_sqlite_path,
        )
        self._bootstrapped = False

    async def bootstrap(self, *, now: Optional[datetime] = None, correlation_id: Optional[str] = None) -> AccountSnapshot:
        """Discover instruments and load the initial practice account snapshot."""
        corr = correlation_id or _new_corr_id("boot")
        ts = parse_rfc3339(now) if now else datetime.now(timezone.utc)

        instruments_payload = await self.transport.get_instruments()
        self.catalog = InstrumentCatalog.from_v20_payload(instruments_payload)
        self.ledger.catalog = self.catalog
        self.risk = PreTradeRiskEngine(
            config=self.config,
            catalog=self.catalog,
            streams=self.streams,
            ledger=self.ledger,
        )

        snapshot = await self.transport.get_account_snapshot()
        self.ledger.load_snapshot(snapshot)
        self.streams.mark_connected(now=ts, last_transaction_id=snapshot.last_transaction_id)
        self._bootstrapped = True

        self.audit.record(
            timestamp=ts,
            event_type="BOOTSTRAP",
            correlation_id=corr,
            outcome="OK",
            details={
                "config": self.config.safe_summary(),
                "instrument_count": len(self.catalog.list_instruments()),
                "balance": snapshot.balance,
                "last_transaction_id": snapshot.last_transaction_id,
            },
        )
        return snapshot

    async def consume_pricing_stream(
        self,
        instruments: Sequence[str],
        *,
        max_events: Optional[int] = None,
        now: Optional[datetime] = None,
        correlation_id: Optional[str] = None,
    ) -> dict[str, int]:
        """Consume HTTP pricing stream chunks, handling heartbeats and disconnects safely."""
        corr = correlation_id or _new_corr_id("px")
        counts = {"prices": 0, "heartbeats": 0, "disconnected": 0}
        try:
            async for chunk in self.transport.stream_pricing(instruments):
                kind, _ = self.streams.ingest_pricing_chunk(chunk)
                if kind == "PRICE":
                    counts["prices"] += 1
                elif kind == "HEARTBEAT":
                    counts["heartbeats"] += 1
                if max_events is not None and (counts["prices"] + counts["heartbeats"]) >= max_events:
                    break
        except StreamDisconnectedError as exc:
            counts["disconnected"] = 1
            self.streams.mark_disconnected(stream_name="pricing", reason=str(exc))
            self.audit.record(
                timestamp=parse_rfc3339(now) if now else datetime.now(timezone.utc),
                event_type="STREAM_DISCONNECT",
                correlation_id=corr,
                outcome="DISCONNECTED",
                details={"stream": "pricing", "reason": str(exc)},
            )
        return counts

    async def consume_transaction_stream(
        self,
        *,
        max_events: Optional[int] = None,
        now: Optional[datetime] = None,
        correlation_id: Optional[str] = None,
    ) -> dict[str, int]:
        """Consume HTTP transaction stream chunks with strict transaction-ID deduplication."""
        corr = correlation_id or _new_corr_id("tx")
        counts = {"applied": 0, "duplicates": 0, "heartbeats": 0, "disconnected": 0}
        try:
            async for chunk in self.transport.stream_transactions():
                kind, payload = self.streams.ingest_transaction_chunk(chunk)
                if kind == "HEARTBEAT":
                    counts["heartbeats"] += 1
                elif kind == "TRANSACTION":
                    tx: TransactionEvent = payload
                    applied = self.ledger.apply_transaction(tx, quotes=self.streams.quotes)
                    if applied:
                        counts["applied"] += 1
                    else:
                        counts["duplicates"] += 1
                    self.audit.record(
                        timestamp=tx.time,
                        event_type="TRANSACTION_STREAM_EVENT",
                        correlation_id=corr,
                        outcome="APPLIED" if applied else "DUPLICATE_IGNORED",
                        details={
                            "transaction_id": tx.transaction_id,
                            "tx_type": tx.tx_type,
                            "instrument": tx.instrument,
                            "units": tx.units,
                            "price": tx.price,
                            "pl": tx.pl,
                            "financing": tx.financing,
                            "balance_after": self.ledger.balance,
                        },
                    )
                if max_events is not None and (
                    counts["applied"] + counts["duplicates"] + counts["heartbeats"]
                ) >= max_events:
                    break
        except StreamDisconnectedError as exc:
            counts["disconnected"] = 1
            self.streams.mark_disconnected(stream_name="transactions", reason=str(exc))
            self.audit.record(
                timestamp=parse_rfc3339(now) if now else datetime.now(timezone.utc),
                event_type="STREAM_DISCONNECT",
                correlation_id=corr,
                outcome="DISCONNECTED",
                details={"stream": "transactions", "reason": str(exc)},
            )
        return counts

    def simulate_disconnect(
        self,
        *,
        stream_name: str = "all",
        reason: str = "Transport connection lost",
        now: Optional[datetime] = None,
        correlation_id: Optional[str] = None,
    ) -> None:
        corr = correlation_id or _new_corr_id("disc")
        ts = parse_rfc3339(now) if now else datetime.now(timezone.utc)
        self.streams.mark_disconnected(stream_name=stream_name, reason=reason)
        self.audit.record(
            timestamp=ts,
            event_type="STREAM_DISCONNECT",
            correlation_id=corr,
            outcome="ORDERS_BLOCKED",
            details={"stream": stream_name, "reason": reason, "cursor": self.ledger.last_transaction_id},
        )

    async def reconcile_and_recover(
        self,
        *,
        now: Optional[datetime] = None,
        correlation_id: Optional[str] = None,
    ) -> ReconciliationReport:
        """Recover from disconnect/gap via `lastTransactionID` catch-up and snapshot reconciliation.

        Note: Order placement remains gated until a fresh tradeable quote arrives at or after
        `reconciled_at` when `require_fresh_quote_after_recovery=True`.
        """
        corr = correlation_id or _new_corr_id("rec")
        ts = parse_rfc3339(now) if now else datetime.now(timezone.utc)
        prev_cursor = self.ledger.last_transaction_id

        self.streams.begin_recovery()
        raw_txs, remote_last_id = await self.transport.get_transactions_since_id(prev_cursor)

        applied = 0
        duplicates = 0
        for raw_tx in sorted(raw_txs, key=lambda item: int(item["id"])):
            tx = TransactionEvent.from_v20(raw_tx)
            if self.ledger.apply_transaction(tx, quotes=self.streams.quotes):
                applied += 1
            else:
                duplicates += 1

        snapshot = await self.transport.get_account_snapshot()
        effective_last_id = str(max(int(self.ledger.last_transaction_id), int(remote_last_id), int(snapshot.last_transaction_id)))

        report = self.ledger.reconcile_snapshot(
            snapshot,
            correlation_id=corr,
            reconciled_at=ts,
            previous_transaction_id=prev_cursor,
            fetched_count=len(raw_txs),
            applied_count=applied,
            duplicate_count=duplicates,
        )
        if report.in_sync:
            self.streams.mark_reconciled(reconciled_at=ts, last_transaction_id=effective_last_id)
        else:
            # Keep reconciliation gate closed if balances/cursors do not reconcile!
            self.streams.mark_disconnected(
                stream_name="all",
                reason="; ".join(report.discrepancies),
            )

        self.audit.record(
            timestamp=ts,
            event_type="RECONCILIATION",
            correlation_id=corr,
            outcome="IN_SYNC" if report.in_sync else "DISCREPANCY",
            details={
                "previous_transaction_id": prev_cursor,
                "new_transaction_id": report.new_transaction_id,
                "fetched_count": report.fetched_count,
                "applied_count": report.applied_count,
                "duplicate_count": report.duplicate_count,
                "snapshot_balance": report.snapshot_balance,
                "ledger_balance": report.ledger_balance,
                "balance_diff": report.balance_diff,
                "discrepancies": list(report.discrepancies),
            },
        )
        return report

    def ingest_quote(self, raw_quote: Mapping[str, Any]) -> None:
        self.streams.ingest_pricing_chunk(raw_quote)

    async def submit_order(
        self,
        intent: OrderIntent,
        *,
        now: Optional[datetime] = None,
        reconcile_before_retry: bool = True,
    ) -> OrderResult:
        """Validate pre-trade controls, guard against duplicate retries, and submit a practice order."""
        ts = parse_rfc3339(now) if now else datetime.now(timezone.utc)
        corr = intent.correlation_id or _new_corr_id("ord")

        # Ambiguous retry guard: if this client_order_id already filled (locally or after sinceid sync),
        # never send a duplicate order.
        if intent.client_order_id:
            existing = self.ledger.get_fill_by_client_order_id(intent.client_order_id)
            if existing is None and reconcile_before_retry:
                raw_txs, _ = await self.transport.get_transactions_since_id(self.ledger.last_transaction_id)
                for raw_tx in raw_txs:
                    tx = TransactionEvent.from_v20(raw_tx)
                    self.ledger.apply_transaction(tx, quotes=self.streams.quotes)
                existing = self.ledger.get_fill_by_client_order_id(intent.client_order_id)
            if existing is not None:
                res = OrderResult(
                    status=OrderStatus.ALREADY_FILLED,
                    correlation_id=corr,
                    client_order_id=intent.client_order_id,
                    instrument=intent.instrument,
                    requested_units=intent.units,
                    filled_units=existing.units,
                    fill_price=existing.price,
                    transaction_id=existing.transaction_id,
                    realised_pl_home=existing.pl,
                    reconciled_existing=True,
                )
                self.audit.record(
                    timestamp=ts,
                    event_type="ORDER_RETRY_DEDUP",
                    correlation_id=corr,
                    outcome="ALREADY_FILLED",
                    details={
                        "client_order_id": intent.client_order_id,
                        "transaction_id": existing.transaction_id,
                        "instrument": intent.instrument,
                        "units": existing.units,
                    },
                )
                return res

        decision = self.risk.evaluate(intent, now=ts)
        if not decision.allowed:
            result = OrderResult(
                status=OrderStatus.REJECTED,
                correlation_id=corr,
                client_order_id=intent.client_order_id,
                instrument=intent.instrument,
                requested_units=intent.units,
                rejection_code=decision.code,
                rejection_reason=decision.reason,
            )
            self.audit.record(
                timestamp=ts,
                event_type="ORDER_REJECTED",
                correlation_id=corr,
                outcome=decision.code,
                details={
                    "instrument": intent.instrument,
                    "units": intent.units,
                    "client_order_id": intent.client_order_id,
                    "reason": decision.reason,
                },
            )
            return result

        response = await self.transport.create_order(intent, now=ts)
        order_tx_raw = response.get("orderCreateTransaction")
        fill_tx_raw = response.get("orderFillTransaction")

        if order_tx_raw:
            self.streams.ingest_transaction_chunk(order_tx_raw)
            self.ledger.apply_transaction(
                TransactionEvent.from_v20(order_tx_raw), quotes=self.streams.quotes
            )
        if fill_tx_raw:
            self.streams.ingest_transaction_chunk(fill_tx_raw)
            fill_tx = TransactionEvent.from_v20(fill_tx_raw)
            self.ledger.apply_transaction(fill_tx, quotes=self.streams.quotes)
            result = OrderResult(
                status=OrderStatus.FILLED,
                correlation_id=corr,
                client_order_id=intent.client_order_id,
                instrument=intent.instrument,
                requested_units=intent.units,
                filled_units=fill_tx.units,
                fill_price=fill_tx.price,
                transaction_id=fill_tx.transaction_id,
                realised_pl_home=fill_tx.pl,
            )
        else:
            result = OrderResult(
                status=OrderStatus.PENDING,
                correlation_id=corr,
                client_order_id=intent.client_order_id,
                instrument=intent.instrument,
                requested_units=intent.units,
                transaction_id=str(response.get("lastTransactionID", "")),
            )

        self.audit.record(
            timestamp=ts,
            event_type="ORDER_SUBMITTED",
            correlation_id=corr,
            outcome=result.status.value,
            details={
                "instrument": intent.instrument,
                "units": intent.units,
                "fill_price": result.fill_price,
                "transaction_id": result.transaction_id,
                "realised_pl_home": result.realised_pl_home,
                "balance_after": self.ledger.balance,
            },
        )
        return result

    def exposure_report(self, *, now: Optional[datetime] = None) -> ExposureReport:
        ts = parse_rfc3339(now) if now else datetime.now(timezone.utc)
        return self.ledger.compute_exposure(as_of=ts, quotes=self.streams.quotes)

    def pnl_attribution(self, *, now: Optional[datetime] = None) -> PnLAttribution:
        ts = parse_rfc3339(now) if now else datetime.now(timezone.utc)
        return self.ledger.compute_pnl_attribution(as_of=ts, quotes=self.streams.quotes)

    def estimate_daily_financing(self, *, now: Optional[datetime] = None) -> dict[str, Decimal]:
        ts = parse_rfc3339(now) if now else datetime.now(timezone.utc)
        return self.ledger.estimate_daily_financing(as_of=ts, quotes=self.streams.quotes)
