"""Two-step execution engine with deal-reference confirmation and reconciliation."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Dict, List, Optional

from .broker import BrokerTransport, ClosePositionRequest, OpenPositionRequest
from .catalogue import InstrumentCatalogue
from .config import EngineConfig
from .errors import ConfirmationError, TransportTimeoutError
from .exposure import ExposureCalculator, PortfolioExposureSummary
from .risk import RiskGuard
from .store import ExecutionStore
from .streaming import MockLightstreamerClient, SleepFn
from .types import (
    AccountState,
    ClockFn,
    DealConfirmation,
    DealStatus,
    ExecutionResult,
    OrderAction,
    OrderIntent,
    Position,
    PositionStatus,
    format_utc,
    quantize_money,
    utc_now,
)


class ExecutionService:
    """Orchestrates pre-trade validation, broker submission, confirmation, and reconciliation.

    Key invariants:
      1. Rejected confirmation (or unconfirmed timeout) NEVER creates a local position.
      2. Ambiguous submission timeouts reconcile via GET /confirms/{dealReference} and
         broker position sync before any retry.
      3. Close confirmations (full or partial) reconcile local position size and exposure.
    """

    def __init__(
        self,
        config: EngineConfig,
        catalogue: InstrumentCatalogue,
        stream_client: MockLightstreamerClient,
        broker: BrokerTransport,
        exposure_calc: ExposureCalculator,
        risk_guard: RiskGuard,
        store: ExecutionStore,
        clock: ClockFn = utc_now,
        sleep_fn: Optional[SleepFn] = None,
    ) -> None:
        self.config = config
        self.catalogue = catalogue
        self.stream_client = stream_client
        self.broker = broker
        self.exposure_calc = exposure_calc
        self.risk_guard = risk_guard
        self.store = store
        self._clock = clock
        self._sleep_fn: SleepFn = sleep_fn or (lambda _s: None)

        self._stream_confirmations: Dict[str, DealConfirmation] = {}
        self.stream_client.on_confirm(self._on_stream_confirmation)
        self.stream_client.on_price(self.catalogue.apply_tick)

    def _on_stream_confirmation(self, confirmation: DealConfirmation) -> None:
        self._stream_confirmations[confirmation.deal_reference] = confirmation

    def _new_deal_reference(self, prefix: str) -> str:
        # IG deal references are up to 30 alphanumeric characters [A-Za-z0-9_-]
        return f"IGDEMO{prefix}{uuid.uuid4().hex[:12].upper()}"

    def portfolio_exposure(self) -> PortfolioExposureSummary:
        return self.exposure_calc.summarize_portfolio(
            self.store.list_positions(status=PositionStatus.OPEN)
        )

    def submit_intent(self, intent: OrderIntent) -> ExecutionResult:
        now = self._clock()
        account: AccountState = self.broker.get_account()
        open_positions = self.store.list_positions(status=PositionStatus.OPEN)

        decision = self.risk_guard.evaluate(
            intent=intent,
            account=account,
            open_positions=open_positions,
            now=now,
        )

        if not decision.approved:
            self.store.record_intent(intent, self.config.config_version, decision)
            self.store.append_audit(
                correlation_id=intent.correlation_id,
                config_version=self.config.config_version,
                event_type="INTENT_REJECTED_PRETRADE",
                timestamp_utc=format_utc(now),
                payload={
                    "intent_id": intent.intent_id,
                    "action": intent.action.value,
                    "epic": intent.epic,
                    "direction": intent.direction.value,
                    "size": str(intent.size),
                    "reasons": decision.reasons,
                },
            )
            return ExecutionResult(
                intent=intent,
                risk_decision=decision,
                deal_reference=None,
                confirmation=None,
                position=None,
            )

        deal_reference = self._new_deal_reference(
            "OPN" if intent.action is OrderAction.OPEN else "CLS"
        )
        self.store.record_intent(
            intent, self.config.config_version, decision, deal_reference=deal_reference
        )
        self.store.append_audit(
            correlation_id=intent.correlation_id,
            config_version=self.config.config_version,
            event_type="INTENT_SUBMITTED",
            timestamp_utc=format_utc(now),
            payload={
                "intent_id": intent.intent_id,
                "deal_reference": deal_reference,
                "action": intent.action.value,
                "epic": intent.epic,
                "direction": intent.direction.value,
                "size": str(intent.size),
                "resolved_stop_level": str(decision.resolved_stop_level)
                if decision.resolved_stop_level is not None
                else None,
                "resolved_limit_level": str(decision.resolved_limit_level)
                if decision.resolved_limit_level is not None
                else None,
            },
        )

        reconciled = False
        try:
            if intent.action is OrderAction.OPEN:
                instrument = self.catalogue.get(intent.epic)
                self.broker.open_position(
                    OpenPositionRequest(
                        deal_reference=deal_reference,
                        epic=intent.epic,
                        direction=intent.direction,
                        size=intent.size,
                        order_type=intent.order_type,
                        currency_code=instrument.currency_code,
                        stop_level=decision.resolved_stop_level,
                        limit_level=decision.resolved_limit_level,
                        guaranteed_stop=intent.guaranteed_stop,
                    )
                )
            else:
                target = self._resolve_close_target(intent, open_positions)
                self.broker.close_position(
                    ClosePositionRequest(
                        deal_reference=deal_reference,
                        deal_id=target.deal_id,
                        epic=intent.epic,
                        direction=intent.direction,
                        size=intent.size,
                        order_type=intent.order_type,
                    )
                )
        except TransportTimeoutError as exc:
            # Ambiguous submission: MUST reconcile by dealReference before any retry!
            self.store.append_audit(
                correlation_id=intent.correlation_id,
                config_version=self.config.config_version,
                event_type="SUBMISSION_TIMEOUT_RECONCILING",
                timestamp_utc=format_utc(self._clock()),
                payload={
                    "deal_reference": deal_reference,
                    "error": str(exc),
                },
            )
            reconciled = True

        try:
            confirmation = self._await_confirmation(deal_reference)
        except ConfirmationError as exc:
            self.store.append_audit(
                correlation_id=intent.correlation_id,
                config_version=self.config.config_version,
                event_type="CONFIRMATION_TIMEOUT",
                timestamp_utc=format_utc(self._clock()),
                payload={"deal_reference": deal_reference, "error": str(exc)},
            )
            return ExecutionResult(
                intent=intent,
                risk_decision=decision,
                deal_reference=deal_reference,
                confirmation=None,
                position=None,
                reconciled=reconciled,
                error=str(exc),
            )

        self.store.record_confirmation(confirmation, intent.correlation_id)

        if confirmation.deal_status is DealStatus.REJECTED:
            # Invariant: Rejected confirmation NEVER creates or mutates a local position.
            self.store.append_audit(
                correlation_id=intent.correlation_id,
                config_version=self.config.config_version,
                event_type="DEAL_CONFIRMATION_REJECTED",
                timestamp_utc=format_utc(self._clock()),
                payload={
                    "deal_reference": deal_reference,
                    "reason": confirmation.reason,
                    "status": confirmation.status,
                },
            )
            return ExecutionResult(
                intent=intent,
                risk_decision=decision,
                deal_reference=deal_reference,
                confirmation=confirmation,
                position=None,
                reconciled=reconciled,
            )

        position = self._apply_accepted_confirmation(intent, confirmation)
        exposure_after = self.portfolio_exposure()
        self.store.append_audit(
            correlation_id=intent.correlation_id,
            config_version=self.config.config_version,
            event_type="DEAL_CONFIRMATION_ACCEPTED",
            timestamp_utc=format_utc(self._clock()),
            payload={
                "deal_reference": deal_reference,
                "deal_id": confirmation.deal_id,
                "status": confirmation.status,
                "level": str(confirmation.level),
                "size": str(confirmation.size),
                "profit": str(confirmation.profit) if confirmation.profit is not None else None,
                "reconciled": reconciled,
                "portfolio_gross_notional_gbp": str(exposure_after.total_gross_notional_gbp),
                "portfolio_margin_gbp": str(exposure_after.total_margin_gbp),
                "open_position_count": exposure_after.open_position_count,
            },
        )
        return ExecutionResult(
            intent=intent,
            risk_decision=decision,
            deal_reference=deal_reference,
            confirmation=confirmation,
            position=position,
            reconciled=reconciled,
        )

    def _resolve_close_target(
        self, intent: OrderIntent, open_positions: List[Position]
    ) -> Position:
        for p in open_positions:
            if intent.target_deal_id and p.deal_id == intent.target_deal_id:
                return p
            if not intent.target_deal_id and p.epic == intent.epic:
                return p
        raise ConfirmationError(
            f"Target open position not found for close intent {intent.intent_id}"
        )

    def _await_confirmation(self, deal_reference: str) -> DealConfirmation:
        if deal_reference in self._stream_confirmations:
            return self._stream_confirmations.pop(deal_reference)

        for attempt in range(1, self.config.confirmation.max_poll_attempts + 1):
            if deal_reference in self._stream_confirmations:
                return self._stream_confirmations.pop(deal_reference)
            polled = self.broker.get_deal_confirmation(deal_reference)
            if polled is not None:
                return polled
            if attempt < self.config.confirmation.max_poll_attempts:
                self._sleep_fn(self.config.confirmation.poll_interval_seconds)

        raise ConfirmationError(
            f"Deal confirmation for {deal_reference} timed out after "
            f"{self.config.confirmation.max_poll_attempts} poll attempts"
        )

    def _apply_accepted_confirmation(
        self, intent: OrderIntent, confirmation: DealConfirmation
    ) -> Position:
        instrument = self.catalogue.get(intent.epic)
        if intent.action is OrderAction.OPEN:
            if not confirmation.deal_id or confirmation.level is None:
                raise ConfirmationError(
                    f"Accepted OPEN confirmation missing deal_id or level: {confirmation}"
                )
            exp = self.exposure_calc.calculate_exposure(
                instrument=instrument,
                direction=confirmation.direction,
                size=confirmation.size,
                reference_price=confirmation.level,
                stop_level=confirmation.stop_level,
            )
            position = Position(
                deal_id=confirmation.deal_id,
                deal_reference=confirmation.deal_reference,
                epic=confirmation.epic,
                product_type=instrument.product_type,
                direction=confirmation.direction,
                size=confirmation.size,
                open_level=confirmation.level,
                stop_level=confirmation.stop_level,
                limit_level=confirmation.limit_level,
                currency=instrument.currency_code,
                notional_gbp=exp.notional_account_ccy,
                margin_gbp=exp.required_margin_account_ccy,
                stop_risk_gbp=exp.stop_risk_account_ccy,
                status=PositionStatus.OPEN,
                opened_at_utc=confirmation.confirmed_at_utc,
            )
            self.store.save_position(position)
            return position

        # CLOSE confirmation reconciliation (full or partial close)
        deal_id = confirmation.deal_id
        if not deal_id and confirmation.affected_deals:
            deal_id = confirmation.affected_deals[0].deal_id
        if not deal_id:
            raise ConfirmationError(
                f"Accepted CLOSE confirmation missing deal_id: {confirmation}"
            )
        existing = self.store.get_position(deal_id)
        if existing is None:
            raise ConfirmationError(f"Local position {deal_id} missing during close reconciliation")

        affected_status = (
            confirmation.affected_deals[0].status if confirmation.affected_deals else "FULLY_CLOSED"
        )
        remaining = existing.size - confirmation.size
        pnl = confirmation.profit
        if pnl is None and confirmation.level is not None:
            pnl = self.exposure_calc.calculate_realized_pnl(
                instrument=instrument,
                position_direction=existing.direction,
                closed_size=confirmation.size,
                open_level=existing.open_level,
                close_level=confirmation.level,
            )

        if remaining <= Decimal("0") or affected_status in {"FULLY_CLOSED", "DELETED"}:
            existing.size = Decimal("0")
            existing.status = PositionStatus.CLOSED
            existing.closed_at_utc = confirmation.confirmed_at_utc
            existing.notional_gbp = Decimal("0.00")
            existing.margin_gbp = Decimal("0.00")
            existing.stop_risk_gbp = Decimal("0.00")
            existing.realized_pnl_gbp = quantize_money(
                (existing.realized_pnl_gbp or Decimal("0.00")) + (pnl or Decimal("0.00"))
            )
        else:
            rem_exp = self.exposure_calc.calculate_exposure(
                instrument=instrument,
                direction=existing.direction,
                size=remaining,
                reference_price=existing.open_level,
                stop_level=existing.stop_level,
            )
            existing.size = remaining
            existing.notional_gbp = rem_exp.notional_account_ccy
            existing.margin_gbp = rem_exp.required_margin_account_ccy
            existing.stop_risk_gbp = rem_exp.stop_risk_account_ccy
            existing.realized_pnl_gbp = quantize_money(
                (existing.realized_pnl_gbp or Decimal("0.00")) + (pnl or Decimal("0.00"))
            )

        self.store.save_position(existing)
        return existing

    def reconcile_with_broker(self, correlation_id: str) -> Dict[str, List[str]]:
        """Reconcile local OPEN positions against authoritative broker open positions."""
        broker_open = {p.deal_id: p for p in self.broker.list_open_positions()}
        local_open = {
            p.deal_id: p for p in self.store.list_positions(status=PositionStatus.OPEN)
        }

        added: List[str] = []
        updated: List[str] = []
        closed_locally: List[str] = []

        for deal_id, bpos in broker_open.items():
            if deal_id not in local_open:
                self.store.save_position(bpos)
                added.append(deal_id)
            elif local_open[deal_id].size != bpos.size:
                self.store.save_position(bpos)
                updated.append(deal_id)

        for deal_id, lpos in local_open.items():
            if deal_id not in broker_open:
                lpos.status = PositionStatus.CLOSED
                lpos.size = Decimal("0")
                lpos.notional_gbp = Decimal("0.00")
                lpos.margin_gbp = Decimal("0.00")
                lpos.stop_risk_gbp = Decimal("0.00")
                lpos.closed_at_utc = self._clock()
                self.store.save_position(lpos)
                closed_locally.append(deal_id)

        self.store.append_audit(
            correlation_id=correlation_id,
            config_version=self.config.config_version,
            event_type="BROKER_RECONCILIATION_COMPLETED",
            timestamp_utc=format_utc(self._clock()),
            payload={
                "added": added,
                "updated": updated,
                "closed_locally": closed_locally,
            },
        )
        return {
            "added": added,
            "updated": updated,
            "closed_locally": closed_locally,
        }
