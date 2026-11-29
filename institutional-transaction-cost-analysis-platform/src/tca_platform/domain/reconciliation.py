"""Parent-child reconciliation, fill deduplication, overfill checks, and fee double-count prevention."""

from __future__ import annotations

from decimal import Decimal
from typing import Dict, List, Sequence, Tuple

from .config import TCAConfig
from .models import (
    ChildFill,
    FeeBreakdown,
    ParentOrder,
    ReconciledOrder,
    ReconciliationIssue,
)


def reconcile_orders_and_fills(
    parents: Sequence[ParentOrder],
    fills: Sequence[ChildFill],
    config: TCAConfig,
) -> Tuple[Tuple[ReconciledOrder, ...], Tuple[ReconciliationIssue, ...]]:
    """Reconcile parent orders with child fills without double-counting quantities or fees.

    Controls enforced:
    1. Orphan child fills (no matching parent_order_id) are flagged in global issues.
    2. Duplicate fill_ids are detected and deduplicated (or rejected if payload conflicts).
    3. Instrument, side, and currency mismatches between child fill and parent quarantine the order.
    4. Execution timestamps before decision_ts or after completion_ts are flagged.
    5. Overfills (sum(child_qty) > target_qty + tolerance) quarantine the order when disallowed.
    6. Explicit fee aggregation prevents double-counting when parent_fees_include_child_fees is True.
    """
    parent_by_id: Dict[str, ParentOrder] = {}
    global_issues: List[ReconciliationIssue] = []

    for parent in parents:
        if parent.parent_order_id in parent_by_id:
            global_issues.append(
                ReconciliationIssue(
                    parent_order_id=parent.parent_order_id,
                    code="DUPLICATE_PARENT_ORDER",
                    severity="ERROR",
                    message=f"Duplicate parent_order_id {parent.parent_order_id} ignored after first occurrence.",
                )
            )
            continue
        parent_by_id[parent.parent_order_id] = parent

    fills_by_parent: Dict[str, List[ChildFill]] = {pid: [] for pid in parent_by_id}
    for fill in fills:
        if fill.parent_order_id not in fills_by_parent:
            global_issues.append(
                ReconciliationIssue(
                    parent_order_id=fill.parent_order_id,
                    fill_id=fill.fill_id,
                    code="ORPHAN_CHILD_FILL",
                    severity="ERROR",
                    message=f"Child fill {fill.fill_id} references unknown parent_order_id {fill.parent_order_id}.",
                )
            )
            continue
        fills_by_parent[fill.parent_order_id].append(fill)

    reconciled: List[ReconciledOrder] = []
    for parent in parents:
        if parent_by_id.get(parent.parent_order_id) is not parent:
            continue
        raw_fills = fills_by_parent[parent.parent_order_id]
        issues: List[ReconciliationIssue] = []
        quarantined = False

        # Step 1: Deduplicate child fills by fill_id while detecting conflicting replays
        seen_fills: Dict[str, ChildFill] = {}
        unique_fills: List[ChildFill] = []
        dropped_dup_ids: List[str] = []

        for fill in raw_fills:
            if fill.fill_id in seen_fills:
                prior = seen_fills[fill.fill_id]
                same_economics = (
                    prior.fill_qty == fill.fill_qty
                    and prior.fill_price == fill.fill_price
                    and prior.exec_ts == fill.exec_ts
                    and prior.venue == fill.venue
                    and prior.fees == fill.fees
                )
                if same_economics and config.deduplicate_child_fills:
                    dropped_dup_ids.append(fill.fill_id)
                    issues.append(
                        ReconciliationIssue(
                            parent_order_id=parent.parent_order_id,
                            fill_id=fill.fill_id,
                            code="DUPLICATE_FILL_DEDUPLICATED",
                            severity="WARNING",
                            message=f"Identical duplicate fill_id {fill.fill_id} deduplicated to prevent double-counting.",
                        )
                    )
                    continue
                quarantined = True
                issues.append(
                    ReconciliationIssue(
                        parent_order_id=parent.parent_order_id,
                        fill_id=fill.fill_id,
                        code="CONFLICTING_DUPLICATE_FILL",
                        severity="ERROR",
                        message=f"Duplicate fill_id {fill.fill_id} has conflicting execution attributes; order quarantined.",
                    )
                )
                continue
            seen_fills[fill.fill_id] = fill
            unique_fills.append(fill)

        unique_fills.sort(key=lambda f: (f.exec_ts, f.fill_id))

        # Step 2: Validate child-to-parent consistency
        for fill in unique_fills:
            if fill.instrument != parent.instrument:
                quarantined = True
                issues.append(
                    ReconciliationIssue(
                        parent_order_id=parent.parent_order_id,
                        fill_id=fill.fill_id,
                        code="INSTRUMENT_MISMATCH",
                        severity="ERROR",
                        message=f"Child fill instrument {fill.instrument} != parent instrument {parent.instrument}.",
                    )
                )
            if fill.side != parent.side:
                quarantined = True
                issues.append(
                    ReconciliationIssue(
                        parent_order_id=parent.parent_order_id,
                        fill_id=fill.fill_id,
                        code="SIDE_MISMATCH",
                        severity="ERROR",
                        message=f"Child fill side {fill.side.value} != parent side {parent.side.value}.",
                    )
                )
            if fill.currency != parent.currency:
                quarantined = True
                issues.append(
                    ReconciliationIssue(
                        parent_order_id=parent.parent_order_id,
                        fill_id=fill.fill_id,
                        code="CURRENCY_MISMATCH",
                        severity="ERROR",
                        message=f"Child fill currency {fill.currency} != parent currency {parent.currency}.",
                    )
                )
            if fill.exec_ts < parent.arrival_ts:
                quarantined = True
                issues.append(
                    ReconciliationIssue(
                        parent_order_id=parent.parent_order_id,
                        fill_id=fill.fill_id,
                        code="FILL_BEFORE_ARRIVAL",
                        severity="ERROR",
                        message=(
                            f"Child fill {fill.fill_id} exec_ts ({fill.exec_ts.isoformat()}) "
                            f"precedes parent arrival_ts ({parent.arrival_ts.isoformat()})."
                        ),
                    )
                )
            elif fill.exec_ts > parent.completion_ts:
                issues.append(
                    ReconciliationIssue(
                        parent_order_id=parent.parent_order_id,
                        fill_id=fill.fill_id,
                        code="FILL_AFTER_COMPLETION",
                        severity="WARNING",
                        message=(
                            f"Child fill {fill.fill_id} exec_ts ({fill.exec_ts.isoformat()}) "
                            f"is after parent completion_ts ({parent.completion_ts.isoformat()})."
                        ),
                    )
                )

        # Step 3: Quantity reconciliation and overfill guard
        filled_qty = sum((f.fill_qty for f in unique_fills), Decimal("0"))
        if filled_qty > parent.target_qty + config.overfill_tolerance_qty:
            if not config.allow_overfill:
                quarantined = True
            issues.append(
                ReconciliationIssue(
                    parent_order_id=parent.parent_order_id,
                    code="OVERFILL_DETECTED",
                    severity="ERROR",
                    message=(
                        f"Sum of child fill quantities ({filled_qty}) exceeds parent target_qty "
                        f"({parent.target_qty}) beyond tolerance ({config.overfill_tolerance_qty})."
                    ),
                )
            )
        unfilled_qty = max(Decimal("0"), parent.target_qty - filled_qty)

        # Step 4: Execution VWAP across unique fills
        if filled_qty > Decimal("0"):
            total_exec_notional = sum((f.fill_qty * f.fill_price for f in unique_fills), Decimal("0"))
            vwap_exec_price: Decimal | None = total_exec_notional / filled_qty
        else:
            vwap_exec_price = None

        # Step 5: Fee aggregation without double-counting parent vs child fees
        child_fee_sum = FeeBreakdown()
        for fill in unique_fills:
            child_fee_sum = child_fee_sum + fill.fees

        parent_fees = parent.parent_level_fees
        if parent.parent_fees_include_child_fees:
            # Parent-level fees already roll up child fees: do NOT add child_fee_sum again.
            if child_fee_sum.total > Decimal("0") and parent_fees.total > Decimal("0"):
                if parent_fees.total < child_fee_sum.total:
                    issues.append(
                        ReconciliationIssue(
                            parent_order_id=parent.parent_order_id,
                            code="PARENT_FEE_ROLLUP_UNDERFLOW",
                            severity="WARNING",
                            message=(
                                f"Parent rolled-up fees ({parent_fees.total}) are less than sum of child fees "
                                f"({child_fee_sum.total}); using child fee sum to avoid understating costs."
                            ),
                        )
                    )
                    total_fees = child_fee_sum
                else:
                    issues.append(
                        ReconciliationIssue(
                            parent_order_id=parent.parent_order_id,
                            code="FEE_DOUBLE_COUNT_PREVENTED",
                            severity="INFO",
                            message=(
                                "Parent fees flagged as inclusive of child fees; using parent rolled-up total "
                                "without re-adding child fees."
                            ),
                        )
                    )
                    total_fees = parent_fees
            else:
                total_fees = parent_fees if parent_fees.total >= child_fee_sum.total else child_fee_sum
        else:
            # Additive non-overlapping fees (e.g. child venue/clearing fees + parent-level broker ticket fee)
            if (
                config.reject_duplicate_parent_fee_overlap
                and parent_fees.total > Decimal("0")
                and child_fee_sum.total > Decimal("0")
                and parent_fees == child_fee_sum
            ):
                # Identical fee breakdown present on both parent and child indicates accidental double entry
                issues.append(
                    ReconciliationIssue(
                        parent_order_id=parent.parent_order_id,
                        code="IDENTICAL_PARENT_CHILD_FEES_DEDUPLICATED",
                        severity="WARNING",
                        message=(
                            f"Parent-level fees exactly equal sum of child fees ({parent_fees.total}); "
                            "counted once to prevent double-counting."
                        ),
                    )
                )
                total_fees = child_fee_sum
            else:
                total_fees = child_fee_sum + parent_fees

        reconciled.append(
            ReconciledOrder(
                parent=parent,
                fills=tuple(unique_fills),
                filled_qty=filled_qty,
                unfilled_qty=unfilled_qty,
                vwap_exec_price=vwap_exec_price,
                total_fees=total_fees,
                issues=tuple(issues),
                quarantined=quarantined,
                duplicate_fill_ids_dropped=tuple(dropped_dup_ids),
            )
        )

    return tuple(reconciled), tuple(global_issues)
