"""Broker-to-local OMS order, position, and account balance reconciliation."""

from __future__ import annotations

from decimal import Decimal
from typing import Dict, List, Optional

from saxo_engine.audit import AuditRecorder, new_correlation_id
from saxo_engine.config import RiskControlsConfig
from saxo_engine.domain.models import (
    FillRecord,
    InstrumentKey,
    OrderRecord,
    OrderSide,
    OrderStatus,
    ReconciliationIssue,
    ReconciliationReport,
)
from saxo_engine.domain.money import (
    ZERO,
    Clock,
    parse_utc_timestamp,
    round_money,
    to_decimal,
    utc_now,
)
from saxo_engine.ports.broker import SaxoRestPort, StateStorePort


class PortfolioReconciler:
    """Reconciles local OMS ledger against Saxo SIM broker orders, positions, and balances."""

    def __init__(
        self,
        *,
        rest_port: SaxoRestPort,
        store: StateStorePort,
        risk_controls: RiskControlsConfig,
        clock: Clock = utc_now,
        audit: Optional[AuditRecorder] = None,
    ) -> None:
        self._rest = rest_port
        self._store = store
        self._risk = risk_controls
        self._clock = clock
        self._audit = audit

    def reconcile_account(
        self, account_key: str, *, correlation_id: Optional[str] = None
    ) -> ReconciliationReport:
        corr_id = correlation_id or new_correlation_id("recon")
        now = self._clock()
        issues: List[ReconciliationIssue] = []
        ambiguous_resolved = 0

        local_orders = self._store.list_orders(account_key=account_key)
        broker_orders_raw = self._rest.get_all_orders(account_key, correlation_id=corr_id)
        broker_by_ref: Dict[str, Dict] = {
            str(bo["ExternalReference"]): bo
            for bo in broker_orders_raw
            if bo.get("ExternalReference")
        }

        local_by_ref: Dict[str, OrderRecord] = {o.external_reference: o for o in local_orders}
        existing_fill_ids = {f.fill_id for f in self._store.list_fills(account_key=account_key)}

        # 1. Reconcile local orders against broker orders
        for ext_ref, local_order in local_by_ref.items():
            broker_order = broker_by_ref.get(ext_ref)

            if local_order.status == OrderStatus.REJECTED and not local_order.requires_reconciliation:
                # Pre-trade local rejections should not exist on broker
                if broker_order is not None:
                    issues.append(
                        ReconciliationIssue(
                            severity="ERROR",
                            category="UNEXPECTED_BROKER_ORDER",
                            account_key=account_key,
                            reference=ext_ref,
                            detail=(
                                f"Locally rejected order {ext_ref} unexpectedly exists on broker "
                                f"as {broker_order.get('OrderId')}"
                            ),
                            resolved=False,
                        )
                    )
                continue

            if local_order.status == OrderStatus.AMBIGUOUS_PENDING_RECON or local_order.requires_reconciliation:
                ambiguous_resolved += 1
                if broker_order is not None:
                    broker_status = OrderStatus(broker_order["Status"])
                    broker_filled = to_decimal(broker_order.get("FilledAmount", "0"), field_name="FilledAmount")
                    avg_price = (
                        to_decimal(broker_order["AverageFillPrice"], field_name="AverageFillPrice")
                        if broker_order.get("AverageFillPrice") is not None
                        else None
                    )
                    local_order.broker_order_id = str(broker_order["OrderId"])
                    local_order.status = broker_status
                    local_order.filled_quantity = broker_filled
                    local_order.average_fill_price = avg_price
                    local_order.requires_reconciliation = False
                    local_order.updated_at_utc = now
                    self._store.save_order(local_order)

                    if broker_filled > ZERO and avg_price is not None:
                        fill_id = f"fill-{local_order.broker_order_id}"
                        if fill_id not in existing_fill_ids:
                            details = self._rest.get_instrument_details(
                                local_order.instrument_key, correlation_id=corr_id
                            )
                            self._store.save_fill(
                                FillRecord(
                                    fill_id=fill_id,
                                    broker_order_id=local_order.broker_order_id,
                                    external_reference=ext_ref,
                                    account_key=account_key,
                                    instrument_key=local_order.instrument_key,
                                    side=local_order.side,
                                    quantity=broker_filled,
                                    price=avg_price,
                                    currency=details.currency,
                                    commission_gbp=to_decimal(
                                        broker_order.get("CommissionGbp", "0.00"),
                                        field_name="CommissionGbp",
                                    ),
                                    executed_at_utc=parse_utc_timestamp(broker_order["UpdatedAtUtc"]),
                                )
                            )
                            existing_fill_ids.add(fill_id)

                    issues.append(
                        ReconciliationIssue(
                            severity="INFO",
                            category="AMBIGUOUS_ORDER_RESOLVED_ON_BROKER",
                            account_key=account_key,
                            reference=ext_ref,
                            detail=(
                                f"Resolved ambiguous submission {ext_ref}: confirmed {broker_status.value} "
                                f"on broker as {local_order.broker_order_id} (filled={broker_filled}); "
                                "prevented duplicate retry"
                            ),
                            resolved=True,
                        )
                    )
                else:
                    local_order.status = OrderStatus.REJECTED
                    local_order.requires_reconciliation = False
                    local_order.rejection_reason = (
                        "Confirmed absent on broker after ambiguous transport timeout"
                    )
                    local_order.updated_at_utc = now
                    self._store.save_order(local_order)
                    issues.append(
                        ReconciliationIssue(
                            severity="INFO",
                            category="AMBIGUOUS_ORDER_ABSENT_ON_BROKER",
                            account_key=account_key,
                            reference=ext_ref,
                            detail=(
                                f"Resolved ambiguous submission {ext_ref}: absent on broker; "
                                "safe to submit a new order with fresh ExternalReference"
                            ),
                            resolved=True,
                        )
                    )
                continue

            # Standard active/completed order comparison
            if broker_order is None:
                issues.append(
                    ReconciliationIssue(
                        severity="ERROR",
                        category="MISSING_BROKER_ORDER",
                        account_key=account_key,
                        reference=ext_ref,
                        detail=f"Local order {ext_ref} ({local_order.status.value}) missing on broker",
                        resolved=False,
                    )
                )
                continue

            broker_status = OrderStatus(broker_order["Status"])
            broker_filled = to_decimal(broker_order.get("FilledAmount", "0"), field_name="FilledAmount")
            if broker_status != local_order.status or broker_filled != local_order.filled_quantity:
                old_status = local_order.status.value
                local_order.status = broker_status
                local_order.filled_quantity = broker_filled
                if broker_order.get("AverageFillPrice") is not None:
                    local_order.average_fill_price = to_decimal(
                        broker_order["AverageFillPrice"], field_name="AverageFillPrice"
                    )
                local_order.updated_at_utc = now
                self._store.save_order(local_order)
                issues.append(
                    ReconciliationIssue(
                        severity="WARNING",
                        category="ORDER_STATE_SYNCED",
                        account_key=account_key,
                        reference=ext_ref,
                        detail=(
                            f"Synced order {ext_ref} from {old_status} to broker state "
                            f"{broker_status.value} (filled={broker_filled})"
                        ),
                        resolved=True,
                    )
                )

        # 2. Detect phantom broker orders not present in local store
        for ext_ref, bo in broker_by_ref.items():
            if ext_ref not in local_by_ref:
                issues.append(
                    ReconciliationIssue(
                        severity="ERROR",
                        category="PHANTOM_BROKER_ORDER",
                        account_key=account_key,
                        reference=ext_ref,
                        detail=f"Broker order {bo.get('OrderId')} ({ext_ref}) not found in local OMS",
                        resolved=False,
                    )
                )

        # 3. Reconcile net positions derived from local fills vs broker /port/v1/netpositions
        local_fills = self._store.list_fills(account_key=account_key)
        local_net_qty: Dict[InstrumentKey, Decimal] = {}
        for fill in local_fills:
            signed = fill.quantity if fill.side == OrderSide.BUY else -fill.quantity
            local_net_qty[fill.instrument_key] = local_net_qty.get(fill.instrument_key, ZERO) + signed

        broker_positions = self._rest.get_net_positions(account_key, correlation_id=corr_id)
        broker_net_qty: Dict[InstrumentKey, Decimal] = {
            p.instrument_key: p.net_quantity for p in broker_positions
        }
        all_keys = set(local_net_qty.keys()) | set(broker_net_qty.keys())
        qty_tol = self._risk.quantity_reconciliation_tolerance

        for key in sorted(all_keys, key=lambda k: k.canonical_id):
            l_qty = local_net_qty.get(key, ZERO)
            b_qty = broker_net_qty.get(key, ZERO)
            if abs(l_qty - b_qty) > qty_tol:
                issues.append(
                    ReconciliationIssue(
                        severity="ERROR",
                        category="POSITION_QUANTITY_DRIFT",
                        account_key=account_key,
                        reference=key.canonical_id,
                        detail=(
                            f"Position mismatch for {key.canonical_id}: local_fills={l_qty}, "
                            f"broker_net_position={b_qty} (diff={b_qty - l_qty})"
                        ),
                        resolved=False,
                    )
                )

        # 4. Reconcile account balance arithmetic integrity
        bal = self._rest.get_account_balances(account_key, correlation_id=corr_id)
        expected_equity = round_money(
            bal.total_cash_base_ccy
            + bal.positions_market_value_base_ccy
            + bal.fx_unrealized_pnl_base_ccy
        )
        if abs(bal.total_equity_base_ccy - expected_equity) > self._risk.cash_reconciliation_tolerance:
            issues.append(
                ReconciliationIssue(
                    severity="ERROR",
                    category="BALANCE_IDENTITY_MISMATCH",
                    account_key=account_key,
                    reference=account_key,
                    detail=(
                        f"Broker balance equity {bal.total_equity_base_ccy} != "
                        f"cash + funded_positions_mv + fx_unrealized ({expected_equity})"
                    ),
                    resolved=False,
                )
            )

        unresolved_errors = [i for i in issues if i.severity == "ERROR" and not i.resolved]
        is_clean = len(unresolved_errors) == 0

        report = ReconciliationReport(
            correlation_id=corr_id,
            account_key=account_key,
            as_of_utc=now,
            is_clean=is_clean,
            orders_checked=len(local_orders),
            positions_checked=len(all_keys),
            ambiguous_orders_resolved=ambiguous_resolved,
            issues=tuple(issues),
        )

        if self._audit:
            self._audit.record(
                correlation_id=corr_id,
                event_type="RECONCILIATION",
                outcome="CLEAN" if is_clean else "DRIFT_DETECTED",
                payload=report.to_dict(),
            )

        return report
