"""Top-level TradingEngine coordinating session, contracts, market data, risk, OMS, and portfolio."""

from __future__ import annotations

from decimal import Decimal
import time
from typing import Any, Dict, List, Optional, Tuple
import uuid

from ib_engine.bridge import BridgeEvent, TwsCallbackBridge
from ib_engine.broker import BrokerDisconnectedError, BrokerTransport
from ib_engine.clock import Clock, SystemClock, format_utc
from ib_engine.config import EngineConfig
from ib_engine.contracts import (
    ContractResolutionError,
    ContractResolver,
    load_contracts_fixture,
)
from ib_engine.journal import ExecutionJournal
from ib_engine.market_data import MarketDataManager, load_quotes_fixture
from ib_engine.models import (
    BrokerOpenOrder,
    BrokerPosition,
    CommissionRecord,
    ContractQuery,
    ContractSpec,
    ExecutionReport,
    NormalizedQuote,
    OrderIntent,
    OrderRecord,
    OrderStatus,
    RawQuote,
    ReconciliationReport,
    RiskDecision,
    SessionState,
)
from ib_engine.oms import OrderManagementSystem
from ib_engine.pacing import PacingController
from ib_engine.portfolio import PaperPortfolio
from ib_engine.risk import PreTradeRiskEngine
from ib_engine.session import SessionStateMachine, SessionTransitionEvent
from ib_engine.simulator import LocalExchangeSimulator
from ib_engine.tws_adapter import TwsPaperTransport


