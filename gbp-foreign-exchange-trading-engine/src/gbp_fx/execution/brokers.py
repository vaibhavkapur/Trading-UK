from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
import json
import os
from typing import Callable, Dict, List, Mapping, Optional, Protocol, Tuple
from urllib.parse import urlparse
import urllib.request

from gbp_fx.calendar import classify_session
from gbp_fx.config import CostAssumptions, RiskLimits, redact_secrets
from gbp_fx.execution.reconciler import ExecutionReconciler
from gbp_fx.execution.rollover import RolloverModel
from gbp_fx.models import (
    CurrencyExposure,
    FXQuote,
    FillRecord,
    OrderIntent,
    OrderSide,
    OrderStatus,
    PortfolioSnapshot,
    Position,
    RiskDecision,
    RolloverEvent,
    SessionName,
    ensure_utc,
    get_pair_spec,
    quantize_money,
    quantize_rate,
)
from gbp_fx.rates import (
    compute_currency_exposures,
    convert_amount_to_gbp,
    position_notional_gbp,
)
from gbp_fx.risk.controls import FXRiskControlEngine


class ExecutionBroker(Protocol):
    """Transport-agnostic FX execution broker contract."""

    def submit_order(
        self,
        intent: OrderIntent,
        quote: Optional[FXQuote],
        all_quotes: Mapping[str, FXQuote],
        now_utc: datetime,
    ) -> Tuple[RiskDecision, Optional[FillRecord]]:
        ...

    def snapshot(
        self,
        all_quotes: Mapping[str, FXQuote],
        now_utc: datetime,
    ) -> PortfolioSnapshot:
        ...


