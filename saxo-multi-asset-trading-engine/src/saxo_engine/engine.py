"""Engine composition root and end-to-end offline multi-asset portfolio demonstration."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional

from saxo_engine.adapters.mock_sim import (
    FixtureRepository,
    MockSaxoSimAdapter,
    MockSaxoStreamAdapter,
)
from saxo_engine.adapters.storage import InMemoryStateStore, SQLiteStateStore
from saxo_engine.application.oms import OrderManagementSystem
from saxo_engine.application.order_validation import OrderValidator
from saxo_engine.application.reconciliation import PortfolioReconciler
from saxo_engine.application.reference_data import ReferenceDataService
from saxo_engine.application.reporting import PortfolioReporter
from saxo_engine.application.streaming import StreamingSubscriptionManager
from saxo_engine.audit import AuditRecorder, new_correlation_id
from saxo_engine.auth import OAuthToken, OAuthTokenManager
from saxo_engine.config import EngineConfig
from saxo_engine.domain.exceptions import AmbiguousExecutionError, OrderValidationError
from saxo_engine.domain.models import (
    AssetType,
    InstrumentKey,
    OrderDuration,
    OrderIntent,
    OrderSide,
    OrderType,
)
from saxo_engine.domain.money import Clock, ManualClock, utc_now
from saxo_engine.ports.broker import StateStorePort


class SaxoTradingEngine:
    """High-level facade wiring SIM auth, reference data, streaming, OMS, reconciliation, and reporting."""

    def __init__(
        self,
        *,
        config: EngineConfig,
        clock: Clock = utc_now,
        store: Optional[StateStorePort] = None,
        audit_jsonl_path: Optional[Path] = None,
        initial_token: Optional[OAuthToken] = None,
    ) -> None:
        self.config = config
        self.clock = clock
        self.audit = AuditRecorder(
            config_version=config.config_version,
            clock=clock,
            jsonl_path=audit_jsonl_path,
        )
        self.fixtures = FixtureRepository(config.fixtures_dir)

        now = clock()
        token = initial_token or OAuthToken(
            access_token="sim-local-mock-token-v1",
            expires_at_utc=now + timedelta(seconds=90),  # Inside 120s lead window to show refresh
            refresh_token="sim-local-mock-refresh-v1",
            refresh_expires_at_utc=now + timedelta(hours=24),
        )

        def _mock_refresher(old_token: OAuthToken) -> OAuthToken:
            t = clock()
            return OAuthToken(
                access_token=f"sim-local-mock-token-refreshed-{int(t.timestamp())}",
                expires_at_utc=t + timedelta(minutes=20),
                refresh_token=old_token.refresh_token,
                refresh_expires_at_utc=old_token.refresh_expires_at_utc,
            )

        self.token_manager = OAuthTokenManager(
            token,
            refresh_lead_seconds=config.auth.refresh_lead_seconds,
            auto_refresh=config.auth.auto_refresh,
            refresher=_mock_refresher,
            clock=clock,
            audit=self.audit,
        )

        self.rest_adapter = MockSaxoSimAdapter(
            fixtures=self.fixtures,
            token_manager=self.token_manager,
            clock=clock,
        )
        self.stream_adapter = MockSaxoStreamAdapter(
            rest_adapter=self.rest_adapter,
            token_manager=self.token_manager,
            frames=self.fixtures.load_stream_replay_frames(),
        )
        self.store: StateStorePort = store or InMemoryStateStore()

        self.reference_data = ReferenceDataService(
            rest_port=self.rest_adapter,
            sim_capabilities=config.sim_capabilities,
            audit=self.audit,
        )
        self.streaming = StreamingSubscriptionManager(
            rest_port=self.rest_adapter,
            stream_port=self.stream_adapter,
            streaming_config=config.streaming,
            sim_capabilities=config.sim_capabilities,
            fallback_snapshots=self.fixtures.load_fallback_snapshots(),
            clock=clock,
            audit=self.audit,
            on_book_updated=lambda book: self.rest_adapter.set_snapshot(book.to_snapshot()),
        )
        self.validator = OrderValidator(
            reference_data=self.reference_data,
            streaming=self.streaming,
            rest_port=self.rest_adapter,
            risk_controls=config.risk_controls,
            clock=clock,
            audit=self.audit,
        )
        self.reconciler = PortfolioReconciler(
            rest_port=self.rest_adapter,
            store=self.store,
            risk_controls=config.risk_controls,
            clock=clock,
            audit=self.audit,
        )
        self.oms = OrderManagementSystem(
            validator=self.validator,
            reconciler=self.reconciler,
            reference_data=self.reference_data,
            rest_port=self.rest_adapter,
            store=self.store,
            risk_controls=config.risk_controls,
            clock=clock,
            audit=self.audit,
        )
        self.reporter = PortfolioReporter(
            config=config,
            token_manager=self.token_manager,
            reference_data=self.reference_data,
            streaming=self.streaming,
            oms=self.oms,
            rest_port=self.rest_adapter,
            clock=clock,
        )


def run_portfolio_demo(
    config_path: Path,
    output_dir: Path,
) -> Dict[str, Any]:
    """Run the deterministic offline equity/FX/ETF demo with stream reset and failure recovery."""
    start_perf = time.perf_counter()
    output_dir.mkdir(parents=True, exist_ok=True)
    db_path = output_dir / "demo_oms.sqlite3"
    if db_path.exists():
        db_path.unlink()
    audit_path = output_dir / "audit_trail.jsonl"
    if audit_path.exists():
        audit_path.unlink()

    config = EngineConfig.from_file(config_path)
    clock = ManualClock(datetime(2026, 11, 28, 9, 0, 0, tzinfo=timezone.utc))
    store = SQLiteStateStore(db_path)

    engine = SaxoTradingEngine(
        config=config,
        clock=clock,
        store=store,
        audit_jsonl_path=audit_path,
    )

    demo_corr = new_correlation_id("demo")
    guardrail_events: List[Dict[str, Any]] = []

    # Step 1: Discover client, accounts, and composite (UIC, AssetType) instruments
    engine.reference_data.discover_client_and_accounts(correlation_id=demo_corr)
    engine.reference_data.discover_instruments(correlation_id=demo_corr)

    # Step 2: Connect WebSocket streaming & subscribe across asset classes (with fixture fallback)
    gbpusd = InstrumentKey(31, AssetType.FX_SPOT)
    eurgbp = InstrumentKey(21, AssetType.FX_SPOT)
    azn = InstrumentKey(211, AssetType.STOCK)
    shel = InstrumentKey(212, AssetType.STOCK)
    isf_etf = InstrumentKey(211, AssetType.ETF)  # Same UIC 211 as AZN, distinct AssetType Etf
    azn_opt = InstrumentKey(9901, AssetType.STOCK_OPTION)

    engine.streaming.connect(correlation_id=demo_corr)
    engine.streaming.subscribe("sub-fx-gbpusd", gbpusd, correlation_id=demo_corr)
    engine.streaming.subscribe("sub-fx-eurgbp", eurgbp, correlation_id=demo_corr)
    engine.streaming.subscribe("sub-eq-azn", azn, correlation_id=demo_corr)
    engine.streaming.subscribe("sub-eq-shel", shel, correlation_id=demo_corr)
    engine.streaming.subscribe("sub-etf-isf", isf_etf, correlation_id=demo_corr)

    # Step 3: Replay WebSocket stream including _resetsubscriptions and _disconnect + reconnect
    clock.advance_seconds(9)
    engine.streaming.process_frames(correlation_id=demo_corr)

    # Step 4: Execute valid multi-asset orders (Stock + FxSpot + SIM-enabled Etf)
    engine.oms.submit_order(
        OrderIntent(
            account_key="ACC_MULTI_GBP_01",
            instrument_key=azn,
            side=OrderSide.BUY,
            quantity=Decimal("100"),
            order_type=OrderType.MARKET,
            duration=OrderDuration.DAY_ORDER,
            external_reference="DEMO-EQ-AZN-001",
            correlation_id=demo_corr,
        )
    )
    engine.oms.submit_order(
        OrderIntent(
            account_key="ACC_MULTI_GBP_01",
            instrument_key=gbpusd,
            side=OrderSide.BUY,
            quantity=Decimal("25000"),
            order_type=OrderType.MARKET,
            duration=OrderDuration.DAY_ORDER,
            external_reference="DEMO-FX-GBPUSD-001",
            correlation_id=demo_corr,
        )
    )
    engine.oms.submit_order(
        OrderIntent(
            account_key="ACC_EQUITY_CASH_02",
            instrument_key=isf_etf,
            side=OrderSide.BUY,
            quantity=Decimal("500"),
            order_type=OrderType.MARKET,
            duration=OrderDuration.DAY_ORDER,
            external_reference="DEMO-ETF-ISF-001",
            correlation_id=demo_corr,
        )
    )
    # Place a resting limit order and then cancel it to demonstrate working order lifecycle
    working_limit = engine.oms.submit_order(
        OrderIntent(
            account_key="ACC_MULTI_GBP_01",
            instrument_key=shel,
            side=OrderSide.BUY,
            quantity=Decimal("200"),
            order_type=OrderType.LIMIT,
            limit_price=Decimal("26.50"),
            duration=OrderDuration.GOOD_TILL_CANCEL,
            external_reference="DEMO-EQ-SHEL-LIMIT-001",
            correlation_id=demo_corr,
        )
    )
    engine.oms.cancel_order(working_limit.external_reference, correlation_id=demo_corr)

    # Step 5: Demonstrate deterministic pre-trade rejection of unsupported asset/account combinations
    try:
        engine.oms.submit_order(
            OrderIntent(
                account_key="ACC_EQUITY_CASH_02",
                instrument_key=gbpusd,
                side=OrderSide.BUY,
                quantity=Decimal("10000"),
                order_type=OrderType.MARKET,
                external_reference="DEMO-REJECT-FX-ON-CASH-EQ",
                correlation_id=demo_corr,
            )
        )
    except OrderValidationError as exc:
        guardrail_events.append(
            {
                "scenario": "FX order on Cash-Equity-only account (ACC_EQUITY_CASH_02)",
                "outcome": "REJECTED_PRE_TRADE",
                "detail": str(exc),
            }
        )

    try:
        engine.oms.submit_order(
            OrderIntent(
                account_key="ACC_MULTI_GBP_01",
                instrument_key=azn_opt,
                side=OrderSide.BUY,
                quantity=Decimal("1"),
                order_type=OrderType.LIMIT,
                limit_price=Decimal("2.50"),
                external_reference="DEMO-REJECT-DISABLED-OPTION",
                correlation_id=demo_corr,
            )
        )
    except OrderValidationError as exc:
        guardrail_events.append(
            {
                "scenario": "Disabled SIM asset class (StockOption UIC 9901)",
                "outcome": "REJECTED_PRE_TRADE",
                "detail": str(exc),
            }
        )

    # Step 6: Failure/recovery scenario — ambiguous transport timeout AFTER broker fill
    ambig_ref = "DEMO-FX-EURGBP-AMBIG-001"
    engine.rest_adapter.inject_ambiguous_timeout(ambig_ref, execute_on_broker=True)
    ambig_intent = OrderIntent(
        account_key="ACC_MULTI_GBP_01",
        instrument_key=eurgbp,
        side=OrderSide.SELL,
        quantity=Decimal("10000"),
        order_type=OrderType.MARKET,
        external_reference=ambig_ref,
        correlation_id=demo_corr,
    )
    try:
        engine.oms.submit_order(ambig_intent)
    except AmbiguousExecutionError as exc:
        guardrail_events.append(
            {
                "scenario": "Transport timeout after broker fill (DEMO-FX-EURGBP-AMBIG-001)",
                "outcome": "MARKED_AMBIGUOUS_PENDING_RECON",
                "detail": str(exc),
            }
        )

    # Attempt blind retry BEFORE reconciliation -> must be blocked
    try:
        engine.oms.submit_order(ambig_intent)
    except AmbiguousExecutionError as exc:
        guardrail_events.append(
            {
                "scenario": "Blind retry before reconciliation (DEMO-FX-EURGBP-AMBIG-001)",
                "outcome": "RETRY_BLOCKED",
                "detail": str(exc),
            }
        )

    # Step 7: Reconcile accounts -> resolves ambiguous order without duplicate fill!
    recon_multi = engine.oms.reconcile_account("ACC_MULTI_GBP_01", correlation_id=demo_corr)
    recon_cash = engine.oms.reconcile_account("ACC_EQUITY_CASH_02", correlation_id=demo_corr)
    guardrail_events.append(
        {
            "scenario": "Post-timeout broker reconciliation (ACC_MULTI_GBP_01)",
            "outcome": "RESOLVED_CLEAN" if recon_multi.is_clean else "DRIFT",
            "detail": (
                f"Resolved {recon_multi.ambiguous_orders_resolved} ambiguous order(s); "
                f"is_clean={recon_multi.is_clean}"
            ),
        }
    )

    elapsed_ms = (time.perf_counter() - start_perf) * 1000.0
    report = engine.reporter.build_report(
        correlation_id=demo_corr,
        reconciliations=[recon_multi, recon_cash],
        guardrail_events=guardrail_events,
        elapsed_ms=elapsed_ms,
    )
    artifact_paths = engine.reporter.write_artifacts(report, output_dir)
    report["artifact_paths"] = {k: str(v) for k, v in artifact_paths.items()}
    report["artifact_paths"]["audit_trail_jsonl"] = str(audit_path)
    report["artifact_paths"]["sqlite_db"] = str(db_path)
    return report
