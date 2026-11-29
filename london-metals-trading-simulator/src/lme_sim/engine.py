"""Discrete-event metals forward trading simulator with spread legging & reconciliation."""

from __future__ import annotations

import heapq
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from .calendar import PromptCalendar
from .contracts import ContractRegistry
from .controls import PreTradeController, RiskControlConfig
from .ledger import FillRecord, LedgerSummary, PortfolioLedger
from .market import MarketSnapshot, SyntheticMarketGenerator
from .types import (
    AlertSeverity,
    OrderSide,
    OrderStatus,
    OrderType,
    SpreadStrategy,
    format_utc_timestamp,
    parse_iso_date,
    parse_utc_timestamp,
    quantize_money,
    to_decimal,
)


@dataclass(frozen=True)
class AlertRecord:
    alert_id: str
    timestamp_utc: datetime
    correlation_id: str
    severity: AlertSeverity
    code: str
    message: str
    details: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class OrderExecutionReport:
    order_id: str
    client_order_id: str
    correlation_id: str
    timestamp_utc: datetime
    kind: str  # OUTRIGHT or SPREAD
    symbol: str
    status: OrderStatus
    requested_lots: int
    filled_lots_primary: int
    filled_lots_secondary: int = 0
    reason: str = ""
    fills: Tuple[FillRecord, ...] = ()
    reconciled_from_order_id: Optional[str] = None


@dataclass(order=True)
class SimEvent:
    timestamp_utc: datetime
    sequence: int
    payload: Dict[str, Any] = field(compare=False)