class LocalPaperFXBroker:
    """Offline GBP-denominated spot FX paper simulator with exact Decimal accounting.

    Models:
      - Bid/ask execution with session-dependent spread widening & slippage
      - Separate spread/slippage cost attribution in GBP
      - NY 17:00 rollover accrual (with Wednesday 3x swap multiplier)
      - FCA-style margin utilization & free margin tracking
      - Multi-pair net currency-level exposure (GBP, USD, EUR, JPY)
      - Pre-trade risk controls, drawdown circuit breaker, and idempotent reconciliation
    """

    def __init__(
        self,
        initial_cash_gbp: Decimal,
        costs: CostAssumptions,
        risk_limits: RiskLimits,
    ) -> None:
        self.initial_cash_gbp: Decimal = quantize_money(initial_cash_gbp)
        self.cash_gbp: Decimal = self.initial_cash_gbp
        self.costs = costs
        self.risk_engine = FXRiskControlEngine(risk_limits)
        self.rollover_model = RolloverModel(costs)
        self.reconciler = ExecutionReconciler()

        self.positions: Dict[str, Position] = {}
        self.fills: List[FillRecord] = []
        self.rollover_events: List[RolloverEvent] = []
        self._fill_seq: int = 0
        self._last_rollover_check_utc: Optional[datetime] = None

    def _effective_spread_multiplier(self, session: SessionName) -> Decimal:
        if self.costs.spread_multiplier == Decimal("0"):
            return Decimal("0")
        if session == SessionName.ROLLOVER_WINDOW:
            return self.costs.spread_multiplier * self.costs.rollover_spread_multiplier
        if session in (SessionName.TOKYO, SessionName.SYDNEY):
            return self.costs.spread_multiplier * self.costs.off_hours_spread_multiplier
        return self.costs.spread_multiplier

    def _compute_unrealized_pnl_gbp(self, all_quotes: Mapping[str, FXQuote]) -> Decimal:
        total = Decimal("0.00")
        for pair, pos in self.positions.items():
            if not pos.is_open or pair not in all_quotes:
                continue
            q = all_quotes[pair]
            spec = get_pair_spec(pair)
            pnl_quote = pos.units * (q.mid - pos.avg_entry_price)
            total += convert_amount_to_gbp(pnl_quote, spec.quote, all_quotes, use_side="mid", quantize=True)
        return quantize_money(total)

    def _compute_margin_and_gross(self, all_quotes: Mapping[str, FXQuote]) -> Tuple[Decimal, Decimal]:
        used_margin = Decimal("0.00")
        gross = Decimal("0.00")
        for pair, pos in self.positions.items():
            if not pos.is_open or pair not in all_quotes:
                continue
            notional = position_notional_gbp(pair, pos.units, all_quotes)
            gross += notional
            used_margin += quantize_money(notional * get_pair_spec(pair).margin_rate)
        return quantize_money(used_margin), quantize_money(gross)

    def process_rollover(
        self,
        now_utc: datetime,
        all_quotes: Mapping[str, FXQuote],
        correlation_id: str,
    ) -> List[RolloverEvent]:
        """Accrue NY 17:00 tom-next rollover for all open positions since last step."""
        now = ensure_utc(now_utc)
        events: List[RolloverEvent] = []
        if self._last_rollover_check_utc is not None and now > self._last_rollover_check_utc:
            for pair, pos in sorted(self.positions.items()):
                if not pos.is_open or pair not in all_quotes:
                    continue
                ev = self.rollover_model.accrue_between(
                    pair=pair,
                    signed_units=pos.units,
                    prev_utc=self._last_rollover_check_utc,
                    curr_utc=now,
                    quotes=all_quotes,
                    correlation_id=correlation_id,
                )
                if ev is not None:
                    self.cash_gbp = quantize_money(self.cash_gbp + ev.rollover_pnl_gbp)
                    pos.cumulative_rollover_gbp = quantize_money(
                        pos.cumulative_rollover_gbp + ev.rollover_pnl_gbp
                    )
                    self.rollover_events.append(ev)
                    events.append(ev)
        self._last_rollover_check_utc = now
        return events

    def submit_order(
        self,
        intent: OrderIntent,
        quote: Optional[FXQuote],
        all_quotes: Mapping[str, FXQuote],
        now_utc: datetime,
    ) -> Tuple[RiskDecision, Optional[FillRecord]]:
        """Validate through risk controls and execute bid/ask fill in exact Decimal."""
        now = ensure_utc(now_utc)
        status = self.reconciler.register_submission(intent)
        if status != OrderStatus.PENDING:
            decision = RiskDecision(
                allowed=False,
                code="DUPLICATE_OR_AMBIGUOUS_ORDER",
                message=f"Order {intent.client_order_id} blocked by reconciler (status={status.value}).",
                correlation_id=intent.correlation_id,
                timestamp_utc=now,
            )
            return decision, None

        unrealized = self._compute_unrealized_pnl_gbp(all_quotes)
        equity = quantize_money(self.cash_gbp + unrealized)
        used_margin, _ = self._compute_margin_and_gross(all_quotes)

        decision = self.risk_engine.evaluate_order(
            intent=intent,
            quote=quote,
            all_quotes=all_quotes,
            positions=self.positions,
            equity_gbp=equity,
            used_margin_gbp=used_margin,
            now_utc=now,
        )
        if not decision.allowed or quote is None:
            return decision, None

        exec_units = decision.adjusted_units if decision.adjusted_units is not None else intent.units
        spec = get_pair_spec(intent.pair)
        session = classify_session(now)

        # Compute bid/ask execution price with configurable spread widening and slippage
        half_spread = quote.spread / Decimal("2")
        eff_mult = self._effective_spread_multiplier(session)
        eff_half_spread = half_spread * eff_mult
        slippage_px = self.costs.slippage_pips * spec.pip_size

        if intent.side == OrderSide.BUY:
            raw_exec_price = quote.mid + eff_half_spread + slippage_px
        else:
            raw_exec_price = quote.mid - eff_half_spread - slippage_px

        exec_price = quantize_rate(raw_exec_price, intent.pair)

        # Cost attribution in GBP
        quotes_with_current = dict(all_quotes)
        quotes_with_current[intent.pair] = quote
        spread_cost_quote = exec_units * eff_half_spread
        slippage_cost_quote = exec_units * slippage_px
        spread_cost_gbp = convert_amount_to_gbp(
            spread_cost_quote, spec.quote, quotes_with_current, use_side="mid", quantize=True
        )
        slippage_cost_gbp = convert_amount_to_gbp(
            slippage_cost_quote, spec.quote, quotes_with_current, use_side="mid", quantize=True
        )

        # Update position and realize PnL on any closed portion
        pos = self.positions.setdefault(intent.pair, Position(pair=intent.pair))
        signed_delta = exec_units if intent.side == OrderSide.BUY else -exec_units
        realized_pnl_gbp = Decimal("0.00")

        if pos.units == Decimal("0"):
            pos.units = signed_delta
            pos.avg_entry_price = exec_price
        elif (pos.units > Decimal("0") and signed_delta > Decimal("0")) or (
            pos.units < Decimal("0") and signed_delta < Decimal("0")
        ):
            # Adding to existing same-direction position -> weighted average entry price
            total_abs = abs(pos.units) + exec_units
            weighted = (abs(pos.units) * pos.avg_entry_price + exec_units * exec_price) / total_abs
            pos.units = pos.units + signed_delta
            pos.avg_entry_price = quantize_rate(weighted, intent.pair)
        else:
            # Reducing, closing, or flipping position
            closed_units = min(abs(pos.units), exec_units)
            if pos.units > Decimal("0"):
                # Closing long via SELL
                realized_quote = closed_units * (exec_price - pos.avg_entry_price)
            else:
                # Closing short via BUY
                realized_quote = closed_units * (pos.avg_entry_price - exec_price)

            realized_pnl_gbp = convert_amount_to_gbp(
                realized_quote, spec.quote, quotes_with_current, use_side="mid", quantize=True
            )
            self.cash_gbp = quantize_money(self.cash_gbp + realized_pnl_gbp)

            remaining = pos.units + signed_delta
            if remaining == Decimal("0"):
                pos.units = Decimal("0")
                pos.avg_entry_price = Decimal("0")
            elif (remaining > Decimal("0") and pos.units > Decimal("0")) or (
                remaining < Decimal("0") and pos.units < Decimal("0")
            ):
                pos.units = remaining
            else:
                # Flipped side: remaining open units entered at exec_price
                pos.units = remaining
                pos.avg_entry_price = exec_price

        pos.cumulative_spread_gbp = quantize_money(pos.cumulative_spread_gbp + spread_cost_gbp)

        self._fill_seq += 1
        fill = FillRecord(
            fill_id=f"PAPER-FILL-{self._fill_seq:06d}",
            client_order_id=intent.client_order_id,
            correlation_id=intent.correlation_id,
            pair=intent.pair,
            side=intent.side,
            units=exec_units,
            execution_price=exec_price,
            mid_price=quote.mid,
            spread_cost_gbp=spread_cost_gbp,
            slippage_cost_gbp=slippage_cost_gbp,
            realized_pnl_gbp=realized_pnl_gbp,
            timestamp_utc=now,
            session=session,
            quote_source=quote.source,
        )
        self.fills.append(fill)
        self.reconciler.mark_filled(intent.client_order_id, fill.fill_id, now)
        return decision, fill

    def snapshot(
        self,
        all_quotes: Mapping[str, FXQuote],
        now_utc: datetime,
    ) -> PortfolioSnapshot:
        """Compute full GBP mark-to-market snapshot including per-currency exposures."""
        now = ensure_utc(now_utc)
        unrealized = self._compute_unrealized_pnl_gbp(all_quotes)
        equity = quantize_money(self.cash_gbp + unrealized)
        drawdown = self.risk_engine.update_drawdown(equity, now)
        used_margin, gross = self._compute_margin_and_gross(all_quotes)
        free_margin = quantize_money(equity - used_margin)
        margin_level = (
            quantize_money((equity / used_margin) * Decimal("100"))
            if used_margin > Decimal("0")
            else None
        )

        open_pos_map = {
            p: pos.units
            for p, pos in self.positions.items()
            if pos.is_open and p in all_quotes
        }
        raw_ccy = compute_currency_exposures(open_pos_map, all_quotes)
        exposures = tuple(
            CurrencyExposure(currency=ccy, native_amount=amt, gbp_equivalent=gbp_eq)
            for ccy, (amt, gbp_eq) in raw_ccy.items()
        )
        net_gbp_exp = raw_ccy["GBP"][1] if "GBP" in raw_ccy else Decimal("0.00")

        return PortfolioSnapshot(
            timestamp_utc=now,
            cash_gbp=self.cash_gbp,
            unrealized_pnl_gbp=unrealized,
            equity_gbp=equity,
            used_margin_gbp=used_margin,
            free_margin_gbp=free_margin,
            margin_level_pct=margin_level,
            gross_exposure_gbp=gross,
            net_gbp_exposure=net_gbp_exp,
            drawdown_pct=drawdown,
            circuit_breaker_active=self.risk_engine.circuit_breaker_active,
            currency_exposures=exposures,
        )

    def cash_reconciliation_discrepancy(self) -> Decimal:
        """Verify exact accounting identity: cash == initial + realized_pnl + rollover."""
        total_realized = sum((f.realized_pnl_gbp for f in self.fills), Decimal("0.00"))
        total_rollover = sum((r.rollover_pnl_gbp for r in self.rollover_events), Decimal("0.00"))
        expected = quantize_money(self.initial_cash_gbp + total_realized + total_rollover)
        return quantize_money(self.cash_gbp - expected)


