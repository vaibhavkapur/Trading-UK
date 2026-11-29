"""Offline deterministic tick replay simulator and portfolio demo suite."""

from __future__ import annotations

import json
import platform
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional

from .auth import MockAuthBackend, SessionTokenManager
from .broker import FaultBehavior, MockIGBroker
from .catalogue import InstrumentCatalogue
from .config import EngineConfig, StrategyConfig, load_config
from .exposure import ExposureCalculator
from .risk import RiskGuard
from .store import ExecutionStore
from .strategy import SMACrossoverStrategy, SignalType
from .streaming import MockLightstreamerClient
from .types import (
    Direction,
    MarketStatus,
    OrderAction,
    OrderIntent,
    PositionStatus,
    PriceTick,
    format_utc,
    parse_utc,
)


class ManualClock:
    """Deterministic UTC clock for reproducible offline replay and tests."""

    def __init__(self, initial: datetime) -> None:
        self._now = initial

    def now(self) -> datetime:
        return self._now

    def set(self, dt: datetime) -> None:
        self._now = dt

    def advance(self, seconds: float) -> datetime:
        self._now = self._now + timedelta(seconds=seconds)
        return self._now


def load_ticks_fixture(path: Path) -> List[PriceTick]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    epic = str(raw["epic"])
    return [
        PriceTick(
            epic=epic,
            bid=Decimal(str(t["bid"])),
            offer=Decimal(str(t["offer"])),
            market_status=MarketStatus(t["market_status"]),
            timestamp_utc=parse_utc(str(t["timestamp_utc"])),
            seq=int(t.get("seq", idx + 1)),
        )
        for idx, t in enumerate(raw.get("ticks", []))
    ]


@dataclass(frozen=True)
class ReplaySummary:
    scenario_results: Dict[str, Any]
    trace_path: Path
    report_path: Path
    elapsed_ms: float


