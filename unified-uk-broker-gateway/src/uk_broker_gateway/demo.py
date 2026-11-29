"""Portfolio demonstration comparing identical order intents across all 5 mock UK brokers."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Dict, List

from .application.gateway import UnifiedBrokerGateway
from .clock import ManualClock
from .domain.exceptions import GatewayError
from .domain.models import (
    AccountType,
    BrokerId,
    OrderIntent,
    OrderSide,
    OrderType,
    ProductClass,
    TimeInForce,
)
from .ports.broker import FaultType


def default_config_path() -> Path:
    return Path(__file__).resolve().parents[2] / "configs" / "offline_gateway.json"


def run_portfolio_demo(config_path: Path | None = None) -> Dict[str, object]:
    """Execute the end-to-end offline multi-broker demonstration and print a readable report."""
    cfg_path = config_path or default_config_path()
    clock = ManualClock(datetime(2026, 11, 28, 10, 0, 0, tzinfo=timezone.utc))
    gw = UnifiedBrokerGateway.from_config_file(cfg_path, clock=clock, sqlite_path_override=":memory:")

    lines: List[str] = []
    lines.append("=" * 84)
    lines.append("Unified UK Broker Gateway — Offline Multi-Broker Comparison & Recovery Demo")
    lines.append("=" * 84)
    lines.append(
        f"Config Version : {gw.config.config_version} (environment={gw.config.environment}, "
        f"allow_live_brokers={gw.config.allow_live_brokers})"
    )

    # [1] Send identical CASH_EQUITY order intent (BUY 100 SHEL.L @ 2650.00 GBX LIMIT) across all 5 brokers
    lines.append("")
    lines.append("[1] Identical Cash Equity Intent Across All 5 Brokers (BUY 100 SHEL.L LIMIT @ 2650.00 GBX)")
    comparison_1: Dict[str, str] = {}
    for broker in [BrokerId.IBKR, BrokerId.TRADING212, BrokerId.IG, BrokerId.SAXO, BrokerId.OANDA]:
        intent = OrderIntent(
            client_id="demo-desk",
            idempotency_key=f"cmp-shel-{broker.value}-001",
            target_broker=broker,
            canonical_symbol="SHEL.L",
            expected_product_class=ProductClass.CASH_EQUITY,
            side=OrderSide.BUY,
            quantity=Decimal("100"),
            order_type=OrderType.LIMIT,
            limit_price=Decimal("2650.00"),
            time_in_force=TimeInForce.DAY,
            correlation_id="DEMO-CMP-SHEL",
        )
        try:
            res = gw.submit_order(intent)
            fill = res.fills[0] if res.fills else None
            fee_str = (
                f"comm=£{fill.commission} sdrt=£{fill.stamp_duty}"
                if fill
                else "resting"
            )
            summary = (
                f"ACCEPTED -> {res.order.state.value} | broker_id={res.order.broker_order_id} | "
                f"native={res.order.broker_native_instrument_id} | {fee_str}"
            )
            comparison_1[broker.value] = summary
        except GatewayError as exc:
            summary = f"BLOCKED ({exc.code}): {exc.message}"
            comparison_1[broker.value] = summary
        lines.append(f"  - {broker.value:<11}: {summary}")

    # [2] Product & Capability Differentiation (Fractional ISA vs Leveraged CFD vs Spot FX)
    lines.append("")
    lines.append("[2] Product & Capability Differentiation (No Hidden Product Differences)")

    # 2a. Fractional share on Trading 212 ISA (allowed) vs IBKR (blocked)
    frac_t212 = gw.submit_order(
        OrderIntent(
            client_id="demo-desk",
            idempotency_key="demo-frac-t212-001",
            target_broker=BrokerId.TRADING212,
            account_type=AccountType.ISA,
            canonical_symbol="SHEL.L",
            expected_product_class=ProductClass.CASH_EQUITY,
            side=OrderSide.BUY,
            quantity=Decimal("12.5"),
            order_type=OrderType.MARKET,
            correlation_id="DEMO-FRAC",
        )
    )
    lines.append(
        f"  - T212 fractional 12.5 SHEL.L (ISA) : {frac_t212.order.state.value} "
        f"(broker_id={frac_t212.order.broker_order_id}, sdrt=£{frac_t212.fills[0].stamp_duty})"
    )
    try:
        gw.submit_order(
            OrderIntent(
                client_id="demo-desk",
                idempotency_key="demo-frac-ibkr-001",
                target_broker=BrokerId.IBKR,
                canonical_symbol="SHEL.L",
                side=OrderSide.BUY,
                quantity=Decimal("12.5"),
                order_type=OrderType.MARKET,
                correlation_id="DEMO-FRAC",
            )
        )
    except GatewayError as exc:
        lines.append(f"  - IBKR fractional 12.5 SHEL.L       : BLOCKED ({exc.code}: {exc.message})")

    # 2b. IG UK100 CFD short with Guaranteed Stop (allowed) vs Saxo guaranteed stop (blocked)
    ig_cfd = gw.submit_order(
        OrderIntent(
            client_id="demo-desk",
            idempotency_key="demo-cfd-ig-001",
            target_broker=BrokerId.IG,
            account_type=AccountType.CFD,
            canonical_symbol="UK100.CFD",
            expected_product_class=ProductClass.CFD,
            side=OrderSide.SELL,
            quantity=Decimal("0.5"),
            order_type=OrderType.MARKET,
            short_sale=True,
            guaranteed_stop=True,
            correlation_id="DEMO-CFD",
        )
    )
    lines.append(
        f"  - IG short 0.5 UK100.CFD + G-Stop   : {ig_cfd.order.state.value} "
        f"(epic={ig_cfd.order.broker_native_instrument_id}, gstop_fee=£{ig_cfd.fills[0].financing_fee}, sdrt=£0.00)"
    )

    # 2c. OANDA GBP_USD Spot FX (allowed) vs Trading 212 (blocked)
    oanda_fx = gw.submit_order(
        OrderIntent(
            client_id="demo-desk",
            idempotency_key="demo-fx-oanda-001",
            target_broker=BrokerId.OANDA,
            canonical_symbol="GBP_USD",
            expected_product_class=ProductClass.FX,
            side=OrderSide.BUY,
            quantity=Decimal("10000"),
            order_type=OrderType.MARKET,
            time_in_force=TimeInForce.FOK,
            correlation_id="DEMO-FX",
        )
    )
    lines.append(
        f"  - OANDA BUY 10000 GBP_USD (FX)      : {oanda_fx.order.state.value} "
        f"(tx={oanda_fx.order.broker_order_id}, fill_px={oanda_fx.order.average_fill_price} USD)"
    )

    # [3] Safety Controls: Replay Idempotency, Stale Data, Stale Credentials
    lines.append("")
    lines.append("[3] Safety & Fail-Closed Controls")
    replay_res = gw.submit_order(
        OrderIntent(
            client_id="demo-desk",
            idempotency_key="cmp-shel-ibkr-001",
            target_broker=BrokerId.IBKR,
            canonical_symbol="SHEL.L",
            expected_product_class=ProductClass.CASH_EQUITY,
            side=OrderSide.BUY,
            quantity=Decimal("100"),
            order_type=OrderType.LIMIT,
            limit_price=Decimal("2650.00"),
            time_in_force=TimeInForce.DAY,
            correlation_id="DEMO-REPLAY",
        )
    )
    lines.append(
        f"  - Idempotency replay (same key)     : replayed={replay_res.replayed}, "
        f"order_id={replay_res.order.order_id} (zero duplicate orders created)"
    )

    try:
        gw.submit_order(
            OrderIntent(
                client_id="demo-desk",
                idempotency_key="demo-stale-vod-001",
                target_broker=BrokerId.IBKR,
                canonical_symbol="VOD.L",
                side=OrderSide.BUY,
                quantity=Decimal("100"),
                order_type=OrderType.MARKET,
                correlation_id="DEMO-STALE-MD",
            )
        )
    except GatewayError as exc:
        lines.append(f"  - Delayed/stale quote (VOD.L)       : BLOCKED ({exc.code})")

    gw.inject_fault(BrokerId.SAXO, FaultType.STALE_CREDENTIAL)
    try:
        gw.submit_order(
            OrderIntent(
                client_id="demo-desk",
                idempotency_key="demo-stale-cred-saxo-001",
                target_broker=BrokerId.SAXO,
                canonical_symbol="AZN.L",
                side=OrderSide.BUY,
                quantity=Decimal("10"),
                order_type=OrderType.MARKET,
                correlation_id="DEMO-STALE-CRED",
            )
        )
    except GatewayError as exc:
        lines.append(f"  - Expired credentials (Saxo)        : BLOCKED ({exc.code})")
    gw.clear_faults(BrokerId.SAXO)

    # [4] Failure & Recovery Scenario: DROP_AFTER_ACCEPT -> UNKNOWN -> Blocked Retry -> Breaker -> Reconcile
    lines.append("")
    lines.append("[4] Ambiguous Submission, Circuit Breaker & Reconciliation Recovery")
    gw.inject_fault(BrokerId.IBKR, FaultType.DROP_AFTER_ACCEPT, count=1)
    gw.inject_fault(BrokerId.IBKR, FaultType.DUPLICATE_FILL_EVENT, count=1)
    ambiguous_intent = OrderIntent(
        client_id="demo-desk",
        idempotency_key="demo-ambiguous-ibkr-001",
        target_broker=BrokerId.IBKR,
        canonical_symbol="AZN.L",
        expected_product_class=ProductClass.CASH_EQUITY,
        side=OrderSide.BUY,
        quantity=Decimal("20"),
        order_type=OrderType.MARKET,
        correlation_id="DEMO-FAULT-RECOVER",
    )
    amb_res = gw.submit_order(ambiguous_intent)
    lines.append(
        f"  - Step 1 (DROP_AFTER_ACCEPT)        : order_id={amb_res.order.order_id} -> state={amb_res.order.state.value} "
        f"(broker_order_id={amb_res.order.broker_order_id}, no failover)"
    )

    try:
        gw.submit_order(ambiguous_intent)
    except GatewayError as exc:
        lines.append(f"  - Step 2 (Replay while UNKNOWN)     : BLOCKED ({exc.code})")

    # Trip IBKR circuit breaker with a 2nd transport failure; verify Trading 212 stays unaffected
    gw.inject_fault(BrokerId.IBKR, FaultType.HTTP_503, count=1)
    gw.submit_order(
        OrderIntent(
            client_id="demo-desk",
            idempotency_key="demo-503-ibkr-002",
            target_broker=BrokerId.IBKR,
            canonical_symbol="SHEL.L",
            side=OrderSide.BUY,
            quantity=Decimal("10"),
            order_type=OrderType.MARKET,
        )
    )
    ibkr_cb = gw.circuit_breakers.snapshot(BrokerId.IBKR)["state"]
    t212_cb = gw.circuit_breakers.snapshot(BrokerId.TRADING212)["state"]
    lines.append(
        f"  - Step 3 (Per-broker breaker trip)  : ibkr={ibkr_cb} | trading212={t212_cb} (isolated; no silent failover)"
    )

    recon = gw.reconcile(broker=BrokerId.IBKR, correlation_id="DEMO-FAULT-RECOVER")
    resolved_order = gw.get_order(amb_res.order.order_id)
    lines.append(
        f"  - Step 4 (Reconciliation recovery)  : status={recon.status} | unknown_resolved={recon.unknown_orders_resolved} | "
        f"fills_ingested={recon.fills_ingested} | dup_fills_suppressed={recon.duplicate_fills_suppressed}"
    )
    lines.append(
        f"  - Step 5 (Resolved order + breaker) : order_id={resolved_order.order_id} -> state={resolved_order.state.value} "
        f"(broker_id={resolved_order.broker_order_id}), ibkr_breaker={gw.circuit_breakers.snapshot(BrokerId.IBKR)['state']}"
    )

    # [5] Aggregated Multi-Broker Portfolio
    portfolio = gw.get_portfolio()
    lines.append("")
    lines.append("[5] Aggregated Multi-Broker Portfolio (GBP Equivalent, Separated by Product Class)")
    lines.append(
        f"  - Totals           : cash=£{portfolio['totals']['total_cash_gbp']} | "
        f"margin_used=£{portfolio['totals']['total_margin_used_gbp']} | "
        f"margin_avail=£{portfolio['totals']['total_margin_available_gbp']}"
    )
    for pc, exp in portfolio["exposure_by_product_class"].items():
        lines.append(
            f"  - {pc:<16}: positions={exp['position_count']} | gross_mv=£{exp['gross_market_value_gbp']} | "
            f"net_mv=£{exp['net_market_value_gbp']} | margin_req=£{exp['margin_required_gbp']}"
        )
    lines.append("=" * 84)

    output = "\n".join(lines)
    print(output)
    result = {
        "output": output,
        "comparison": comparison_1,
        "reconciliation": recon.to_dict(),
        "portfolio": portfolio,
        "audit_count": len(gw.store.list_audit(limit=500)),
    }
    gw.close()
    return result