ALLOWED_OANDA_PRACTICE_HOSTS = frozenset({"api-fxpractice.oanda.com"})


@dataclass(frozen=True)
class OandaPracticeConfig:
    """Configuration for optional OANDA v20 Practice-only adapter.

    Credentials must be supplied via environment variables and are never
    stored in Git or emitted to logs.
    """

    base_url: str = "https://api-fxpractice.oanda.com"
    account_id_env: str = "OANDA_PRACTICE_ACCOUNT_ID"
    token_env: str = "OANDA_PRACTICE_API_TOKEN"
    timeout_seconds: float = 10.0

    def validate_practice_only(self) -> None:
        parsed = urlparse(self.base_url)
        if parsed.scheme != "https":
            raise ValueError("OANDA practice adapter requires https scheme")
        if parsed.hostname not in ALLOWED_OANDA_PRACTICE_HOSTS:
            raise PermissionError(
                f"Refusing non-practice OANDA host {parsed.hostname!r}; "
                f"live trading endpoints are explicitly blocked in this prototype."
            )


class OandaPracticeAdapter:
    """Optional practice-only OANDA v20 REST transport adapter.

    Hard-guarded against live hosts (`api-fxtrade.oanda.com`). Supports an
    injectable `http_fn` transport for deterministic offline unit testing
    without network access or real API keys.
    """

    def __init__(
        self,
        config: OandaPracticeConfig,
        http_fn: Optional[Callable[[str, str, Dict[str, str], Optional[Dict[str, object]]], Dict[str, object]]] = None,
    ) -> None:
        config.validate_practice_only()
        self._cfg = config
        self._http_fn = http_fn

    def _credentials(self) -> Tuple[str, str]:
        account_id = os.environ.get(self._cfg.account_id_env, "").strip()
        token = os.environ.get(self._cfg.token_env, "").strip()
        if not account_id or not token:
            raise RuntimeError(
                f"Missing OANDA practice credentials in env vars "
                f"{self._cfg.account_id_env} and {self._cfg.token_env}. "
                f"Default mode is offline local paper simulation."
            )
        return account_id, token

    @staticmethod
    def to_oanda_instrument(pair: str) -> str:
        spec = get_pair_spec(pair)
        return f"{spec.base}_{spec.quote}"

    def _request(
        self,
        method: str,
        path: str,
        payload: Optional[Dict[str, object]] = None,
    ) -> Dict[str, object]:
        self._cfg.validate_practice_only()
        account_id, token = self._credentials()
        url = f"{self._cfg.base_url.rstrip('/')}{path.format(account_id=account_id)}"
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept-Datetime-Format": "RFC3339",
        }
        if self._http_fn is not None:
            return self._http_fn(method, url, headers, payload)

        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=self._cfg.timeout_seconds) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def get_account_summary(self) -> Dict[str, object]:
        """Fetch practice account summary (secrets always redacted from any logs)."""
        return redact_secrets(self._request("GET", "/v3/accounts/{account_id}/summary"))

    def submit_practice_market_order(self, intent: OrderIntent) -> Dict[str, object]:
        """Submit a market order with clientExtensions.id for idempotency on practice host only."""
        signed_units = intent.units if intent.side == OrderSide.BUY else -intent.units
        payload: Dict[str, object] = {
            "order": {
                "type": "MARKET",
                "instrument": self.to_oanda_instrument(intent.pair),
                "units": str(signed_units),
                "timeInForce": "FOK",
                "positionFill": "DEFAULT",
                "clientExtensions": {
                    "id": intent.client_order_id,
                    "tag": intent.strategy[:32],
                    "comment": f"corr={intent.correlation_id}"[:128],
                },
            }
        }
        return redact_secrets(self._request("POST", "/v3/accounts/{account_id}/orders", payload=payload))