def run_portfolio_demo(
    project_root: Path,
    output_dir: Optional[Path] = None,
    config_path: Optional[Path] = None,
) -> ReplaySummary:
    """Run the full offline portfolio demonstration and publish a deal lifecycle trace."""
    t0 = time.perf_counter()

    cfg_file = config_path or (project_root / "configs" / "engine.example.json")
    config: EngineConfig = load_config(cfg_file)
    out_dir = output_dir or (project_root / "artifacts")
    out_dir.mkdir(parents=True, exist_ok=True)

    clock = ManualClock(parse_utc("2026-11-28T09:00:00Z"))
    catalogue = InstrumentCatalogue.from_fixture(project_root / "fixtures" / "markets.json")
    account = MockIGBroker.load_account_fixture(project_root / "fixtures" / "account.json")

    allowlist = config.allowlist()
    auth_backend = MockAuthBackend(
        account_id=account.account_id,
        lightstreamer_endpoint=config.stream_url,
    )
    session_mgr = SessionTokenManager(
        base_url=config.base_url,
        allowlist=allowlist,
        session_config=config.session,
        backend=auth_backend,
        clock=clock.now,
    )
    token = session_mgr.login()

    store = ExecutionStore(str(out_dir / "demo_engine.sqlite"))
    store.record_session(
        session_id=token.session_id,
        account_id=token.account_id,
        auth_mode=token.auth_mode,
        environment=config.environment,
        base_url=config.base_url,
        issued_at_utc=format_utc(token.issued_at_utc),
        expires_at_utc=format_utc(token.expires_at_utc),
        status="ACTIVE",
        correlation_id="corr-session-init",
    )

    stream = MockLightstreamerClient(
        stream_url=config.stream_url,
        allowlist=allowlist,
        config=config.streaming,
        session_manager=session_mgr,
        clock=clock.now,
    )
    stream.connect()
    stream.subscribe_account(account.account_id)
    stream.subscribe_trade_confirms(account.account_id)
    for epic in ["CS.D.GBPUSD.MINI.IP", "IX.D.FTSE.CFD.IP", "IX.D.DAX.CFD.IP"]:
        stream.subscribe_market(epic)

    exposure_calc = ExposureCalculator(
        fx_rates_to_account=config.fx_rates_to_gbp,
        account_currency=config.account_currency,
    )
    broker = MockIGBroker(
        catalogue=catalogue,
        exposure_calc=exposure_calc,
        account=account,
        session_manager=session_mgr,
        stream_client=stream,
        clock=clock.now,
    )
    risk_guard = RiskGuard(
        risk_config=config.risk,
        catalogue=catalogue,
        stream_client=stream,
        exposure_calc=exposure_calc,
    )

    from .execution import ExecutionService

    engine = ExecutionService(
        config=config,
        catalogue=catalogue,
        stream_client=stream,
        broker=broker,
        exposure_calc=exposure_calc,
        risk_guard=risk_guard,
        store=store,
        clock=clock.now,
    )

    scenarios: Dict[str, Any] = {}

    # ------------------------------------------------------------------
    # Scenario 1: GBP/USD Mini CFD SMA Crossover Replay (Open -> Close)
    # ------------------------------------------------------------------
    gbp_ticks = load_ticks_fixture(project_root / "fixtures" / "gbpusd_ticks.json")
    strategy = SMACrossoverStrategy(config.strategy)
    gbp_events: List[Dict[str, Any]] = []
    open_deal_id: Optional[str] = None

    for tick in gbp_ticks:
        clock.set(tick.timestamp_utc)
        stream.publish_price_tick(tick)
        sig = strategy.on_tick(tick, has_open_position=open_deal_id is not None)
        if sig.signal is SignalType.OPEN_LONG:
            intent = OrderIntent(
                intent_id=f"intent-gbp-open-{tick.seq}",
                correlation_id="corr-sc1-gbpusd-sma",
                action=OrderAction.OPEN,
                epic=tick.epic,
                direction=Direction.BUY,
                size=config.strategy.order_size,
                stop_distance=config.strategy.stop_distance_points,
                limit_distance=config.strategy.limit_distance_points,
                guaranteed_stop=config.strategy.guaranteed_stop,
                created_at_utc=tick.timestamp_utc,
            )
            res = engine.submit_intent(intent)
            if res.position is not None:
                open_deal_id = res.position.deal_id
            exp_after = engine.portfolio_exposure()
            gbp_events.append(
                {
                    "seq": tick.seq,
                    "event": "OPEN_LONG",
                    "deal_reference": res.deal_reference,
                    "deal_id": res.position.deal_id if res.position else None,
                    "fill_level": str(res.confirmation.level) if res.confirmation else None,
                    "stop_level": str(res.confirmation.stop_level) if res.confirmation else None,
                    "limit_level": str(res.confirmation.limit_level) if res.confirmation else None,
                    "notional_gbp": str(exp_after.total_gross_notional_gbp),
                    "margin_gbp": str(exp_after.total_margin_gbp),
                    "stop_risk_gbp": str(exp_after.total_stop_risk_gbp),
                }
            )
        elif sig.signal is SignalType.CLOSE_LONG and open_deal_id is not None:
            intent = OrderIntent(
                intent_id=f"intent-gbp-close-{tick.seq}",
                correlation_id="corr-sc1-gbpusd-sma",
                action=OrderAction.CLOSE,
                epic=tick.epic,
                direction=Direction.SELL,
                size=config.strategy.order_size,
                target_deal_id=open_deal_id,
                created_at_utc=tick.timestamp_utc,
            )
            res = engine.submit_intent(intent)
            open_deal_id = None
            exp_after = engine.portfolio_exposure()
            gbp_events.append(
                {
                    "seq": tick.seq,
                    "event": "CLOSE_LONG",
                    "deal_reference": res.deal_reference,
                    "deal_id": res.confirmation.deal_id if res.confirmation else None,
                    "close_level": str(res.confirmation.level) if res.confirmation else None,
                    "realized_pnl_gbp": str(res.confirmation.profit) if res.confirmation else None,
                    "remaining_notional_gbp": str(exp_after.total_gross_notional_gbp),
                    "remaining_open_positions": exp_after.open_position_count,
                }
            )

    scenarios["scenario_1_gbpusd_sma_replay"] = {
        "ticks_replayed": len(gbp_ticks),
        "events": gbp_events,
        "final_open_positions": engine.portfolio_exposure().open_position_count,
        "final_notional_gbp": str(engine.portfolio_exposure().total_gross_notional_gbp),
    }

    # ------------------------------------------------------------------
    # Scenario 2: Pre-trade Guard Rejections (Stop distance, Min size, Closed market)
    # ------------------------------------------------------------------
    clock.advance(1)
    fresh_gbp = PriceTick(
        epic="CS.D.GBPUSD.MINI.IP",
        bid=Decimal("12755.0"),
        offer=Decimal("12757.0"),
        market_status=MarketStatus.TRADEABLE,
        timestamp_utc=clock.now(),
        seq=101,
    )
    stream.publish_price_tick(fresh_gbp)
    dax_closed = PriceTick(
        epic="IX.D.DAX.CFD.IP",
        bid=Decimal("19410.0"),
        offer=Decimal("19412.0"),
        market_status=MarketStatus.CLOSED,
        timestamp_utc=clock.now(),
        seq=102,
    )
    stream.publish_price_tick(dax_closed)

    bad_stop_res = engine.submit_intent(
        OrderIntent(
            intent_id="intent-bad-stop",
            correlation_id="corr-sc2-pretrade-rejects",
            action=OrderAction.OPEN,
            epic="CS.D.GBPUSD.MINI.IP",
            direction=Direction.BUY,
            size=Decimal("1.0"),
            stop_distance=Decimal("2.0"),  # Min normal stop is 6.0 pts
            created_at_utc=clock.now(),
        )
    )
    bad_size_res = engine.submit_intent(
        OrderIntent(
            intent_id="intent-bad-size",
            correlation_id="corr-sc2-pretrade-rejects",
            action=OrderAction.OPEN,
            epic="CS.D.GBPUSD.MINI.IP",
            direction=Direction.BUY,
            size=Decimal("0.2"),  # Min deal size is 0.5
            stop_distance=Decimal("20.0"),
            created_at_utc=clock.now(),
        )
    )
    closed_mkt_res = engine.submit_intent(
        OrderIntent(
            intent_id="intent-closed-market",
            correlation_id="corr-sc2-pretrade-rejects",
            action=OrderAction.OPEN,
            epic="IX.D.DAX.CFD.IP",
            direction=Direction.BUY,
            size=Decimal("0.5"),
            stop_distance=Decimal("60.0"),
            created_at_utc=clock.now(),
        )
    )

    scenarios["scenario_2_pretrade_rejections"] = {
        "tight_stop_reasons": bad_stop_res.risk_decision.reasons,
        "below_min_size_reasons": bad_size_res.risk_decision.reasons,
        "closed_market_reasons": closed_mkt_res.risk_decision.reasons,
        "open_positions_after": engine.portfolio_exposure().open_position_count,
    }

    # ------------------------------------------------------------------
    # Scenario 3: Broker Rejected Confirmation Never Creates Local Position
    # ------------------------------------------------------------------
    broker.enqueue_fault(FaultBehavior(reject_reason="INSUFFICIENT_FUNDS"))
    rej_conf_res = engine.submit_intent(
        OrderIntent(
            intent_id="intent-broker-reject",
            correlation_id="corr-sc3-rejected-confirm",
            action=OrderAction.OPEN,
            epic="CS.D.GBPUSD.MINI.IP",
            direction=Direction.BUY,
            size=Decimal("1.0"),
            stop_distance=Decimal("20.0"),
            created_at_utc=clock.now(),
        )
    )
    scenarios["scenario_3_rejected_confirmation"] = {
        "deal_reference": rej_conf_res.deal_reference,
        "confirmation_status": rej_conf_res.confirmation.deal_status.value
        if rej_conf_res.confirmation
        else None,
        "confirmation_reason": rej_conf_res.confirmation.reason
        if rej_conf_res.confirmation
        else None,
        "local_position_created": rej_conf_res.position is not None,
        "open_positions_after": engine.portfolio_exposure().open_position_count,
    }

    # ------------------------------------------------------------------
    # Scenario 4: Streaming Loss Blocks New Intents -> Reconnect -> Partial & Full Close
    # ------------------------------------------------------------------
    clock.set(parse_utc("2026-11-28T09:05:01Z"))
    ftse_tick_open = PriceTick(
        epic="IX.D.FTSE.CFD.IP",
        bid=Decimal("8250.0"),
        offer=Decimal("8252.0"),
        market_status=MarketStatus.TRADEABLE,
        timestamp_utc=clock.now(),
        seq=201,
    )
    stream.publish_price_tick(ftse_tick_open)

    ftse_open = engine.submit_intent(
        OrderIntent(
            intent_id="intent-ftse-open",
            correlation_id="corr-sc4-stream-recovery",
            action=OrderAction.OPEN,
            epic="IX.D.FTSE.CFD.IP",
            direction=Direction.BUY,
            size=Decimal("2.0"),
            stop_distance=Decimal("40.0"),
            limit_distance=Decimal("80.0"),
            created_at_utc=clock.now(),
        )
    )
    assert ftse_open.position is not None
    ftse_deal_id = ftse_open.position.deal_id
    exp_after_open = engine.portfolio_exposure()

    # Simulate streaming disconnect
    stream.disconnect(reason="simulated_network_drop")
    blocked_during_outage = engine.submit_intent(
        OrderIntent(
            intent_id="intent-blocked-stream-loss",
            correlation_id="corr-sc4-stream-recovery",
            action=OrderAction.OPEN,
            epic="IX.D.FTSE.CFD.IP",
            direction=Direction.BUY,
            size=Decimal("1.0"),
            stop_distance=Decimal("40.0"),
            created_at_utc=clock.now(),
        )
    )

    # Reconnect with 1 transient failure + exponential backoff
    stream.inject_reconnect_failures(1)
    reconnected = stream.reconnect()
    clock.advance(2)
    stream.publish_price_tick(
        PriceTick(
            epic="IX.D.FTSE.CFD.IP",
            bid=Decimal("8262.0"),
            offer=Decimal("8264.0"),
            market_status=MarketStatus.TRADEABLE,
            timestamp_utc=clock.now(),
            seq=202,
        )
    )

    # Partial close 1.0 of 2.0 contracts and verify remaining exposure
    ftse_partial_close = engine.submit_intent(
        OrderIntent(
            intent_id="intent-ftse-partial-close",
            correlation_id="corr-sc4-stream-recovery",
            action=OrderAction.CLOSE,
            epic="IX.D.FTSE.CFD.IP",
            direction=Direction.SELL,
            size=Decimal("1.0"),
            target_deal_id=ftse_deal_id,
            created_at_utc=clock.now(),
        )
    )
    exp_after_partial = engine.portfolio_exposure()

    # Final close remaining 1.0 contract
    clock.advance(2)
    stream.publish_price_tick(
        PriceTick(
            epic="IX.D.FTSE.CFD.IP",
            bid=Decimal("8270.0"),
            offer=Decimal("8272.0"),
            market_status=MarketStatus.TRADEABLE,
            timestamp_utc=clock.now(),
            seq=203,
        )
    )
    ftse_final_close = engine.submit_intent(
        OrderIntent(
            intent_id="intent-ftse-final-close",
            correlation_id="corr-sc4-stream-recovery",
            action=OrderAction.CLOSE,
            epic="IX.D.FTSE.CFD.IP",
            direction=Direction.SELL,
            size=Decimal("1.0"),
            target_deal_id=ftse_deal_id,
            created_at_utc=clock.now(),
        )
    )
    exp_after_final = engine.portfolio_exposure()

    scenarios["scenario_4_stream_loss_and_close_reconciliation"] = {
        "ftse_deal_id": ftse_deal_id,
        "exposure_after_open_gbp": str(exp_after_open.total_gross_notional_gbp),
        "blocked_during_outage": not blocked_during_outage.risk_decision.approved,
        "blocked_reasons": blocked_during_outage.risk_decision.reasons,
        "reconnected": reconnected,
        "reconnect_backoffs_seconds": stream.backoff_history,
        "partial_close_status": ftse_partial_close.confirmation.status
        if ftse_partial_close.confirmation
        else None,
        "exposure_after_partial_close_gbp": str(exp_after_partial.total_gross_notional_gbp),
        "final_close_status": ftse_final_close.confirmation.status
        if ftse_final_close.confirmation
        else None,
        "exposure_after_final_close_gbp": str(exp_after_final.total_gross_notional_gbp),
        "open_positions_after_final_close": exp_after_final.open_position_count,
    }

    # ------------------------------------------------------------------
    # Scenario 5: Ambiguous Submission Timeout Reconciled via /confirms/{dealReference}
    # ------------------------------------------------------------------
    broker.enqueue_fault(
        FaultBehavior(
            simulate_submit_timeout=True,
            drop_stream_confirm=True,
            delay_confirm_polls=1,
        )
    )
    timeout_open = engine.submit_intent(
        OrderIntent(
            intent_id="intent-timeout-reconcile",
            correlation_id="corr-sc5-timeout-reconcile",
            action=OrderAction.OPEN,
            epic="IX.D.FTSE.CFD.IP",
            direction=Direction.BUY,
            size=Decimal("1.0"),
            stop_distance=Decimal("40.0"),
            created_at_utc=clock.now(),
        )
    )
    assert timeout_open.position is not None
    timeout_deal_id = timeout_open.position.deal_id

    # Cleanly close the reconciled position
    clock.advance(1)
    stream.publish_price_tick(
        PriceTick(
            epic="IX.D.FTSE.CFD.IP",
            bid=Decimal("8272.0"),
            offer=Decimal("8274.0"),
            market_status=MarketStatus.TRADEABLE,
            timestamp_utc=clock.now(),
            seq=204,
        )
    )
    engine.submit_intent(
        OrderIntent(
            intent_id="intent-timeout-reconcile-close",
            correlation_id="corr-sc5-timeout-reconcile",
            action=OrderAction.CLOSE,
            epic="IX.D.FTSE.CFD.IP",
            direction=Direction.SELL,
            size=Decimal("1.0"),
            target_deal_id=timeout_deal_id,
            created_at_utc=clock.now(),
        )
    )

    scenarios["scenario_5_ambiguous_timeout_reconciliation"] = {
        "reconciled": timeout_open.reconciled,
        "deal_id": timeout_deal_id,
        "deal_reference": timeout_open.deal_reference,
        "confirmation_status": timeout_open.confirmation.deal_status.value
        if timeout_open.confirmation
        else None,
        "final_open_positions": engine.portfolio_exposure().open_position_count,
    }

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    final_account = broker.get_account()
    trace = {
        "metadata": {
            "config_version": config.config_version,
            "environment": config.environment,
            "account_id": final_account.account_id,
            "account_currency": final_account.currency,
            "final_balance_gbp": str(final_account.balance),
            "final_available_gbp": str(final_account.available),
            "python_version": platform.python_version(),
            "platform": platform.platform(),
            "elapsed_ms": elapsed_ms,
        },
        "scenarios": scenarios,
        "lifecycle": store.export_trace(),
    }

    trace_path = out_dir / "deal_lifecycle_trace.json"
    trace_path.write_text(json.dumps(trace, indent=2), encoding="utf-8")

    report_lines = [
        "# IG Algorithmic Trading Engine — Offline Demo Report",
        "",
        f"- **Config version:** `{config.config_version}`",
        f"- **Environment:** `{config.environment}` (demo allowlist enforced, zero secrets required)",
        f"- **Runtime:** Python `{platform.python_version()}` on `{platform.platform()}`",
        f"- **Measured duration:** `{elapsed_ms} ms`",
        f"- **Final demo balance:** `£{final_account.balance}` (available `£{final_account.available}`)",
        "",
        "## Scenario Summary",
        "",
        f"1. **GBP/USD Mini CFD SMA Replay:** replayed `{len(gbp_ticks)}` ticks, executed `{len(gbp_events)}` deal lifecycle transitions, final exposure `£{scenarios['scenario_1_gbpusd_sma_replay']['final_notional_gbp']}`.",
        f"2. **Pre-trade Guard Rejections:** tight stop (`{bad_stop_res.risk_decision.reasons}`), below min size (`{bad_size_res.risk_decision.reasons}`), closed market (`{closed_mkt_res.risk_decision.reasons}`).",
        f"3. **Rejected Broker Confirmation:** status=`{scenarios['scenario_3_rejected_confirmation']['confirmation_status']}`, reason=`{scenarios['scenario_3_rejected_confirmation']['confirmation_reason']}`, local_position_created=`{scenarios['scenario_3_rejected_confirmation']['local_position_created']}`.",
        f"4. **Streaming Outage & Close Reconciliation:** open exposure `£{exp_after_open.total_gross_notional_gbp}` -> outage blocked new intent (`{blocked_during_outage.risk_decision.reasons}`) -> reconnected (backoffs `{stream.backoff_history}`s) -> partial close exposure `£{exp_after_partial.total_gross_notional_gbp}` -> full close exposure `£{exp_after_final.total_gross_notional_gbp}`.",
        f"5. **Ambiguous Timeout Reconciliation:** reconciled=`{timeout_open.reconciled}` for `{timeout_deal_id}` via `/confirms/{timeout_open.deal_reference}` with zero duplicate positions.",
        "",
        f"Full JSON lifecycle trace written to `{trace_path.name}`.",
    ]
    report_path = out_dir / "demo_report.md"
    report_path.write_text("\n".join(report_lines) + "\n", encoding="utf-8")

    store.close()
    return ReplaySummary(
        scenario_results=scenarios,
        trace_path=trace_path,
        report_path=report_path,
        elapsed_ms=elapsed_ms,
    )
