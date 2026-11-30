"""Contract tests for project 6 (unified-uk-broker-gateway) via BrokerGateway."""

from __future__ import annotations

from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

import pytest

from tests.helpers import CLOCK, make_instrument, make_order, make_quote
from uk_trading.domain.errors import (
    CapabilityUnsupported,
    Conflict,
    PolicyDenied,
    StaleData,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash
from uk_trading.domain.models import (
    AssetClass,
    IntegrationStatus,
    OrderStatus,
    OrderType,
)
from uk_trading.integrations.base import IntegrationAdapter
from uk_trading.integrations.brokers.base import BrokerAdapter
from uk_trading.integrations.brokers.gateway import BrokerGateway

pytestmark = pytest.mark.sibling

D = Decimal
BROKERS = ["ibkr", "ig", "oanda", "saxo", "trading212"]


def azn(**overrides):
    base = {
        "instrument_id": "EQ-AZN-XLON", "symbol": "AZN", "name": "AstraZeneca PLC (synthetic)",
        "venue_ids": {"XLON": "AZN.L", "ibkr": "26559802", "trading212": "AZNl_EQ", "saxo": "211:Stock"},
        "tick_size": D("2"),
    }
    base.update(overrides)
    return make_instrument(**base)


def gbpusd():
    return make_instrument(
        instrument_id="FX-GBPUSD", symbol="GBP/USD", name="GBP/USD spot (synthetic)", asset_class=AssetClass.FX,
        venue_ids={"oanda": "GBP_USD", "saxo": "31:FxSpot", "ibkr": "12087797"}, quote_unit="USD",
        settlement_currency="USD", tick_size=D("0.0001"), lot_size=D("1"),
    )


def ftse(asset_class=AssetClass.CFD, epic="IX.D.FTSE.CFD.IP"):
    return make_instrument(
        instrument_id=f"{asset_class.value}-FTSE100", symbol="FTSE100", name="FTSE 100 (synthetic)",
        asset_class=asset_class, venue_ids={"ig": epic}, quote_unit="GBP", settlement_currency="GBP",
        tick_size=D("0.1"), lot_size=D("0.5"), multiplier=D("10") if asset_class == AssetClass.CFD else D("1"),
    )


def limit_buy(instrument, broker_id, quantity="1500", price="10412", **kwargs):
    return make_order(instrument, broker_id=broker_id, venue_id="XLON", quantity=quantity, limit_price=price,
                      suffix=kwargs.pop("suffix", broker_id), **kwargs)


def cents(value: Decimal) -> Decimal:
    return value.quantize(D("0.01"), rounding=ROUND_HALF_UP)


@pytest.fixture()
def gateway(registry) -> BrokerGateway:
    return registry.get(6)


def test_registry_resolves_gateway(registry, gateway):
    assert registry.adapter_class(6) is BrokerGateway
    assert isinstance(gateway, IntegrationAdapter) and not isinstance(gateway, BrokerAdapter)
    assert registry.by_capability("BrokerGateway") is gateway


def test_capabilities_for_all_five_brokers_list_unsupported_explicitly(gateway):
    caps = {c.broker_id: c for c in gateway.list_capabilities()}
    assert list(caps) == BROKERS
    assert caps["ibkr"].asset_classes == [AssetClass.EQUITY, AssetClass.ETF, AssetClass.FX]
    assert caps["trading212"].asset_classes == [AssetClass.EQUITY, AssetClass.ETF]
    assert caps["ig"].asset_classes == [AssetClass.CFD]
    assert caps["saxo"].asset_classes == [AssetClass.CFD, AssetClass.EQUITY, AssetClass.ETF, AssetClass.FX]
    assert caps["oanda"].asset_classes == [AssetClass.FX]
    assert {"asset_class:EQUITY", "asset_class:SPREAD_BET", "product_class:CASH_EQUITY"} <= set(caps["ig"].unsupported)
    assert {"asset_class:CFD", "product_class:CFD", "fractional quantity"} <= set(caps["oanda"].unsupported)
    assert {"short selling", "product_class:FX"} <= set(caps["trading212"].unsupported)
    for cap in caps.values():
        assert "asset_class:GILT" in cap.unsupported and "asset_class:OPTION" in cap.unsupported
        assert cap.constraints["venue_id_key"].startswith(cap.broker_id)
        assert cap.verification_status == IntegrationStatus.FIXTURE_VERIFIED


def test_ensure_supported_matrix(gateway):
    equity, fx = azn(), gbpusd()
    for broker in ("ibkr", "trading212", "saxo"):
        gateway.ensure_supported(broker, equity, OrderType.LIMIT)
    for broker in ("ig", "oanda"):
        with pytest.raises(CapabilityUnsupported) as refused:
            gateway.ensure_supported(broker, equity, OrderType.LIMIT)
        violations = refused.value.details["violations"]
        assert f"{broker} does not support asset class EQUITY" in violations
        assert any("product class CASH_EQUITY" in v for v in violations)
    with pytest.raises(CapabilityUnsupported, match="no broker-native identifier mapping"):
        gateway.ensure_supported("saxo", azn(venue_ids={"XLON": "AZN.L", "ibkr": "26559802"}), OrderType.MARKET)

    for broker in ("oanda", "saxo", "ibkr"):
        gateway.ensure_supported(broker, fx, OrderType.MARKET)
    with pytest.raises(CapabilityUnsupported, match="product class FX"):
        gateway.ensure_supported("trading212", fx, OrderType.MARKET)

    gateway.ensure_supported("ig", ftse(), OrderType.MARKET)
    with pytest.raises(CapabilityUnsupported, match="SPREAD_BET") as bet:
        gateway.ensure_supported("ig", ftse(AssetClass.SPREAD_BET, "IX.D.FTSE.DAILY.IP"), OrderType.MARKET)
    assert bet.value.details["violations"] == ["no gateway product class for SPREAD_BET"]
    with pytest.raises(CapabilityUnsupported, match="not part of the unified gateway"):
        gateway.ensure_supported("etoro", equity, OrderType.MARKET)


@pytest.mark.parametrize(
    "broker_id,native,expected",
    [
        ("ibkr", "PENDING_SUBMIT", OrderStatus.PENDING_SUBMIT),
        ("ibkr", "SUBMITTED", OrderStatus.SUBMITTED),
        ("ibkr", "PARTIALLY_FILLED", OrderStatus.PARTIALLY_FILLED),
        ("ibkr", "SUBMIT_UNCERTAIN", OrderStatus.UNKNOWN),
        ("ibkr", "RISK_REJECTED", OrderStatus.REJECTED),
        ("trading212", "NEW", OrderStatus.SUBMITTED),
        ("trading212", "filled", OrderStatus.FILLED),
        ("trading212", "AMBIGUOUS_OUTCOME", OrderStatus.UNKNOWN),
        ("ig", "ACCEPTED", OrderStatus.FILLED),
        ("ig", "REJECTED", OrderStatus.REJECTED),
        ("ig", "UNCONFIRMED", OrderStatus.UNKNOWN),
        ("saxo", "WORKING", OrderStatus.SUBMITTED),
        ("saxo", "EXPIRED", OrderStatus.CANCELLED),
        ("saxo", "AMBIGUOUS_PENDING_RECON", OrderStatus.UNKNOWN),
        ("oanda", "PENDING", OrderStatus.SUBMITTED),
        ("oanda", "ALREADY_FILLED", OrderStatus.FILLED),
        ("oanda", "CANCELLED", OrderStatus.CANCELLED),
        ("oanda", "SOMETHING_NEW", OrderStatus.UNKNOWN),
    ],
)
def test_normalised_status(gateway, broker_id, native, expected):
    assert gateway.normalise_status(broker_id, native) is expected


def test_normalise_status_rejects_bad_input(gateway):
    with pytest.raises(CapabilityUnsupported):
        gateway.normalise_status("etoro", "FILLED")
    with pytest.raises(ValidationFailure):
        gateway.normalise_status("ibkr", "  ")


def test_submit_known_answer_fees_per_broker(gateway):
    equity = azn()
    quote = make_quote(equity, "10410", "10412")
    gross = D("1500") * D("10412") / D("100")
    stamp = cents(gross * D("0.005"))
    expected_fee = {
        "ibkr": cents(gross * D("0.0005")) + stamp,       # 0.05% commission + 0.5% SDRT
        "trading212": stamp,                               # commission free + SDRT
        "saxo": cents(gross * D("0.0008")) + stamp,       # 0.08% commission + SDRT
    }
    assert expected_fee == {"ibkr": D("858.99"), "trading212": D("780.90"), "saxo": D("905.84")}
    for broker, fee in expected_fee.items():
        order = limit_buy(equity, broker)
        new, fill = gateway.submit(order, equity, quote, clock=CLOCK)
        assert (new.sequence, new.exec_type, new.leaves_quantity) == (1, "NEW", D("1500"))
        assert (fill.sequence, fill.exec_type, fill.broker_id) == (2, "FILL", broker)
        assert fill.last_quantity == D("1500") and fill.last_price == D("10412") and fill.quote_unit == "GBX"
        assert fill.fee_amount == fee and fill.fee_currency == "GBP" and fill.executed_at == CLOCK
        assert fill.source.endswith(f"[{broker}]")
        assert gateway.normalise_status(broker, "FILLED") is OrderStatus.FILLED

    fx = gbpusd()
    fx_order = make_order(fx, broker_id="oanda", venue_id="OTC-FX", quantity="50000", order_type=OrderType.MARKET)
    fx_fill = gateway.submit(fx_order, fx, make_quote(fx, "1.2745", "1.2747"), clock=CLOCK)[-1]
    # The sibling OANDA fixture broker widens each side by 1 bp of the quoted spread width.
    widened_ask = D("1.2747") + (D("1.2747") - D("1.2745")) * D("1") / D("10000")
    assert widened_ask == D("1.27470002")
    assert fx_fill.exec_type == "FILL" and fx_fill.last_price == widened_ask and fx_fill.fee_amount == 0

    resting = limit_buy(equity, "ibkr", quantity="10", price="10400", suffix="rest")
    assert [r.exec_type for r in gateway.submit(resting, equity, quote, clock=CLOCK)] == ["NEW"]
    partial = gateway.submit(limit_buy(equity, "ibkr", suffix="half"), equity, quote, clock=CLOCK, partial_fill=True)
    assert [(r.exec_type, r.cumulative_quantity, r.leaves_quantity) for r in partial] == [
        ("NEW", D("0"), D("1500")), ("PARTIAL_FILL", D("750"), D("750"))
    ]


def test_idempotent_duplicate_submit_conflict_and_reconcile(gateway):
    equity = azn()
    quote = make_quote(equity, "10410", "10412")
    session = gateway.open_session(clock=CLOCK)
    try:
        order = limit_buy(equity, "ibkr")
        first = gateway.submit(order, equity, quote, clock=CLOCK, session=session)
        again = gateway.submit(order, equity, quote, clock=CLOCK, session=session)
        assert first == again and (session.submissions, session.replays) == (1, 1)
        assert len(session.gateway.list_orders()) == 1  # one canonical order, one broker dispatch

        changed = limit_buy(equity, "ibkr", quantity="1400")
        with pytest.raises(Conflict):
            gateway.submit(changed, equity, quote, clock=CLOCK, session=session)

        report = gateway.reconcile(session)
        assert report["status"] == "MATCHED" and report["brokers_checked"] == BROKERS
        assert report["unknown_orders_remaining"] == 0 and report["discrepancies"] == []
        assert (report["submissions"], report["replays"]) == (1, 1) and "run_id" not in report
        assert gateway.reconcile(session, broker_id="ibkr")["brokers_checked"] == ["ibkr"]
    finally:
        session.close()


def test_unsupported_product_is_rejected_not_rerouted(gateway):
    equity = azn()
    quote = make_quote(equity, "10410", "10412")
    session = gateway.open_session(clock=CLOCK)
    try:
        for broker in ("ig", "oanda"):
            with pytest.raises(CapabilityUnsupported) as refused:
                gateway.submit(limit_buy(equity, broker), equity, quote, clock=CLOCK, session=session)
            assert refused.value.details["broker_id"] == broker
        assert session.submissions == 0 and session.gateway.list_orders() == []
        bet = ftse(AssetClass.SPREAD_BET, "IX.D.FTSE.DAILY.IP")
        with pytest.raises(CapabilityUnsupported, match="SPREAD_BET"):
            gateway.submit(make_order(bet, broker_id="ig", venue_id="OTC-CFD", quantity="2",
                                      order_type=OrderType.MARKET), bet, make_quote(bet, "8250", "8252"),
                           clock=CLOCK, session=session)
        assert session.gateway.list_orders() == []
    finally:
        session.close()
    with pytest.raises(CapabilityUnsupported):
        gateway.submit(limit_buy(equity, "etoro"), equity, quote, clock=CLOCK)


def test_invalid_inputs_map_to_typed_errors(gateway):
    equity = azn()
    quote = make_quote(equity, "10410", "10412")
    stale = make_quote(equity, "10410", "10412", as_of=CLOCK - timedelta(minutes=10))
    with pytest.raises(StaleData):
        gateway.submit(limit_buy(equity, "ibkr"), equity, stale, clock=CLOCK)
    with pytest.raises(PolicyDenied) as collar:
        gateway.submit(limit_buy(equity, "ibkr", price="12000"), equity, quote, clock=CLOCK)
    assert collar.value.details["reason_code"] == "PRICE_COLLAR"
    with pytest.raises(ValidationFailure, match="tick_size"):
        gateway.submit(limit_buy(equity, "ibkr", price="10411"), equity, quote, clock=CLOCK)
    with pytest.raises(ValidationFailure, match="different instruments"):
        gateway.submit(limit_buy(equity, "ibkr"), azn(instrument_id="EQ-OTHER"), quote, clock=CLOCK)


def test_determinism_and_self_check(gateway):
    equity = azn()
    quote = make_quote(equity, "10410", "10412")
    order = limit_buy(equity, "saxo")
    assert canonical_hash(gateway.submit(order, equity, quote, clock=CLOCK)) == canonical_hash(
        gateway.submit(order, equity, quote, clock=CLOCK)
    )
    assert canonical_hash(gateway.list_capabilities()) == canonical_hash(gateway.list_capabilities())
    evidence = gateway.self_check()
    assert evidence.status == IntegrationStatus.FIXTURE_VERIFIED
    assert evidence.output_sha256 == gateway.self_check().output_sha256
    assert evidence.summary["brokers"] == BROKERS
    assert evidence.summary["outcomes"]["ibkr"]["idempotent_replay_identical"] is True
    assert "unsupported" in evidence.summary["outcomes"]["ig"] and "unsupported" in evidence.summary["outcomes"]["oanda"]
    assert evidence.summary["reconciliation"]["status"] == "MATCHED"
