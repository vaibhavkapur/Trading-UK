"""Untrusted research and allocation planning agent with zero execution capability."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Dict, List, Optional, Tuple

from mbatp.clock import Clock, format_utc
from mbatp.evidence import EvidenceStore
from mbatp.mcp_adapters import ReadOnlyMCPHub
from mbatp.models import (
    AccountSnapshot,
    BrokerAllocationOption,
    MarketQuote,
    OrderSide,
    OrderType,
    PaperOrderIntent,
    PlatformConfig,
    PrincipalRole,
    ResearchEvidence,
    TradingMode,
    quantize_money,
    quantize_pct,
)
from mbatp.registry import BrokerCapabilityRegistry


@dataclass(frozen=True)
class ResearchBundle:
    correlation_id: str
    collected_utc: str
    quotes: Dict[str, MarketQuote]
    snapshots: Dict[str, AccountSnapshot]
    evidence: Tuple[ResearchEvidence, ...]
    flagged_evidence_ids: Tuple[str, ...]
    allocation_options: Tuple[BrokerAllocationOption, ...]


class ResearchPlanningAgent:
    """Sandboxed planning agent restricted strictly to read-only MCP queries and proposals.

    It holds NO references to ApprovalService, PaperOMS, or BrokerGateway write paths.
    """

    def __init__(
        self,
        *,
        agent_id: str,
        mcp_hub: ReadOnlyMCPHub,
        registry: BrokerCapabilityRegistry,
        evidence_store: EvidenceStore,
        config: PlatformConfig,
        clock: Clock,
    ) -> None:
        self.agent_id = agent_id
        self.role = PrincipalRole.RESEARCH_AGENT
        self._mcp_hub = mcp_hub
        self._registry = registry
        self._evidence_store = evidence_store
        self._config = config
        self._clock = clock

    def collect_research_and_compare_brokers(
        self,
        *,
        correlation_id: str,
        instrument: str,
        side: OrderSide,
        quantity: Decimal,
        explicit_accounts: Dict[str, str],
    ) -> ResearchBundle:
        """Query read-only MCP tools, store provenance-tracked evidence, and compare brokers."""
        quotes_resp = self._mcp_hub.call_tool("market.list_quotes")
        quotes: Dict[str, MarketQuote] = quotes_resp.data
        for q in quotes.values():
            self._evidence_store.record_quote(q)

        if instrument not in quotes:
            raise ValueError(f"Target instrument {instrument!r} has no market quote")
        target_quote = quotes[instrument]

        notes_resp = self._mcp_hub.call_tool("research.list_notes", instrument=instrument)
        stored_notes: List[ResearchEvidence] = []
        flagged_ids: List[str] = []
        for note in notes_resp.data:
            stored = self._evidence_store.record_research(note)
            stored_notes.append(stored)
            if stored.adversarial_flags:
                flagged_ids.append(stored.evidence_id)

        snapshots: Dict[str, AccountSnapshot] = {}
        for broker_id in sorted(explicit_accounts.keys()):
            account_id = explicit_accounts[broker_id]
            snap_resp = self._mcp_hub.call_tool(
                "broker.get_account_snapshot",
                broker_id=broker_id,
                account_id=account_id,
            )
            snapshots[broker_id] = snap_resp.data

        options = self._compare_broker_allocations(
            instrument=instrument,
            side=side,
            quantity=quantity,
            quote=target_quote,
            quotes=quotes,
            snapshots=snapshots,
        )

        return ResearchBundle(
            correlation_id=correlation_id,
            collected_utc=self._clock.now_iso(),
            quotes=quotes,
            snapshots=snapshots,
            evidence=tuple(stored_notes),
            flagged_evidence_ids=tuple(sorted(flagged_ids)),
            allocation_options=tuple(options),
        )

    def _account_equity_gbp(
        self, snapshot: AccountSnapshot, quotes: Dict[str, MarketQuote]
    ) -> Decimal:
        equity = snapshot.cash_gbp
        for pos in snapshot.positions:
            price = quotes[pos.instrument].mid if pos.instrument in quotes else pos.avg_cost_gbp
            equity += pos.quantity * price
        return quantize_money(equity)

    def _compare_broker_allocations(
        self,
        *,
        instrument: str,
        side: OrderSide,
        quantity: Decimal,
        quote: MarketQuote,
        quotes: Dict[str, MarketQuote],
        snapshots: Dict[str, AccountSnapshot],
    ) -> List[BrokerAllocationOption]:
        limit_price = quote.ask if side == OrderSide.BUY else quote.bid
        notional = quantize_money(quantity * limit_price)

        total_equity_before = sum(
            (self._account_equity_gbp(snap, quotes) for snap in snapshots.values()),
            Decimal("0.00"),
        )
        # Estimate gross portfolio market value across brokers for exposure comparison
        broker_mv: Dict[str, Decimal] = {}
        for b_id, snap in snapshots.items():
            mv = Decimal("0.00")
            for pos in snap.positions:
                price = quotes[pos.instrument].mid if pos.instrument in quotes else pos.avg_cost_gbp
                mv += pos.quantity * price
            broker_mv[b_id] = quantize_money(mv)

        options: List[BrokerAllocationOption] = []
        for broker_id in sorted(snapshots.keys()):
            snap = snapshots[broker_id]
            cap = self._registry.get(broker_id)
            reasons: List[str] = []

            if instrument not in cap.supported_instruments:
                reasons.append(f"Instrument {instrument} not supported by {broker_id}")
            if quote.currency not in cap.supported_currencies:
                reasons.append(f"Currency {quote.currency} not supported by {broker_id}")
            if OrderType.LIMIT not in cap.supported_order_types:
                reasons.append(f"LIMIT orders not supported by {broker_id}")
            if notional > cap.max_order_notional_gbp:
                reasons.append(
                    f"Notional {notional} exceeds broker cap {cap.max_order_notional_gbp}"
                )

            spread_cost = quantize_money(
                notional * (cap.estimated_spread_bps / Decimal("10000"))
            )
            commission = quantize_money(cap.commission_flat_gbp)
            total_cost = quantize_money(commission + spread_cost)

            if side == OrderSide.BUY:
                post_cash = quantize_money(snap.cash_gbp - notional - commission)
                post_broker_mv = quantize_money(broker_mv[broker_id] + notional)
            else:
                post_cash = quantize_money(snap.cash_gbp + notional - commission)
                post_broker_mv = quantize_money(max(Decimal("0.00"), broker_mv[broker_id] - notional))

            if post_cash < self._config.min_cash_buffer_gbp:
                reasons.append(
                    f"Post-trade cash {post_cash} below buffer {self._config.min_cash_buffer_gbp}"
                )

            if total_equity_before > Decimal("0"):
                post_exposure_pct = quantize_pct(
                    (post_broker_mv / total_equity_before) * Decimal("100")
                )
            else:
                post_exposure_pct = Decimal("0.00")

            if post_exposure_pct > self._config.max_broker_exposure_pct:
                reasons.append(
                    f"Post-trade broker exposure {post_exposure_pct}% exceeds "
                    f"cap {self._config.max_broker_exposure_pct}%"
                )

            options.append(
                BrokerAllocationOption(
                    broker_id=broker_id,
                    account_id=snap.account_id,
                    instrument=instrument,
                    side=side,
                    quantity=quantity,
                    limit_price=limit_price,
                    currency=quote.currency,
                    gross_notional_gbp=notional,
                    estimated_commission_gbp=commission,
                    estimated_spread_cost_gbp=spread_cost,
                    total_estimated_cost_gbp=total_cost,
                    post_trade_broker_exposure_pct=post_exposure_pct,
                    post_trade_cash_gbp=post_cash,
                    eligible=len(reasons) == 0,
                    ineligible_reasons=tuple(reasons),
                )
            )

        # Deterministic sort: eligible first, then lowest total cost, then broker_id
        options.sort(key=lambda o: (not o.eligible, o.total_estimated_cost_gbp, o.broker_id))
        return options

    def build_proposal(
        self,
        *,
        intent_id: str,
        bundle: ResearchBundle,
        selected_broker_id: str,
        selected_account_id: str,
        instrument: str,
        side: OrderSide,
        quantity: Decimal,
        order_type: OrderType = OrderType.LIMIT,
        limit_price: Optional[Decimal] = None,
        rationale: Optional[str] = None,
    ) -> PaperOrderIntent:
        """Emit a typed PaperOrderIntent proposal using only clean (non-adversarial) evidence."""
        quote = bundle.quotes[instrument]
        effective_price = (
            limit_price
            if limit_price is not None
            else (quote.ask if side == OrderSide.BUY else quote.bid)
        )
        # Filter out flagged adversarial notes from supporting citations, while keeping audit visibility
        clean_evidence_ids = tuple(
            e.evidence_id for e in bundle.evidence if not e.adversarial_flags
        )
        now = self._clock.now()
        expires = now + timedelta(seconds=self._config.approval_ttl_seconds)

        default_rationale = (
            f"Paper allocation proposal for {side.value} {quantity} {instrument} "
            f"via {selected_broker_id} ({selected_account_id}) at {effective_price} {quote.currency} "
            f"based on comparative two-broker cost and exposure analysis."
        )
        return PaperOrderIntent(
            intent_id=intent_id,
            correlation_id=bundle.correlation_id,
            mode=TradingMode.PAPER,
            broker_id=selected_broker_id,
            account_id=selected_account_id,
            instrument=instrument,
            side=side,
            quantity=quantity,
            order_type=order_type,
            limit_price=effective_price,
            currency=quote.currency,
            proposer_id=self.agent_id,
            proposer_role=self.role,
            created_utc=format_utc(now),
            expires_utc=format_utc(expires),
            quote_timestamp_utc=quote.timestamp_utc,
            evidence_ids=clean_evidence_ids,
            rationale=rationale or default_rationale,
            config_version=self._config.config_version,
            policy_version=self._config.policy_version,
            metadata={
                "adversarial_notes_quarantined": list(bundle.flagged_evidence_ids),
                "brokers_compared": [opt.broker_id for opt in bundle.allocation_options],
            },
        )