class DiscreteEventSimulator:
    """Deterministic discrete-event simulator for synthetic LME-inspired forwards."""

    def __init__(
        self,
        contracts: ContractRegistry,
        calendar: PromptCalendar,
        config: Dict[str, Any],
        run_id: str = "sim-run-001",
    ) -> None:
        self.contracts = contracts
        self.calendar = calendar
        self.config = config
        self.config_version = str(config.get("config_version", "1.0.0"))
        self.run_id = run_id

        market_cfg = config.get("market_generator", {})
        self.market_gen = SyntheticMarketGenerator(
            contracts=contracts,
            calendar=calendar,
            seed=int(market_cfg.get("seed", 20260615)),
            depth_levels=int(market_cfg.get("depth_levels", 5)),
        )

        carry_cfg = config.get("carry_assumptions", {})
        margin_cfg = config.get("margin_model", {})
        self.ledger = PortfolioLedger(
            contracts=contracts,
            initial_cash_usd=to_decimal(config.get("initial_cash_usd", "5000000.00")),
            annual_financing_rate=to_decimal(carry_cfg.get("annual_financing_rate", "0.0525")),
            day_count_basis=int(carry_cfg.get("day_count_basis", 365)),
            outright_im_rate=to_decimal(margin_cfg.get("outright_initial_margin_rate", "0.10")),
            spread_margin_credit=to_decimal(margin_cfg.get("spread_margin_credit", "0.75")),
        )

        self.risk_cfg = RiskControlConfig.from_dict(config.get("risk_controls", {}))
        self.controls = PreTradeController(contracts, calendar, self.risk_cfg)

        self._queue: List[SimEvent] = []
        self._seq = 0
        self._order_seq = 0
        self._fill_seq = 0
        self._alert_seq = 0

        self.current_snapshot: Optional[MarketSnapshot] = None
        self.snapshots: List[MarketSnapshot] = []
        self.reports: List[OrderExecutionReport] = []
        self.alerts: List[AlertRecord] = []
        self.audit_log: List[Dict[str, Any]] = []

    def _next_order_id(self) -> str:
        self._order_seq += 1
        return f"ORD-{self._order_seq:05d}"

    def _next_fill_id(self) -> str:
        self._fill_seq += 1
        return f"FILL-{self._fill_seq:05d}"

    def _emit_alert(
        self,
        timestamp_utc: datetime,
        correlation_id: str,
        severity: AlertSeverity,
        code: str,
        message: str,
        details: Optional[Dict[str, Any]] = None,
    ) -> AlertRecord:
        self._alert_seq += 1
        alert = AlertRecord(
            alert_id=f"ALT-{self._alert_seq:05d}",
            timestamp_utc=timestamp_utc,
            correlation_id=correlation_id,
            severity=severity,
            code=code,
            message=message,
            details=dict(details or {}),
        )
        self.alerts.append(alert)
        return alert

    def _log_audit(
        self,
        timestamp_utc: datetime,
        event_type: str,
        correlation_id: str,
        outcome: str,
        details: Dict[str, Any],
    ) -> None:
        self.audit_log.append(
            {
                "run_id": self.run_id,
                "config_version": self.config_version,
                "timestamp_utc": format_utc_timestamp(timestamp_utc),
                "event_type": event_type,
                "correlation_id": correlation_id,
                "outcome": outcome,
                "details": details,
            }
        )

    def schedule_event(self, payload: Dict[str, Any]) -> None:
        ts = parse_utc_timestamp(payload["timestamp_utc"])
        self._seq += 1
        heapq.heappush(self._queue, SimEvent(timestamp_utc=ts, sequence=self._seq, payload=dict(payload)))

    def schedule_events(self, events: List[Dict[str, Any]]) -> None:
        for evt in events:
            self.schedule_event(evt)

    def run_all(self, valuation_date: Optional[date] = None) -> LedgerSummary:
        val_date = (
            parse_iso_date(self.config.get("valuation_date", "2026-06-15"))
            if valuation_date is None
            else parse_iso_date(valuation_date)
        )
        while self._queue:
            evt = heapq.heappop(self._queue)
            self._dispatch_event(evt, val_date)
        if self.current_snapshot is None:
            raise RuntimeError("Simulation finished without any market snapshot")
        return self.ledger.summary(self.current_snapshot)

    def _dispatch_event(self, evt: SimEvent, valuation_date: date) -> None:
        etype = evt.payload["type"]
        if etype == "MARKET_SNAPSHOT":
            self._handle_market_snapshot(evt.timestamp_utc, evt.payload, valuation_date)
        elif etype == "SUBMIT_OUTRIGHT":
            self._handle_outright_order(evt.timestamp_utc, evt.payload)
        elif etype == "SUBMIT_SPREAD":
            self._handle_spread_order(evt.timestamp_utc, evt.payload)
        elif etype == "ACCRUE_CARRY":
            self._handle_accrue_carry(evt.timestamp_utc, evt.payload)
        else:
            raise ValueError(f"Unsupported event type: {etype!r}")

    def _handle_market_snapshot(
        self,
        timestamp_utc: datetime,
        payload: Dict[str, Any],
        valuation_date: date,
    ) -> None:
        snap_id = payload.get("event_id", f"snap-{len(self.snapshots) + 1:03d}")
        slope = payload.get("curve_slope_bps_per_month")
        snap = self.market_gen.generate_snapshot(
            snapshot_id=snap_id,
            valuation_date=valuation_date,
            as_of_utc=timestamp_utc,
            regime=str(payload.get("regime", "contango")),
            spot_shock_pct=to_decimal(payload.get("spot_shock_pct", "0.00"), "spot_shock_pct"),
            curve_slope_bps_per_month=to_decimal(slope, "curve_slope_bps_per_month")
            if slope is not None
            else None,
            depth_scale=to_decimal(payload.get("depth_scale", "1.00"), "depth_scale"),
            depth_overrides=payload.get("depth_overrides"),
        )
        self.current_snapshot = snap
        self.snapshots.append(snap)
        self._log_audit(
            timestamp_utc,
            "MARKET_SNAPSHOT",
            payload.get("correlation_id", snap_id),
            "APPLIED",
            {"snapshot_id": snap.snapshot_id, "regime": snap.regime},
        )
        self._check_post_event_margin(timestamp_utc, payload.get("correlation_id", snap_id))

    def _check_post_event_margin(self, timestamp_utc: datetime, correlation_id: str) -> None:
        if self.current_snapshot is None:
            return
        summary = self.ledger.summary(self.current_snapshot)
        if summary.margin_utilization_ratio > self.risk_cfg.max_margin_utilization_ratio:
            self._emit_alert(
                timestamp_utc=timestamp_utc,
                correlation_id=correlation_id,
                severity=AlertSeverity.CRITICAL,
                code="MARGIN_UTILIZATION_BREACH",
                message=(
                    f"Initial margin utilization {summary.margin_utilization_ratio} exceeds "
                    f"threshold {self.risk_cfg.max_margin_utilization_ratio}"
                ),
                details={
                    "initial_margin_usd": str(summary.initial_margin_usd),
                    "net_equity_usd": str(summary.net_equity_usd),
                    "utilization": str(summary.margin_utilization_ratio),
                },
            )

    def _handle_outright_order(
        self,
        timestamp_utc: datetime,
        payload: Dict[str, Any],
    ) -> OrderExecutionReport:
        client_order_id = str(payload["client_order_id"])
        correlation_id = str(payload.get("correlation_id", client_order_id))
        symbol = str(payload["symbol"])
        lots = payload["lots"]

        # Reconciliation before ambiguous retry
        prior = self.controls.lookup_prior_order(client_order_id)
        if prior is not None:
            self._emit_alert(
                timestamp_utc=timestamp_utc,
                correlation_id=correlation_id,
                severity=AlertSeverity.WARNING,
                code="DUPLICATE_ORDER_RECONCILED",
                message=(
                    f"Blocked ambiguous retry for client_order_id={client_order_id!r}; "
                    f"reconciled against prior order {prior['order_id']} ({prior['status']})"
                ),
                details={"client_order_id": client_order_id, "prior_order": prior},
            )
            rep = OrderExecutionReport(
                order_id=self._next_order_id(),
                client_order_id=client_order_id,
                correlation_id=correlation_id,
                timestamp_utc=timestamp_utc,
                kind="OUTRIGHT",
                symbol=symbol,
                status=OrderStatus.DUPLICATE_RECONCILED,
                requested_lots=int(lots) if isinstance(lots, int) else 0,
                filled_lots_primary=0,
                reason=f"Reconciled duplicate client_order_id against {prior['order_id']}",
                reconciled_from_order_id=prior["order_id"],
            )
            self.reports.append(rep)
            self._log_audit(
                timestamp_utc,
                "SUBMIT_OUTRIGHT",
                correlation_id,
                rep.status.value,
                {"client_order_id": client_order_id, "reconciled_from": prior["order_id"]},
            )
            return rep

        side = OrderSide(str(payload["side"]).upper())
        order_type = OrderType(str(payload.get("order_type", "MARKET")).upper())
        limit_price = (
            to_decimal(payload["limit_price"], "limit_price")
            if payload.get("limit_price") is not None
            else None
        )
        prompt_date = parse_iso_date(payload["prompt_date"])

        check = self.controls.validate_outright(
            snapshot=self.current_snapshot,
            ledger=self.ledger,
            current_utc=timestamp_utc,
            symbol=symbol,
            prompt_date=prompt_date,
            side=side,
            lots=lots,
            order_type=order_type,
            limit_price=limit_price,
        )
        order_id = self._next_order_id()
        if not check.passed:
            self._emit_alert(
                timestamp_utc=timestamp_utc,
                correlation_id=correlation_id,
                severity=AlertSeverity.WARNING,
                code=check.code,
                message=check.reason,
                details={"client_order_id": client_order_id, **check.details},
            )
            rep = OrderExecutionReport(
                order_id=order_id,
                client_order_id=client_order_id,
                correlation_id=correlation_id,
                timestamp_utc=timestamp_utc,
                kind="OUTRIGHT",
                symbol=symbol,
                status=OrderStatus.REJECTED,
                requested_lots=int(lots) if isinstance(lots, int) and not isinstance(lots, bool) else 0,
                filled_lots_primary=0,
                reason=f"{check.code}: {check.reason}",
            )
            self.reports.append(rep)
            self.controls.register_order_outcome(
                client_order_id, {"order_id": order_id, "status": rep.status.value}
            )
            self._log_audit(
                timestamp_utc,
                "SUBMIT_OUTRIGHT",
                correlation_id,
                rep.status.value,
                {"order_id": order_id, "reason": rep.reason},
            )
            return rep

        assert self.current_snapshot is not None
        spec = self.contracts.get(symbol)
        book = self.current_snapshot.get_or_build_book(spec, prompt_date)
        exec_limit = limit_price if order_type is OrderType.LIMIT else None
        raw_fills = (
            book.consume_asks(lots, exec_limit)
            if side is OrderSide.BUY
            else book.consume_bids(lots, exec_limit)
        )

        fill_records: List[FillRecord] = []
        total_filled = 0
        for fill_px, fill_lots in raw_fills:
            tonnes = spec.lots_to_tonnes(fill_lots)
            fill = FillRecord(
                fill_id=self._next_fill_id(),
                order_id=order_id,
                correlation_id=correlation_id,
                timestamp_utc=timestamp_utc,
                symbol=symbol,
                prompt_date=prompt_date,
                side=side,
                lots=fill_lots,
                tonnes=tonnes,
                price=fill_px,
                notional_usd=quantize_money(tonnes * fill_px),
                leg_role="OUTRIGHT",
            )
            self.ledger.record_fill(fill)
            fill_records.append(fill)
            total_filled += fill_lots

        if total_filled == lots:
            status = OrderStatus.FILLED
            reason = "Outright order filled"
        elif total_filled > 0:
            status = OrderStatus.PARTIALLY_FILLED
            reason = f"Outright partially filled ({total_filled}/{lots} lots)"
        else:
            status = OrderStatus.UNFILLED
            reason = "No liquidity at specified limit price"

        rep = OrderExecutionReport(
            order_id=order_id,
            client_order_id=client_order_id,
            correlation_id=correlation_id,
            timestamp_utc=timestamp_utc,
            kind="OUTRIGHT",
            symbol=symbol,
            status=status,
            requested_lots=lots,
            filled_lots_primary=total_filled,
            reason=reason,
            fills=tuple(fill_records),
        )
        self.reports.append(rep)
        self.controls.register_order_outcome(
            client_order_id,
            {"order_id": order_id, "status": rep.status.value, "filled_lots": total_filled},
        )
        self._log_audit(
            timestamp_utc,
            "SUBMIT_OUTRIGHT",
            correlation_id,
            rep.status.value,
            {
                "order_id": order_id,
                "symbol": symbol,
                "prompt_date": prompt_date.isoformat(),
                "side": side.value,
                "requested_lots": lots,
                "filled_lots": total_filled,
            },
        )
        self._check_post_event_margin(timestamp_utc, correlation_id)
        return rep

    def _handle_spread_order(
        self,
        timestamp_utc: datetime,
        payload: Dict[str, Any],
    ) -> OrderExecutionReport:
        client_order_id = str(payload["client_order_id"])
        correlation_id = str(payload.get("correlation_id", client_order_id))
        symbol = str(payload["symbol"])
        lots = payload["lots"]

        # Reconciliation before ambiguous retry
        prior = self.controls.lookup_prior_order(client_order_id)
        if prior is not None:
            self._emit_alert(
                timestamp_utc=timestamp_utc,
                correlation_id=correlation_id,
                severity=AlertSeverity.WARNING,
                code="DUPLICATE_ORDER_RECONCILED",
                message=(
                    f"Blocked ambiguous retry for spread client_order_id={client_order_id!r}; "
                    f"reconciled against prior order {prior['order_id']} ({prior['status']})"
                ),
                details={"client_order_id": client_order_id, "prior_order": prior},
            )
            rep = OrderExecutionReport(
                order_id=self._next_order_id(),
                client_order_id=client_order_id,
                correlation_id=correlation_id,
                timestamp_utc=timestamp_utc,
                kind="SPREAD",
                symbol=symbol,
                status=OrderStatus.DUPLICATE_RECONCILED,
                requested_lots=int(lots) if isinstance(lots, int) else 0,
                filled_lots_primary=0,
                filled_lots_secondary=0,
                reason=f"Reconciled duplicate client_order_id against {prior['order_id']}",
                reconciled_from_order_id=prior["order_id"],
            )
            self.reports.append(rep)
            self._log_audit(
                timestamp_utc,
                "SUBMIT_SPREAD",
                correlation_id,
                rep.status.value,
                {"client_order_id": client_order_id, "reconciled_from": prior["order_id"]},
            )
            return rep

        strategy = SpreadStrategy(str(payload["strategy"]).upper())
        order_type = OrderType(str(payload.get("order_type", "MARKET")).upper())
        near_prompt = parse_iso_date(payload["near_prompt_date"])
        far_prompt = parse_iso_date(payload["far_prompt_date"])
        near_limit = (
            to_decimal(payload["near_limit_price"], "near_limit_price")
            if payload.get("near_limit_price") is not None
            else None
        )
        far_limit = (
            to_decimal(payload["far_limit_price"], "far_limit_price")
            if payload.get("far_limit_price") is not None
            else None
        )

        check = self.controls.validate_spread(
            snapshot=self.current_snapshot,
            ledger=self.ledger,
            current_utc=timestamp_utc,
            symbol=symbol,
            near_prompt_date=near_prompt,
            far_prompt_date=far_prompt,
            strategy=strategy,
            lots=lots,
            order_type=order_type,
            near_limit_price=near_limit,
            far_limit_price=far_limit,
        )
        order_id = self._next_order_id()
        if not check.passed:
            self._emit_alert(
                timestamp_utc=timestamp_utc,
                correlation_id=correlation_id,
                severity=AlertSeverity.WARNING,
                code=check.code,
                message=check.reason,
                details={"client_order_id": client_order_id, **check.details},
            )
            rep = OrderExecutionReport(
                order_id=order_id,
                client_order_id=client_order_id,
                correlation_id=correlation_id,
                timestamp_utc=timestamp_utc,
                kind="SPREAD",
                symbol=symbol,
                status=OrderStatus.REJECTED,
                requested_lots=int(lots) if isinstance(lots, int) and not isinstance(lots, bool) else 0,
                filled_lots_primary=0,
                filled_lots_secondary=0,
                reason=f"{check.code}: {check.reason}",
            )
            self.reports.append(rep)
            self.controls.register_order_outcome(
                client_order_id, {"order_id": order_id, "status": rep.status.value}
            )
            self._log_audit(
                timestamp_utc,
                "SUBMIT_SPREAD",
                correlation_id,
                rep.status.value,
                {"order_id": order_id, "reason": rep.reason},
            )
            return rep

        assert self.current_snapshot is not None
        spec = self.contracts.get(symbol)
        near_side = OrderSide.BUY if strategy is SpreadStrategy.BORROW else OrderSide.SELL
        far_side = OrderSide.SELL if strategy is SpreadStrategy.BORROW else OrderSide.BUY

        near_book = self.current_snapshot.get_or_build_book(spec, near_prompt)
        far_book = self.current_snapshot.get_or_build_book(spec, far_prompt)

        near_exec_limit = near_limit if order_type is OrderType.LIMIT else None
        far_exec_limit = far_limit if order_type is OrderType.LIMIT else None

        near_raw = (
            near_book.consume_asks(lots, near_exec_limit)
            if near_side is OrderSide.BUY
            else near_book.consume_bids(lots, near_exec_limit)
        )
        far_raw = (
            far_book.consume_asks(lots, far_exec_limit)
            if far_side is OrderSide.BUY
            else far_book.consume_bids(lots, far_exec_limit)
        )

        fill_records: List[FillRecord] = []
        near_filled = 0
        for px, fl in near_raw:
            tonnes = spec.lots_to_tonnes(fl)
            fill = FillRecord(
                fill_id=self._next_fill_id(),
                order_id=order_id,
                correlation_id=correlation_id,
                timestamp_utc=timestamp_utc,
                symbol=symbol,
                prompt_date=near_prompt,
                side=near_side,
                lots=fl,
                tonnes=tonnes,
                price=px,
                notional_usd=quantize_money(tonnes * px),
                leg_role="SPREAD_NEAR",
            )
            self.ledger.record_fill(fill)
            fill_records.append(fill)
            near_filled += fl

        far_filled = 0
        for px, fl in far_raw:
            tonnes = spec.lots_to_tonnes(fl)
            fill = FillRecord(
                fill_id=self._next_fill_id(),
                order_id=order_id,
                correlation_id=correlation_id,
                timestamp_utc=timestamp_utc,
                symbol=symbol,
                prompt_date=far_prompt,
                side=far_side,
                lots=fl,
                tonnes=tonnes,
                price=px,
                notional_usd=quantize_money(tonnes * px),
                leg_role="SPREAD_FAR",
            )
            self.ledger.record_fill(fill)
            fill_records.append(fill)
            far_filled += fl

        if near_filled == lots and far_filled == lots:
            status = OrderStatus.FILLED
            reason = f"Calendar spread ({strategy.value}) fully filled on both legs"
        elif near_filled > 0 or far_filled > 0:
            status = OrderStatus.PARTIALLY_FILLED
            reason = (
                f"Calendar spread ({strategy.value}) partially filled: "
                f"near={near_filled}/{lots} lots ({near_prompt.isoformat()}), "
                f"far={far_filled}/{lots} lots ({far_prompt.isoformat()})"
            )
        else:
            status = OrderStatus.UNFILLED
            reason = "Calendar spread unfilled on both legs"

        # Legging risk alert whenever near and far legs fill unevenly
        imbalance_lots = abs(near_filled - far_filled)
        if imbalance_lots > 0:
            unhedged_leg = "NEAR" if near_filled > far_filled else "FAR"
            unhedged_prompt = near_prompt if near_filled > far_filled else far_prompt
            severity = (
                AlertSeverity.CRITICAL
                if imbalance_lots > self.risk_cfg.max_unhedged_spread_leg_lots
                else AlertSeverity.WARNING
            )
            self._emit_alert(
                timestamp_utc=timestamp_utc,
                correlation_id=correlation_id,
                severity=severity,
                code="PARTIAL_SPREAD_LEG_IMBALANCE",
                message=(
                    f"Partial spread fill created separate maturity exposures on {symbol}: "
                    f"near {near_prompt.isoformat()} filled {near_filled} lots vs "
                    f"far {far_prompt.isoformat()} filled {far_filled} lots "
                    f"({imbalance_lots} unhedged {unhedged_leg} lots = {spec.lots_to_tonnes(imbalance_lots)}t)"
                ),
                details={
                    "order_id": order_id,
                    "symbol": symbol,
                    "strategy": strategy.value,
                    "near_prompt_date": near_prompt.isoformat(),
                    "far_prompt_date": far_prompt.isoformat(),
                    "near_filled_lots": near_filled,
                    "far_filled_lots": far_filled,
                    "matched_spread_lots": min(near_filled, far_filled),
                    "unhedged_lots": imbalance_lots,
                    "unhedged_tonnes": str(spec.lots_to_tonnes(imbalance_lots)),
                    "unhedged_leg": unhedged_leg,
                    "unhedged_prompt_date": unhedged_prompt.isoformat(),
                },
            )

        rep = OrderExecutionReport(
            order_id=order_id,
            client_order_id=client_order_id,
            correlation_id=correlation_id,
            timestamp_utc=timestamp_utc,
            kind="SPREAD",
            symbol=symbol,
            status=status,
            requested_lots=lots,
            filled_lots_primary=near_filled,
            filled_lots_secondary=far_filled,
            reason=reason,
            fills=tuple(fill_records),
        )
        self.reports.append(rep)
        self.controls.register_order_outcome(
            client_order_id,
            {
                "order_id": order_id,
                "status": rep.status.value,
                "near_filled_lots": near_filled,
                "far_filled_lots": far_filled,
            },
        )
        self._log_audit(
            timestamp_utc,
            "SUBMIT_SPREAD",
            correlation_id,
            rep.status.value,
            {
                "order_id": order_id,
                "symbol": symbol,
                "strategy": strategy.value,
                "near_prompt_date": near_prompt.isoformat(),
                "far_prompt_date": far_prompt.isoformat(),
                "requested_lots": lots,
                "near_filled_lots": near_filled,
                "far_filled_lots": far_filled,
                "imbalance_lots": imbalance_lots,
            },
        )
        self._check_post_event_margin(timestamp_utc, correlation_id)
        return rep

    def _handle_accrue_carry(
        self,
        timestamp_utc: datetime,
        payload: Dict[str, Any],
    ) -> None:
        if self.current_snapshot is None:
            raise RuntimeError("Cannot accrue carry without an active market snapshot")
        days = int(payload.get("days", 1))
        rec = self.ledger.accrue_carry(timestamp_utc, self.current_snapshot, days=days)
        self._log_audit(
            timestamp_utc,
            "ACCRUE_CARRY",
            str(payload.get("correlation_id", payload.get("event_id", "carry"))),
            "APPLIED",
            {
                "days": days,
                "financing_cost_usd": str(rec.financing_cost_usd),
                "warehouse_rent_usd": str(rec.warehouse_rent_usd),
                "total_carry_usd": str(rec.total_carry_usd),
            },
        )
        self._check_post_event_margin(timestamp_utc, str(payload.get("event_id", "carry")))
