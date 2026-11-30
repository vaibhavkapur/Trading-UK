"""Test helpers for building contract-valid domain objects."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from uk_trading.domain.models import (
    AssetClass,
    Instrument,
    Order,
    OrderType,
    Provenance,
    Quote,
    Side,
)

CLOCK = datetime(2026, 11, 27, 9, 30, 0, tzinfo=timezone.utc)


def make_instrument(**overrides) -> Instrument:
    base = dict(
        instrument_id="EQ-VOD-XLON",
        symbol="VOD",
        name="Vodafone Group PLC (synthetic)",
        asset_class=AssetClass.EQUITY,
        venue_ids={"XLON": "VOD.L"},
        quote_unit="GBX",
        settlement_currency="GBP",
        tick_size=Decimal("0.02"),
        lot_size=Decimal("1"),
        multiplier=Decimal("1"),
        provenance=Provenance(source_id="test-fixture", synthetic=True),
    )
    base.update(overrides)
    return Instrument(**base)


def make_quote(instrument: Instrument, bid: str, ask: str, **overrides) -> Quote:
    base = dict(
        instrument_id=instrument.instrument_id,
        bid=Decimal(bid),
        ask=Decimal(ask),
        last=(Decimal(bid) + Decimal(ask)) / 2,
        quote_unit=instrument.quote_unit,
        source_time=CLOCK,
        received_time=CLOCK,
        as_of=CLOCK,
        source_id="test-fixture",
        executable=True,
    )
    base.update(overrides)
    return Quote(**base)


def make_order(instrument: Instrument, *, broker_id: str, venue_id: str, quantity: str, side: Side = Side.BUY,
               order_type: OrderType = OrderType.LIMIT, limit_price: str = None, suffix: str = "1", **overrides) -> Order:
    base = dict(
        order_id=f"ord-test-{suffix}",
        client_order_id=f"cl-test-{suffix}",
        proposal_id="prop-test-1",
        leg_id="leg-1",
        account_id="ACC-DEMO-GBP-001",
        portfolio_id="PF-DEMO-001",
        broker_id=broker_id,
        venue_id=venue_id,
        instrument_id=instrument.instrument_id,
        side=side,
        quantity=Decimal(quantity),
        order_type=order_type,
        limit_price=Decimal(limit_price) if limit_price is not None else None,
        quote_unit=instrument.quote_unit,
        settlement_currency=instrument.settlement_currency,
        created_at=CLOCK,
        correlation_id="corr-test-1",
    )
    base.update(overrides)
    return Order(**base)


def make_proposal(instrument: Instrument, *, quantity: str = "1500", limit_price: str = "10414",
                  proposer_id: str = "demo.trader", proposal_id: str = "prop-test-1",
                  account_id: str = "ACC-DEMO-GBP-001", expires_in_seconds: int = 1800, **overrides):
    from datetime import timedelta

    from uk_trading.domain.models import OrderLeg, OrderProposal, RoutingEnvelope

    leg = OrderLeg(
        leg_id="leg-1", instrument_id=instrument.instrument_id, side=Side.BUY, quantity=Decimal(quantity),
        order_type=OrderType.LIMIT, limit_price=Decimal(limit_price), quote_unit=instrument.quote_unit,
        settlement_currency=instrument.settlement_currency,
    )
    expires = CLOCK + timedelta(seconds=expires_in_seconds)
    base = dict(
        proposal_id=proposal_id, account_id=account_id, portfolio_id="PF-DEMO-001", proposer_id=proposer_id,
        created_at=CLOCK, expires_at=expires, snapshot_id="MS-test", snapshot_hash="0" * 64, legs=[leg],
        evidence_ids=["ev-1"], estimated_notional_base=Decimal("156210.00"), estimated_costs_base=Decimal("25.00"),
        policy_version="pol-test",
        routing_envelope=RoutingEnvelope(
            eligible_venues=["XLON"], eligible_brokers=["ibkr"], max_quantity=Decimal(quantity),
            max_notional_base=Decimal("160000"), max_cost_base=Decimal("500"),
            limit_price_bound=Decimal(limit_price), expires_at=expires,
        ),
        rationale="test proposal", correlation_id="corr-test-1",
    )
    base.update(overrides)
    return OrderProposal(**base)
