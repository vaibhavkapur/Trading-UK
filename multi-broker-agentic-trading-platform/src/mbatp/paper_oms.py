"""Deterministic Paper OMS with exact approval binding, outage halt, and reconciliation."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Dict, Optional, Tuple

from mbatp.approval import ApprovalService
from mbatp.audit import AuditTrail
from mbatp.clock import Clock
from mbatp.gateway import (
    BrokerAmbiguousTimeoutError,
    BrokerGateway,
    BrokerOutageError,
)
from mbatp.kill_switch import KillSwitch
from mbatp.models import (
    AccountSnapshot,
    ApprovalRecord,
    ExecutionReceipt,
    OrderSide,
    OrderStatus,
    PaperOrderIntent,
    PlatformConfig,
    PolicyDecision,
    ReconciliationReport,
    TradingMode,
    quantize_money,
)


class OMSExecutionBlockedError(PermissionError):
    """Raised when PaperOMS blocks submission due to security, approval, or pending-order locks."""


@dataclass
class _TrackedOrder:
    oms_order_id: str
    intent: PaperOrderIntent
    approval: ApprovalRecord
    pre_snapshot: AccountSnapshot
    receipt: ExecutionReceipt
    reconciled: bool = False


class PaperOMS:
    """Paper-only Order Management System enforcing deterministic execution boundaries.

    Safety invariants:
    - Accepts ONLY paper/demo intents with passing policy and verified human approval.
    - Enforces idempotency per intent_id.
    - Never routes around a pending, ambiguous, or outage-halted order to another broker.
    - Requires explicit reconciliation before any ambiguous/outage lock is released.
    """

    def __init__(
        self,
        *,
        config: PlatformConfig,
        gateway: BrokerGateway,
        approval_service: ApprovalService,
        kill_switch: KillSwitch,
        audit: AuditTrail,
        clock: Clock,
    ) -> None:
        self._config = config
        self._gateway = gateway
        self._approval_service = approval_service
        self._kill_switch = kill_switch
        self._audit = audit
        self._clock = clock
        self._seq = 0
        self._recon_seq = 0
        self._orders_by_id: Dict[str, _TrackedOrder] = {}
        self._order_id_by_intent: Dict[str, str] = {}
        # Locks keyed by (instrument, side.value) -> oms_order_id when state is unresolved
        self._pending_locks: Dict[Tuple[str, str], str] = {}

    @property
    def session_order_count(self) -> int:
        return len(self._orders_by_id)

    def get_pending_locks(self) -> Dict[Tuple[str, str], str]:
        return dict(self._pending_locks)

    def get_receipt(self, oms_order_id: str) -> Optional[ExecutionReceipt]:
        tracked = self._orders_by_id.get(oms_order_id)
        return tracked.receipt if tracked is not None else None

    def submit_approved_intent(
        self,
        *,
        intent: PaperOrderIntent,
        policy_decision: PolicyDecision,
        approval: ApprovalRecord,
        pre_snapshot: AccountSnapshot,
    ) -> ExecutionReceipt:
        # 1. Kill switch gate
        self._kill_switch.assert_inactive()

        # 2. Paper/demo only
        if intent.mode == TradingMode.LIVE:
            raise OMSExecutionBlockedError("PaperOMS strictly prohibits LIVE execution")

        # 3. Independent policy decision required and bound to exact proposal hash
        if not policy_decision.allowed:
            raise OMSExecutionBlockedError(
                f"Cannot execute intent {intent.intent_id}: policy check failed ({policy_decision.summary})"
            )
        if policy_decision.proposal_hash != intent.proposal_hash():
            raise OMSExecutionBlockedError(
                "Policy decision proposal_hash does not match intent hash"
            )

        # 4. Trusted human approval verification (signature, role separation, exact binding, expiry)
        verified, verify_msg = self._approval_service.verify(intent, approval)
        if not verified:
            self._audit.append(
                correlation_id=intent.correlation_id,
                event_type="OMS_EXECUTION_BLOCKED_APPROVAL",
                actor="paper_oms",
                payload={"intent_id": intent.intent_id, "reason": verify_msg},
            )
            raise OMSExecutionBlockedError(f"Approval verification failed: {verify_msg}")

        # 5. Idempotency check
        if intent.intent_id in self._order_id_by_intent:
            existing_id = self._order_id_by_intent[intent.intent_id]
            existing = self._orders_by_id[existing_id]
            if existing.receipt.status in (
                OrderStatus.AMBIGUOUS_TIMEOUT,
                OrderStatus.HALTED_OUTAGE,
                OrderStatus.PENDING_ACK,
            ):
                raise OMSExecutionBlockedError(
                    f"Order {existing_id} for intent {intent.intent_id} is unresolved "
                    f"({existing.receipt.status.value}); reconcile before any retry"
                )
            return existing.receipt

        # 6. No routing around a pending/ambiguous/outage-halted order!
        lock_key = (intent.instrument, intent.side.value)
        if self._config.block_reroute_on_pending and lock_key in self._pending_locks:
            blocking_oms_id = self._pending_locks[lock_key]
            blocking = self._orders_by_id[blocking_oms_id]
            self._audit.append(
                correlation_id=intent.correlation_id,
                event_type="OMS_REROUTE_BLOCKED_PENDING_ORDER",
                actor="paper_oms",
                payload={
                    "attempted_intent_id": intent.intent_id,
                    "attempted_broker_id": intent.broker_id,
                    "blocking_oms_order_id": blocking_oms_id,
                    "blocking_broker_id": blocking.intent.broker_id,
                    "blocking_status": blocking.receipt.status.value,
                    "instrument": intent.instrument,
                    "side": intent.side.value,
                },
            )
            raise OMSExecutionBlockedError(
                f"Cannot submit or reroute {intent.side.value} {intent.instrument} to "
                f"{intent.broker_id}: unresolved pending order {blocking_oms_id} exists on "
                f"{blocking.intent.broker_id} (status={blocking.receipt.status.value}). "
                "Reconcile first."
            )

        self._seq += 1
        oms_order_id = f"OMS-PAPER-{self._seq:05d}"

        self._audit.append(
            correlation_id=intent.correlation_id,
            event_type="OMS_ORDER_SUBMITTING",
            actor="paper_oms",
            payload={
                "oms_order_id": oms_order_id,
                "intent_id": intent.intent_id,
                "proposal_hash": intent.proposal_hash(),
                "approval_id": approval.approval_id,
                "broker_id": intent.broker_id,
                "account_id": intent.account_id,
                "instrument": intent.instrument,
                "side": intent.side.value,
                "quantity": str(intent.quantity),
                "limit_price": str(intent.limit_price),
            },
        )

        # Acquire pending lock BEFORE touching external/mock broker gateway
        self._pending_locks[lock_key] = oms_order_id

        try:
            broker_resp = self._gateway.submit_paper_order(
                client_order_id=oms_order_id,
                mode=intent.mode,
                broker_id=intent.broker_id,
                account_id=intent.account_id,
                instrument=intent.instrument,
                side=intent.side,
                quantity=intent.quantity,
                order_type=intent.order_type,
                limit_price=intent.limit_price,
            )
        except BrokerOutageError as exc:
            receipt = ExecutionReceipt(
                oms_order_id=oms_order_id,
                broker_order_id=None,
                intent_id=intent.intent_id,
                proposal_hash=intent.proposal_hash(),
                approval_id=approval.approval_id,
                correlation_id=intent.correlation_id,
                broker_id=intent.broker_id,
                account_id=intent.account_id,
                instrument=intent.instrument,
                side=intent.side,
                quantity=intent.quantity,
                fill_price=None,
                commission_gbp=Decimal("0.00"),
                status=OrderStatus.HALTED_OUTAGE,
                submitted_utc=self._clock.now_iso(),
                message=str(exc),
            )
            self._orders_by_id[oms_order_id] = _TrackedOrder(
                oms_order_id=oms_order_id,
                intent=intent,
                approval=approval,
                pre_snapshot=pre_snapshot,
                receipt=receipt,
            )
            self._order_id_by_intent[intent.intent_id] = oms_order_id
            # Keep pending lock engaged so no reroute around this order can happen before reconciliation!
            self._audit.append(
                correlation_id=intent.correlation_id,
                event_type="OMS_HALTED_BROKER_OUTAGE",
                actor="paper_oms",
                payload=receipt.to_dict(),
            )
            return receipt
        except BrokerAmbiguousTimeoutError as exc:
            receipt = ExecutionReceipt(
                oms_order_id=oms_order_id,
                broker_order_id=None,
                intent_id=intent.intent_id,
                proposal_hash=intent.proposal_hash(),
                approval_id=approval.approval_id,
                correlation_id=intent.correlation_id,
                broker_id=intent.broker_id,
                account_id=intent.account_id,
                instrument=intent.instrument,
                side=intent.side,
                quantity=intent.quantity,
                fill_price=None,
                commission_gbp=Decimal("0.00"),
                status=OrderStatus.AMBIGUOUS_TIMEOUT,
                submitted_utc=self._clock.now_iso(),
                message=str(exc),
            )
            self._orders_by_id[oms_order_id] = _TrackedOrder(
                oms_order_id=oms_order_id,
                intent=intent,
                approval=approval,
                pre_snapshot=pre_snapshot,
                receipt=receipt,
            )
            self._order_id_by_intent[intent.intent_id] = oms_order_id
            # Keep pending lock engaged until explicit reconciliation resolves broker state
            self._audit.append(
                correlation_id=intent.correlation_id,
                event_type="OMS_AMBIGUOUS_TIMEOUT",
                actor="paper_oms",
                payload=receipt.to_dict(),
            )
            return receipt

        receipt = ExecutionReceipt(
            oms_order_id=oms_order_id,
            broker_order_id=broker_resp.broker_order_id,
            intent_id=intent.intent_id,
            proposal_hash=intent.proposal_hash(),
            approval_id=approval.approval_id,
            correlation_id=intent.correlation_id,
            broker_id=intent.broker_id,
            account_id=intent.account_id,
            instrument=intent.instrument,
            side=intent.side,
            quantity=intent.quantity,
            fill_price=broker_resp.fill_price,
            commission_gbp=broker_resp.commission_gbp,
            status=broker_resp.status,
            submitted_utc=broker_resp.timestamp_utc,
            message=broker_resp.message,
        )
        self._orders_by_id[oms_order_id] = _TrackedOrder(
            oms_order_id=oms_order_id,
            intent=intent,
            approval=approval,
            pre_snapshot=pre_snapshot,
            receipt=receipt,
        )
        self._order_id_by_intent[intent.intent_id] = oms_order_id

        # Release lock once broker returned a definitive terminal response (filled or rejected)
        if receipt.status in (OrderStatus.FILLED_PAPER, OrderStatus.REJECTED_BROKER):
            self._pending_locks.pop(lock_key, None)

        self._audit.append(
            correlation_id=intent.correlation_id,
            event_type="OMS_ORDER_RESULT",
            actor="paper_oms",
            payload=receipt.to_dict(),
        )
        return receipt

    def reconcile(self, oms_order_id: str) -> ReconciliationReport:
        """Query broker order status & account snapshot and verify exact ledger agreement."""
        if oms_order_id not in self._orders_by_id:
            raise KeyError(f"Unknown oms_order_id: {oms_order_id!r}")
        tracked = self._orders_by_id[oms_order_id]
        intent = tracked.intent
        pre = tracked.pre_snapshot

        broker_order = self._gateway.query_order_status(
            broker_id=intent.broker_id,
            account_id=intent.account_id,
            client_order_id=oms_order_id,
        )
        post_snapshot = self._gateway.get_account_snapshot(
            broker_id=intent.broker_id,
            account_id=intent.account_id,
        )

        pre_qty = Decimal("0")
        for pos in pre.positions:
            if pos.instrument == intent.instrument:
                pre_qty = pos.quantity
                break

        actual_qty = Decimal("0")
        for pos in post_snapshot.positions:
            if pos.instrument == intent.instrument:
                actual_qty = pos.quantity
                break

        discrepancies = []
        if broker_order is not None and broker_order.status == OrderStatus.FILLED_PAPER:
            assert broker_order.fill_price is not None
            notional = quantize_money(intent.quantity * broker_order.fill_price)
            if intent.side == OrderSide.BUY:
                expected_qty = pre_qty + intent.quantity
                expected_cash = quantize_money(pre.cash_gbp - notional - broker_order.commission_gbp)
            else:
                expected_qty = pre_qty - intent.quantity
                expected_cash = quantize_money(pre.cash_gbp + notional - broker_order.commission_gbp)
            new_status = OrderStatus.RECONCILED_FILLED
            broker_status_str = broker_order.status.value
            tracked.receipt = ExecutionReceipt(
                oms_order_id=tracked.receipt.oms_order_id,
                broker_order_id=broker_order.broker_order_id,
                intent_id=tracked.receipt.intent_id,
                proposal_hash=tracked.receipt.proposal_hash,
                approval_id=tracked.receipt.approval_id,
                correlation_id=tracked.receipt.correlation_id,
                broker_id=tracked.receipt.broker_id,
                account_id=tracked.receipt.account_id,
                instrument=tracked.receipt.instrument,
                side=tracked.receipt.side,
                quantity=tracked.receipt.quantity,
                fill_price=broker_order.fill_price,
                commission_gbp=broker_order.commission_gbp,
                status=new_status,
                submitted_utc=tracked.receipt.submitted_utc,
                message="Reconciled against broker ledger (filled)",
            )
        else:
            expected_qty = pre_qty
            expected_cash = pre.cash_gbp
            new_status = OrderStatus.RECONCILED_NOT_FOUND
            broker_status_str = broker_order.status.value if broker_order is not None else "NOT_FOUND"
            tracked.receipt = ExecutionReceipt(
                oms_order_id=tracked.receipt.oms_order_id,
                broker_order_id=broker_order.broker_order_id if broker_order is not None else None,
                intent_id=tracked.receipt.intent_id,
                proposal_hash=tracked.receipt.proposal_hash,
                approval_id=tracked.receipt.approval_id,
                correlation_id=tracked.receipt.correlation_id,
                broker_id=tracked.receipt.broker_id,
                account_id=tracked.receipt.account_id,
                instrument=tracked.receipt.instrument,
                side=tracked.receipt.side,
                quantity=tracked.receipt.quantity,
                fill_price=None,
                commission_gbp=Decimal("0.00"),
                status=new_status,
                submitted_utc=tracked.receipt.submitted_utc,
                message=f"Reconciled against broker ledger ({broker_status_str})",
            )

        if expected_qty != actual_qty:
            discrepancies.append(
                f"Position qty mismatch for {intent.instrument}: expected={expected_qty}, actual={actual_qty}"
            )
        if expected_cash != post_snapshot.cash_gbp:
            discrepancies.append(
                f"Cash balance mismatch: expected={expected_cash}, actual={post_snapshot.cash_gbp}"
            )

        matched = len(discrepancies) == 0
        tracked.reconciled = matched

        # Only clear pending lock once reconciliation definitively matches broker state
        lock_key = (intent.instrument, intent.side.value)
        if matched and self._pending_locks.get(lock_key) == oms_order_id:
            del self._pending_locks[lock_key]

        self._recon_seq += 1
        report = ReconciliationReport(
            reconciliation_id=f"REC-{self._recon_seq:05d}",
            oms_order_id=oms_order_id,
            intent_id=intent.intent_id,
            correlation_id=intent.correlation_id,
            broker_id=intent.broker_id,
            account_id=intent.account_id,
            reconciled_utc=self._clock.now_iso(),
            matched=matched,
            oms_status=new_status,
            broker_status=broker_status_str,
            expected_position_qty=expected_qty,
            actual_position_qty=actual_qty,
            expected_cash_gbp=expected_cash,
            actual_cash_gbp=post_snapshot.cash_gbp,
            discrepancies=tuple(discrepancies),
        )
        self._audit.append(
            correlation_id=intent.correlation_id,
            event_type="OMS_RECONCILED",
            actor="paper_oms",
            payload=report.to_dict(),
        )
        return report
