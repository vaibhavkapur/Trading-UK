"""High-level application service wiring the Trading 212 engine components."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional

from t212_engine.capabilities import CapabilityMatrix, DEFAULT_CAPABILITIES
from t212_engine.client import Trading212Client
from t212_engine.config import EngineConfig
from t212_engine.demo_broker import OfflineDemoBrokerTransport
from t212_engine.domain import OrderRequest, OrderSide, OrderType, TimeValidity, to_decimal
from t212_engine.execution import CancellationResult, ExecutionResult, OrderExecutionEngine
from t212_engine.instruments import InstrumentCache
from t212_engine.journal import OrderStateJournal
from t212_engine.poller import PollSnapshot, PollingScheduler
from t212_engine.quotes import FixtureQuoteProvider
from t212_engine.rate_limit import RateLimitController
from t212_engine.reconciliation import (
    CashReconciliationReport,
    PortfolioReconciler,
    PortfolioSummary,
    TradeHistorySummary,
)
from t212_engine.security import Trading212Credentials
from t212_engine.transport import DemoHttpTransport, HttpTransport


class Trading212EngineService:
    """Facade coordinating client, cache, quote provider, poller, execution, journal, and reconciliation."""

    def __init__(
        self,
        config: EngineConfig,
        *,
        transport: Optional[HttpTransport] = None,
        credentials: Optional[Trading212Credentials] = None,
        clock: Callable[[], float] = time.time,
        sleeper: Callable[[float], None] = time.sleep,
        now_utc: Optional[Callable[[], datetime]] = None,
        capabilities: CapabilityMatrix = DEFAULT_CAPABILITIES,
        env: Optional[Mapping[str, str]] = None,
    ) -> None:
        self.config = config
        self.capabilities = capabilities
        self._now_utc = now_utc or (lambda: datetime.now(timezone.utc))

        self.offline_broker: Optional[OfflineDemoBrokerTransport] = None
        if transport is not None:
            active_transport = transport
            if isinstance(transport, OfflineDemoBrokerTransport):
                self.offline_broker = transport
        elif config.mode == "offline":
            self.offline_broker = OfflineDemoBrokerTransport(
                config.fixtures_dir,
                fx_rates_to_gbp=config.fx_rates_to_gbp,
                clock=clock,
                now_utc=self._now_utc,
            )
            active_transport = self.offline_broker
        else:
            # External demo mode requires credentials from environment variables
            if credentials is None:
                credentials = Trading212Credentials.from_env(env=env)
            active_transport = DemoHttpTransport(base_url=config.base_url)

        self.rate_limiter = RateLimitController(
            max_retries=config.max_rate_limit_retries,
            max_wait_seconds=config.max_retry_wait_seconds,
            clock=clock,
            sleeper=sleeper,
        )
        self.client = Trading212Client(
            transport=active_transport,
            base_url=config.base_url,
            credentials=credentials,
            rate_limiter=self.rate_limiter,
            timeout_seconds=config.http_timeout_seconds,
        )
        self.instrument_cache = InstrumentCache(
            self.client,
            ttl_seconds=config.instrument_cache_ttl_seconds,
            clock=clock,
        )
        self.quote_provider = FixtureQuoteProvider(
            config.fixtures_dir / "quotes.json",
            default_max_age_seconds=config.max_quote_age_seconds,
            now_utc=self._now_utc,
        )
        if config.mode == "offline":
            # Keep offline fixture quotes fresh relative to current run clock unless caller overrides.
            self.quote_provider.refresh_timestamps(self._now_utc())

        self.journal = OrderStateJournal(
            config.database_path,
            now_utc=self._now_utc,
        )
        self.poller = PollingScheduler(
            self.client,
            config=config.polling,
            clock=clock,
            sleeper=sleeper,
            now_utc=self._now_utc,
        )
        self.execution = OrderExecutionEngine(
            client=self.client,
            instrument_cache=self.instrument_cache,
            quote_provider=self.quote_provider,
            journal=self.journal,
            config=config,
            capabilities=capabilities,
            now_utc=self._now_utc,
        )
        self.reconciler = PortfolioReconciler(
            client=self.client,
            instrument_cache=self.instrument_cache,
            config=config,
            now_utc=self._now_utc,
        )

    @classmethod
    def from_config_file(
        cls,
        config_path: Path,
        *,
        clock: Callable[[], float] = time.time,
        sleeper: Callable[[float], None] = time.sleep,
        now_utc: Optional[Callable[[], datetime]] = None,
        env: Optional[Mapping[str, str]] = None,
    ) -> "Trading212EngineService":
        cfg = EngineConfig.from_file(config_path, env=env)
        return cls(cfg, clock=clock, sleeper=sleeper, now_utc=now_utc, env=env)

    def close(self) -> None:
        self.journal.close()

    def health(self) -> Dict[str, Any]:
        return {
            "status": "ok",
            "mode": self.config.mode,
            "base_url": self.config.base_url,
            "config_version": self.config.config_version,
            "live_endpoints_enabled": False,
        }

    def get_capabilities(self) -> Dict[str, Any]:
        return self.capabilities.to_dict()

    def list_instruments(self) -> List[Dict[str, Any]]:
        results = []
        for inst in self.instrument_cache.list_instruments():
            exchange = self.instrument_cache.get_exchange_for_instrument(inst.ticker)
            results.append(
                {
                    "ticker": inst.ticker,
                    "short_name": inst.short_name,
                    "name": inst.name,
                    "type": inst.instrument_type,
                    "isin": inst.isin,
                    "currency": inst.currency_code,
                    "min_trade_quantity": str(inst.min_trade_quantity),
                    "max_open_quantity": str(inst.max_open_quantity),
                    "allow_fractional": inst.allow_fractional,
                    "exchange": exchange.name if exchange else None,
                }
            )
        return results

    def poll_once(self, *, force: bool = False) -> PollSnapshot:
        return self.poller.poll_once(force=force)

    def submit_order(
        self,
        *,
        ticker: str,
        side: str,
        order_type: str,
        quantity: Any,
        limit_price: Optional[Any] = None,
        stop_price: Optional[Any] = None,
        time_validity: str = "DAY",
        extended_hours: bool = False,
        account_type: str = "INVEST_DEMO",
        correlation_id: Optional[str] = None,
    ) -> ExecutionResult:
        req = OrderRequest(
            ticker=ticker,
            side=OrderSide(side.upper()),
            order_type=OrderType(order_type.upper()),
            quantity=to_decimal(quantity, field_name="quantity"),
            limit_price=(
                to_decimal(limit_price, field_name="limit_price")
                if limit_price is not None
                else None
            ),
            stop_price=(
                to_decimal(stop_price, field_name="stop_price")
                if stop_price is not None
                else None
            ),
            time_validity=TimeValidity(time_validity.upper()),
            extended_hours=extended_hours,
            account_type=account_type,
            correlation_id=correlation_id,
        )
        return self.execution.submit_order(req)

    def cancel_order(self, order_id: int, *, correlation_id: Optional[str] = None) -> CancellationResult:
        return self.execution.cancel_order(order_id, correlation_id=correlation_id)

    def get_portfolio_summary(self) -> PortfolioSummary:
        return self.reconciler.build_portfolio_summary()

    def reconcile_cash(self) -> CashReconciliationReport:
        return self.reconciler.reconcile_cash()

    def get_trade_history(self) -> TradeHistorySummary:
        return self.reconciler.build_trade_history_summary()

    def export_audit_records(self, output_path: Path) -> Dict[str, Any]:
        count = self.journal.export_audit_jsonl(output_path)
        return {"exported_events": count, "path": str(output_path)}
