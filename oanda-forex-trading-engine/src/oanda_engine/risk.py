"""Pre-trade risk controls, stream/quote staleness gating, and exposure/margin checks."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Optional

from oanda_engine.config import EngineConfig
from oanda_engine.instruments import InstrumentCatalog
from oanda_engine.models import OrderIntent
from oanda_engine.portfolio import PortfolioLedger
from oanda_engine.streams import StreamCoordinator
from oanda_engine.types import InstrumentNotFoundError


@dataclass(frozen=True)
class RiskDecision:
    allowed: bool
    code: str
    reason: str


class PreTradeRiskEngine:
    """Enforces safety, staleness, instrument precision, exposure, and margin limits."""

    def __init__(
        self,
        *,
        config: EngineConfig,
        catalog: InstrumentCatalog,
        streams: StreamCoordinator,
        ledger: PortfolioLedger,
    ) -> None:
        self._config = config
        self._catalog = catalog
        self._streams = streams
        self._ledger = ledger

    def evaluate(self, intent: OrderIntent, *, now: datetime) -> RiskDecision:
        if self._config.environment.lower() != "practice":
            return RiskDecision(False, "LIVE_TRADING_FORBIDDEN", "Only practice environment is permitted.")

        # 1. Stream health, reconciliation gate, and quote freshness
        ready, code, reason = self._streams.check_order_readiness(intent.instrument, now=now)
        if not ready:
            return RiskDecision(False, code or "STREAM_UNHEALTHY", reason or "Stream not ready.")

        # 2. Instrument discovery and unit precision bounds
        try:
            self._catalog.validate_units(intent.instrument, intent.units)
        except InstrumentNotFoundError as exc:
            return RiskDecision(False, "UNKNOWN_INSTRUMENT", str(exc))
        except ValueError as exc:
            return RiskDecision(False, "INVALID_UNITS", str(exc))

        limits = self._config.risk_limits
        if abs(intent.units) > limits.max_order_units:
            return RiskDecision(
                False,
                "MAX_ORDER_UNITS_EXCEEDED",
                f"Order size {abs(intent.units)} exceeds configured max_order_units {limits.max_order_units}.",
            )

        # 3. Quote tradeability check
        quote = self._streams.get_quote(intent.instrument)
        if quote is None:
            return RiskDecision(False, "MISSING_QUOTE", f"No quote for {intent.instrument}.")
        if self._config.execution.require_tradeable_quote and not quote.tradeable:
            return RiskDecision(
                False,
                "QUOTE_NOT_TRADEABLE",
                f"Quote for {intent.instrument} is currently non-tradeable (status={quote.status}).",
            )

        # 4. Post-trade projected exposure and margin checks
        projected = self._ledger.compute_exposure(
            as_of=now,
            quotes=self._streams.quotes,
            hypothetical_order=(intent.instrument, intent.units),
        )
        current = self._ledger.compute_exposure(as_of=now, quotes=self._streams.quotes)

        # Always permit pure risk-reducing orders even if an existing exposure is near a limit
        is_risk_reducing = projected.total_gross_exposure_home < current.total_gross_exposure_home

        if not is_risk_reducing:
            inst_pos = projected.by_instrument.get(intent.instrument)
            if inst_pos and inst_pos.gross_notional_home > limits.max_instrument_notional_home:
                return RiskDecision(
                    False,
                    "INSTRUMENT_EXPOSURE_LIMIT",
                    (
                        f"Projected {intent.instrument} exposure {inst_pos.gross_notional_home} "
                        f"{self._config.home_currency} exceeds limit {limits.max_instrument_notional_home}."
                    ),
                )

            if projected.total_gross_exposure_home > limits.max_total_gross_exposure_home:
                return RiskDecision(
                    False,
                    "TOTAL_EXPOSURE_LIMIT",
                    (
                        f"Projected total gross exposure {projected.total_gross_exposure_home} "
                        f"{self._config.home_currency} exceeds limit {limits.max_total_gross_exposure_home}."
                    ),
                )

            for ccy, exp_home in projected.currency_exposures_home.items():
                if abs(exp_home) > limits.max_net_currency_exposure_home:
                    return RiskDecision(
                        False,
                        "CURRENCY_EXPOSURE_LIMIT",
                        (
                            f"Projected net {ccy} exposure {abs(exp_home)} {self._config.home_currency} "
                            f"exceeds limit {limits.max_net_currency_exposure_home}."
                        ),
                    )

            if projected.margin_utilization_pct > limits.max_margin_utilization_pct:
                return RiskDecision(
                    False,
                    "MARGIN_LIMIT_EXCEEDED",
                    (
                        f"Projected margin utilization {projected.margin_utilization_pct}% "
                        f"exceeds limit {limits.max_margin_utilization_pct}%."
                    ),
                )

            if projected.margin_available < Decimal("0"):
                return RiskDecision(
                    False,
                    "INSUFFICIENT_MARGIN",
                    f"Projected margin available ({projected.margin_available}) is negative.",
                )

        return RiskDecision(True, "APPROVED", "All pre-trade safety and exposure checks passed.")