class TradingEngine:
    """Event-driven Interactive Brokers execution engine with offline simulator default."""

    def __init__(
        self,
        config: EngineConfig,
        *,
        transport: Optional[BrokerTransport] = None,
        clock: Optional[Clock] = None,
        contracts: Optional[List[ContractSpec]] = None,
        quotes: Optional[List[RawQuote]] = None,
        auto_fill: bool = False,
        sleep_on_reconnect: bool = False,
    ) -> None:
        config.validate()
        self.config = config
        self.clock: Clock = clock or SystemClock()
        self._sleep_on_reconnect = sleep_on_reconnect

        self.journal = ExecutionJournal(
            config.journal_path,
            config_version=config.config_version,
            clock=self.clock,
        )
        self.journal.record_event("engine_initialized", config.safe_summary(), correlation_id="system")

        loaded_contracts = contracts
        if loaded_contracts is None and config.contracts_path:
            loaded_contracts = load_contracts_fixture(config.contracts_path)

        self.resolver = ContractResolver(loaded_contracts or (), clock=self.clock)
        self.market_data = MarketDataManager(
            config.market_data,
            clock=self.clock,
            max_lines=config.pacing.max_market_data_lines,
        )
        self.pacing = PacingController(config.pacing, clock=self.clock)
        self.session = SessionStateMachine(
            client_id=config.session.client_id,
            account_id=config.session.account_id,
            starting_order_id=config.session.starting_order_id,
            clock=self.clock,
            on_transition=self._on_session_transition,
        )
        self.portfolio = PaperPortfolio(
            base_currency=config.base_currency,
            initial_cash=config.initial_cash,
            clock=self.clock,
        )
        self.risk = PreTradeRiskEngine(
            config.risk,
            config.fees,
            self.resolver,
            self.market_data,
        )
        self.oms = OrderManagementSystem(
            client_id=config.session.client_id,
            config_version=config.config_version,
            journal=self.journal,
            clock=self.clock,
        )

        if transport is not None:
            self.transport = transport
        elif config.mode == "simulator":
            self.transport = LocalExchangeSimulator(
                account_id=config.session.account_id,
                starting_order_id=config.session.starting_order_id,
                initial_cash=config.initial_cash,
                fees=config.fees,
                clock=self.clock,
                auto_fill=auto_fill,
            )
        else:
            self.transport = TwsPaperTransport(config.tws, account_id=config.session.account_id)

        self.bridge = TwsCallbackBridge()
        self._wire_bridge_handlers()
        self.transport.bind_callbacks(self.bridge)

        # Seed fixture quotes into local simulator if applicable
        loaded_quotes = quotes
        if loaded_quotes is None and config.quotes_path and isinstance(self.transport, LocalExchangeSimulator):
            loaded_quotes = load_quotes_fixture(config.quotes_path)
        if loaded_quotes and isinstance(self.transport, LocalExchangeSimulator):
            for q in loaded_quotes:
                self.transport.seed_quote(q)

        # Transient buffers used during broker snapshot requests / reconciliation
        self._snapshot_open_orders: List[BrokerOpenOrder] = []
        self._snapshot_executions: List[ExecutionReport] = []
        self._snapshot_positions: List[BrokerPosition] = []
        self._snapshot_cash: Dict[str, Decimal] = {}
        self._latest_reconciliation: Optional[ReconciliationReport] = None
        self._reconnect_count = 0

    def _wire_bridge_handlers(self) -> None:
        self.bridge.subscribe("next_valid_id", self._handle_next_valid_id)
        self.bridge.subscribe("managed_accounts", self._handle_managed_accounts)
        self.bridge.subscribe("connection_closed", self._handle_connection_closed)
        self.bridge.subscribe("error", self._handle_error)
        self.bridge.subscribe("tick_quote", self._handle_tick_quote)
        self.bridge.subscribe("open_order", self._handle_open_order)
        self.bridge.subscribe("order_status", self._handle_order_status)
        self.bridge.subscribe("exec_details", self._handle_exec_details)
        self.bridge.subscribe("commission_report", self._handle_commission_report)
        self.bridge.subscribe("position", self._handle_position)
        self.bridge.subscribe("account_cash", self._handle_account_cash)

    # --- Lifecycle & Reconnect ---

    def connect(self, *, correlation_id: str = "session-connect") -> None:
        """Connect transport, perform TWS handshake, and enter READY state."""
        if self.session.state == SessionState.DISCONNECTED:
            self.session.transition(SessionState.CONNECTING, "initial_connect")
        elif self.session.state == SessionState.RECONNECTING:
            self.session.transition(SessionState.CONNECTING, "reconnect_attempt")

        self.session.transition(SessionState.HANDSHAKING, "awaiting_next_valid_id")
        try:
            self.transport.connect(self.session.client_id)
        except Exception as exc:
            self.session.transition(SessionState.RECONNECTING, f"connect_failed:{exc}")
            raise

        # If transport emitted next_valid_id synchronously (simulator), session may already be READY/RECONCILING
        if self.session.state == SessionState.HANDSHAKING:
            self.session.transition(SessionState.READY, "handshake_complete")

        self.journal.record_event("session_connected", self.session.snapshot(), correlation_id=correlation_id)

    def disconnect(self, reason: str = "client_shutdown") -> None:
        self.transport.disconnect(reason)
        if self.session.state not in (SessionState.DISCONNECTED, SessionState.SHUTDOWN):
            self.session.transition(SessionState.DISCONNECTED, reason)

    def shutdown(self) -> None:
        if self.transport.is_connected():
            self.transport.disconnect("shutdown")
        if self.session.state != SessionState.SHUTDOWN:
            self.session.transition(SessionState.SHUTDOWN, "engine_shutdown")
        self.journal.close()

    def reconnect(self, *, correlation_id: Optional[str] = None) -> Dict[str, Any]:
        """Reconnect with exponential backoff, reconcile uncertain orders & executions, then resume READY."""
        corr = correlation_id or f"reconnect-{uuid.uuid4().hex[:8]}"
        if self.session.state == SessionState.READY and self.transport.is_connected():
            return {"reconnected": False, "reason": "already_ready"}

        if self.session.state in (SessionState.DISCONNECTED, SessionState.DEGRADED):
            self.session.transition(SessionState.RECONNECTING, "reconnect_requested")

        max_attempts = self.config.session.reconnect_max_attempts
        base_delay = self.config.session.reconnect_base_delay_seconds
        max_delay = self.config.session.reconnect_max_delay_seconds

        connected = False
        attempts = 0
        last_error = ""

        for attempt in range(1, max_attempts + 1):
            attempts = attempt
            if self.session.state == SessionState.RECONNECTING:
                self.session.transition(SessionState.CONNECTING, f"reconnect_attempt_{attempt}")
            self.session.transition(SessionState.HANDSHAKING, f"reconnect_handshake_{attempt}")
            try:
                self.transport.connect(self.session.client_id)
                connected = True
                break
            except Exception as exc:
                last_error = str(exc)
                self.session.transition(SessionState.RECONNECTING, f"attempt_{attempt}_failed:{last_error}")
                delay = min(max_delay, base_delay * (2 ** (attempt - 1)))
                self.journal.record_event(
                    "reconnect_backoff",
                    {"attempt": attempt, "delay_seconds": delay, "error": last_error},
                    correlation_id=corr,
                )
                if self._sleep_on_reconnect:
                    time.sleep(delay)

        if not connected:
            self.session.transition(SessionState.DEGRADED, f"reconnect_exhausted:{last_error}")
            return {"reconnected": False, "attempts": attempts, "error": last_error}

        # Enter RECONCILING before allowing any new order submissions
        if self.session.state == SessionState.HANDSHAKING:
            self.session.transition(SessionState.RECONCILING, "post_reconnect_reconciliation")
        elif self.session.state == SessionState.READY:
            self.session.transition(SessionState.RECONCILING, "post_reconnect_reconciliation")

        uncertain_before = {o.intent_id for o in self.oms.uncertain_orders()}

        self._snapshot_open_orders.clear()
        self._snapshot_executions.clear()
        self._snapshot_positions.clear()
        self._snapshot_cash.clear()

        self.pacing.acquire_or_raise()
        self.transport.req_open_orders()
        self.pacing.acquire_or_raise()
        self.transport.req_executions(req_id=9100 + self._reconnect_count)
        self.pacing.acquire_or_raise()
        self.transport.req_positions()
        self.pacing.acquire_or_raise()
        self.transport.req_account_summary()

        # Re-subscribe active market data lines
        for sub in self.market_data.active_subscriptions():
            self.pacing.acquire_or_raise()
            self.transport.req_market_data(sub.req_id, sub.contract)

        uncertain_summary = self.oms.reconcile_uncertain_orders(
            self._snapshot_open_orders,
            self._snapshot_executions,
        )
        # Include orders that transitioned from SUBMIT_UNCERTAIN -> active/filled via snapshot callbacks
        recovered_set = set(uncertain_summary["recovered"])
        for intent_id in uncertain_before:
            rec = self.oms.get_by_intent(intent_id)
            if rec is not None and rec.status in (
                OrderStatus.SUBMITTED,
                OrderStatus.PARTIALLY_FILLED,
                OrderStatus.FILLED,
            ):
                recovered_set.add(intent_id)
        uncertain_summary["recovered"] = sorted(recovered_set)
        portfolio_report = self.portfolio.reconcile(
            broker_positions=self._snapshot_positions,
            broker_cash=self._snapshot_cash,
            correlation_id=corr,
        )
        self._latest_reconciliation = portfolio_report
        self.journal.record_reconciliation(portfolio_report)

        self.session.transition(SessionState.READY, "reconciliation_complete")
        self._reconnect_count += 1
        summary = {
            "reconnected": True,
            "attempts": attempts,
            "generation": self.session.generation,
            "next_valid_order_id": self.session.next_valid_order_id,
            "uncertain_reconciliation": uncertain_summary,
            "portfolio_reconciliation": portfolio_report.to_dict(),
        }
        self.journal.record_event("reconnect_completed", summary, correlation_id=corr)
        return summary

    # --- Contracts & Market Data ---

    def resolve_contract(self, query: ContractQuery) -> ContractSpec:
        return self.resolver.resolve(query)

    def subscribe_market_data(self, contract: ContractSpec) -> int:
        req_id = self.market_data.subscribe(contract)
        if self.transport.is_connected():
            self.pacing.acquire_or_raise()
            self.transport.req_market_data(req_id, contract)
        return req_id

    def ingest_quote(self, raw_quote: RawQuote) -> NormalizedQuote:
        contract = self.resolver.get_by_con_id(raw_quote.con_id)
        return self.market_data.on_quote(raw_quote, contract)

    # --- Order Submission & Cancel ---

    def submit_order(self, intent: OrderIntent) -> Tuple[OrderRecord, RiskDecision]:
        """Validate, risk-check, pace, allocate orderId, and submit an OrderIntent."""
        self.journal.record_event("order_intent_received", intent.to_dict(), correlation_id=intent.correlation_id)

        # 1. Guard idempotency / uncertain submissions before doing anything else
        self.oms.check_intent_submittable(intent.intent_id)

        # 2. Resolve contract unambiguously
        try:
            contract = self.resolver.resolve(intent.contract_query)
        except ContractResolutionError as exc:
            decision = RiskDecision(
                approved=False,
                correlation_id=intent.correlation_id,
                intent_id=intent.intent_id,
                reasons=(f"CONTRACT_RESOLUTION_BLOCKED: {exc}",),
                checks={"contract_resolution": "FAIL"},
            )
            rec = self.oms.record_rejected_intent(intent, None, decision.reasons[0])
            self.journal.record_event("risk_decision", decision.to_dict(), correlation_id=intent.correlation_id)
            return rec, decision

        # 3. Pre-trade risk controls (session state, permissions, stale-quote gate, tick, collar, notional, cash)
        decision = self.risk.evaluate(
            intent=intent,
            contract=contract,
            session_state=self.session.state,
            open_order_count=len(self.oms.open_orders()),
            current_position_qty=self.portfolio.get_position_qty(contract.con_id),
            available_cash_by_ccy=self.portfolio.cash_balances(),
        )
        self.journal.record_event("risk_decision", decision.to_dict(), correlation_id=intent.correlation_id)

        if not decision.approved:
            rec = self.oms.record_rejected_intent(intent, contract, "; ".join(decision.reasons))
            return rec, decision

        # 4. Pacing limit check
        self.pacing.acquire_or_raise()

        # 5. Allocate monotonic orderId & persist PENDING_SUBMIT before touching transport
        order_id = self.session.allocate_order_id()
        rec = self.oms.register_pending_order(intent, contract, order_id)

        # 6. Transmit to broker transport; handle mid-flight disconnects as SUBMIT_UNCERTAIN
        try:
            self.transport.place_order(
                order_id=order_id,
                contract=contract,
                side=intent.side,
                order_type=intent.order_type,
                quantity=intent.quantity,
                limit_price=intent.limit_price,
                tif=intent.tif,
                order_ref=intent.intent_id,
            )
        except BrokerDisconnectedError as exc:
            self.oms.mark_order_uncertain(order_id, f"Transport disconnected during submission: {exc}")
            if self.session.state == SessionState.READY:
                self.session.transition(SessionState.RECONNECTING, f"submit_disconnect:{exc}")

        return rec, decision

    def cancel_order(self, order_id: int) -> OrderRecord:
        """Request cancellation of an active order."""
        rec = self.oms.mark_pending_cancel(order_id)
        if not self.transport.is_connected():
            raise BrokerDisconnectedError("Cannot send cancel while disconnected.")
        self.pacing.acquire_or_raise()
        self.transport.cancel_order(order_id)
        return rec

    def reconcile_portfolio(self, *, correlation_id: Optional[str] = None) -> ReconciliationReport:
        """Request broker positions & cash and reconcile against local paper portfolio."""
        corr = correlation_id or f"reconcile-{uuid.uuid4().hex[:8]}"
        self._snapshot_positions.clear()
        self._snapshot_cash.clear()
        self.pacing.acquire_or_raise()
        self.transport.req_positions()
        self.pacing.acquire_or_raise()
        self.transport.req_account_summary()

        report = self.portfolio.reconcile(
            broker_positions=self._snapshot_positions,
            broker_cash=self._snapshot_cash,
            correlation_id=corr,
        )
        self._latest_reconciliation = report
        self.journal.record_reconciliation(report)
        self.journal.record_event("portfolio_reconciliation", report.to_dict(), correlation_id=corr)
        return report

    # --- Status & Snapshots for Audit Dashboard ---

    def health_snapshot(self) -> Dict[str, Any]:
        return {
            "timestamp": format_utc(self.clock.now()),
            "config": self.config.safe_summary(),
            "session": self.session.snapshot(),
            "pacing": self.pacing.metrics(),
            "oms": {
                "total_orders": len(self.oms.all_orders()),
                "open_orders": len(self.oms.open_orders()),
                "uncertain_orders": len(self.oms.uncertain_orders()),
                "executions": len(self.oms.all_executions()),
                "duplicate_executions_suppressed": self.oms.duplicate_executions_suppressed,
                "duplicate_submissions_blocked": self.oms.duplicate_submissions_blocked,
            },
            "market_data": {
                "active_subscriptions": len(self.market_data.active_subscriptions()),
            },
            "reconnect_count": self._reconnect_count,
            "latest_reconciliation_matched": (
                self._latest_reconciliation.matched if self._latest_reconciliation else None
            ),
        }

    def portfolio_snapshot(self) -> Dict[str, Any]:
        quotes = {
            c.con_id: q
            for c in self.resolver.all_contracts()
            if (q := self.market_data.get_latest_quote(c.con_id)) is not None
        }
        return self.portfolio.snapshot(quotes)

    # --- Internal Event Handlers ---

    def _on_session_transition(self, event: SessionTransitionEvent) -> None:
        self.journal.record_event("session_transition", event.to_dict(), correlation_id="session")

    def _handle_next_valid_id(self, event: BridgeEvent) -> None:
        order_id = int(event.payload["order_id"])
        self.session.on_next_valid_id(order_id)

    def _handle_managed_accounts(self, event: BridgeEvent) -> None:
        self.session.set_managed_accounts(list(event.payload["accounts"]))

    def _handle_connection_closed(self, event: BridgeEvent) -> None:
        reason = str(event.payload.get("reason", "connection_closed"))
        self.oms.mark_all_pending_uncertain(f"Connection closed while pending: {reason}")
        if self.session.state in (SessionState.READY, SessionState.HANDSHAKING, SessionState.RECONCILING):
            self.session.transition(SessionState.RECONNECTING, reason)

    def _handle_error(self, event: BridgeEvent) -> None:
        code = int(event.payload["error_code"])
        category = str(event.payload["category"])
        req_id = int(event.payload["req_id"])
        msg = str(event.payload["error_string"])

        self.journal.record_event("broker_error", event.payload, correlation_id=f"req-{req_id}")

        if category == "PACING_VIOLATION":
            self.pacing.on_pacing_violation(backoff_seconds=1.0)
            if req_id > 0:
                self.oms.mark_order_uncertain(req_id, f"Pacing violation ({code}): {msg}")
        elif category == "CONNECTIVITY_LOST":
            self.oms.mark_all_pending_uncertain(f"IB connectivity lost ({code}): {msg}")
        elif category == "ORDER_REJECTED" and req_id > 0:
            self.oms.on_order_status(
                order_id=req_id,
                status=OrderStatus.REJECTED,
                filled=Decimal("0"),
                remaining=Decimal("0"),
                avg_fill_price_quote=Decimal("0"),
                perm_id=0,
                reason=f"IB error {code}: {msg}",
            )

    def _handle_tick_quote(self, event: BridgeEvent) -> None:
        raw_quote: RawQuote = event.payload["quote"]
        try:
            contract = self.resolver.get_by_con_id(raw_quote.con_id)
            self.market_data.on_quote(raw_quote, contract)
        except Exception as exc:
            self.journal.record_event(
                "quote_rejected",
                {"con_id": raw_quote.con_id, "error": str(exc)},
                correlation_id="market-data",
            )

    def _handle_open_order(self, event: BridgeEvent) -> None:
        open_order: BrokerOpenOrder = event.payload["open_order"]
        self._snapshot_open_orders.append(open_order)
        self.oms.on_open_order(open_order)

    def _handle_order_status(self, event: BridgeEvent) -> None:
        self.oms.on_order_status(
            order_id=int(event.payload["order_id"]),
            status=event.payload["status"],
            filled=event.payload["filled"],
            remaining=event.payload["remaining"],
            avg_fill_price_quote=event.payload["avg_fill_price_quote"],
            perm_id=int(event.payload["perm_id"]),
            reason=str(event.payload.get("reason", "")),
        )

    def _handle_exec_details(self, event: BridgeEvent) -> None:
        execution: ExecutionReport = event.payload["execution"]
        self._snapshot_executions.append(execution)
        is_new, _ = self.oms.on_execution(execution)
        if is_new:
            self.portfolio.apply_execution(execution)

    def _handle_commission_report(self, event: BridgeEvent) -> None:
        report: CommissionRecord = event.payload["report"]
        applied = self.oms.on_commission(report)
        if applied:
            self.portfolio.apply_commission(report)

    def _handle_position(self, event: BridgeEvent) -> None:
        pos: BrokerPosition = event.payload["position"]
        self._snapshot_positions.append(pos)

    def _handle_account_cash(self, event: BridgeEvent) -> None:
        ccy = str(event.payload["currency"]).upper()
        bal: Decimal = event.payload["cash_balance"]
        self._snapshot_cash[ccy] = bal
