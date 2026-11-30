"""Contract tests for project 4 (saxo-multi-asset-trading-engine) via SaxoBrokerAdapter."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from tests.helpers import CLOCK, make_instrument, make_order, make_quote
from uk_trading.domain.errors import (
    CapabilityUnsupported,
    MissingFX,
    PolicyDenied,
    StaleData,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash
from uk_trading.domain.models import AssetClass, IntegrationStatus, OrderType, Side
from uk_trading.integrations.brokers.saxo import SaxoBrokerAdapter

pytestmark = pytest.mark.sibling

D = Decimal


def azn(**overrides):
    base = {
        "instrument_id": "EQ-AZN-XLON", "symbol": "AZN", "name": "AstraZeneca PLC (synthetic)",
        "venue_ids": {"XLON": "AZN.L", "saxo": "211:Stock"}, "tick_size": D("2"),
    }
    base.update(overrides)
    return make_instrument(**base)


def gbpusd(**overrides):
    base = {
        "instrument_id": "FX-GBPUSD", "symbol": "GBP/USD", "name": "GBP/USD spot (synthetic)", "asset_class": AssetClass.FX,
        "venue_ids": {"saxo": "31:FxSpot"}, "quote_unit": "USD", "settlement_currency": "USD", "tick_size": D("0.0001"),
        "lot_size": D("1000"),
    }
    base.update(overrides)
    return make_instrument(**base)


def stream_events():
    return [
        {"kind": "delta", "sequence": 2, "bid": D("10412"), "ask": D("10414")},
        {"kind": "delta", "sequence": 2, "bid": D("10000"), "ask": D("10002")},   # duplicate sequence: ignored
        {"kind": "delta", "sequence": 5, "bid": D("10420"), "ask": D("10422")},   # gap: resync from snapshot
        {"kind": "heartbeat"},
        {"kind": "delta", "sequence": 3, "bid": D("10414"), "ask": D("10416")},
        {"kind": "reset", "sequence": 10, "bid": D("10416"), "ask": D("10418")},
        {"kind": "delta", "sequence": 11, "bid": D("10418"), "ask": D("10420")},
        {"kind": "disconnect", "sequence": 20, "bid": D("10420"), "ask": D("10422")},
        {"kind": "delta", "sequence": 21, "bid": D("10422"), "ask": D("10424")},
    ]


@pytest.fixture()
def adapter(registry) -> SaxoBrokerAdapter:
    return registry.get(4)


def test_registry_resolves_adapter_and_capabilities(registry, adapter):
    assert registry.adapter_class(4) is SaxoBrokerAdapter
    caps = adapter.capabilities()
    assert caps.asset_classes == [AssetClass.EQUITY, AssetClass.ETF, AssetClass.FX]
    assert caps.supports_streaming is True and caps.supports_partial_fills is False
    assert "saxo_asset_type:StockOption (disabled in SIM)" in caps.unsupported
    assert caps.constraints["max_single_order_notional_gbp"] == "250000.00"


def test_supported_asset_orders_known_answers(adapter):
    equity = azn()
    quote = make_quote(equity, "10410", "10412")
    order = make_order(equity, broker_id="saxo", venue_id="XLON", quantity="1500", limit_price="10412")
    new, fill = adapter.execute_paper_order(order, equity, quote, clock=CLOCK)
    assert (new.exec_type, new.leaves_quantity) == ("NEW", D("1500"))
    assert fill.exec_type == "FILL" and fill.last_quantity == D("1500") and fill.leaves_quantity == 0
    assert fill.last_price == D("10412") and fill.quote_unit == "GBX"  # GBP 104.12 inside Saxo, back in pence
    gross_gbp = D("1500") * D("10412") / D("100")
    assert fill.fee_amount == gross_gbp * D("0.0005") == D("78.09") and fill.fee_currency == "GBP"
    assert fill.executed_at == CLOCK
    status = adapter.order_status(order, [new, fill, fill])
    assert status["native_status"] == "FILLED" and status["cumulative_quantity"] == D("1500")
    assert adapter.order_status(order, [new])["native_status"] == "WORKING"

    etf = azn(instrument_id="ETF-ISF-XLON", symbol="ISF", asset_class=AssetClass.ETF,
              venue_ids={"XLON": "ISF.L", "saxo": "211:Etf"}, tick_size=D("0.1"))
    small = make_order(etf, broker_id="saxo", venue_id="XLON", quantity="10", order_type=OrderType.MARKET)
    etf_fill = adapter.execute_paper_order(small, etf, make_quote(etf, "814.9", "815.0"), clock=CLOCK)[-1]
    assert etf_fill.last_price == D("815.0") and etf_fill.fee_amount == D("3.00")  # GBP 81.50 notional: minimum

    fx = gbpusd()
    sell = make_order(fx, broker_id="saxo", venue_id="FX-OTC", quantity="100000", side=Side.SELL,
                      order_type=OrderType.MARKET)
    fx_fill = adapter.execute_paper_order(sell, fx, make_quote(fx, "1.2745", "1.2747"), clock=CLOCK)[-1]
    assert fx_fill.last_price == D("1.2745") and fx_fill.fee_amount == 0 and fx_fill.quote_unit == "USD"

    resting = make_order(equity, broker_id="saxo", venue_id="XLON", quantity="10", limit_price="10400")
    assert [r.exec_type for r in adapter.execute_paper_order(resting, equity, quote, clock=CLOCK)] == ["NEW"]


def test_stream_gap_reset_and_reconnect_recovery(adapter):
    equity = azn()
    quote = make_quote(equity, "10410", "10412")
    result = adapter.replay_stream(equity, quote, stream_events(), clock=CLOCK)

    assert result["instrument_key"] == "211:Stock"
    assert result["gaps"] == 1 and result["stale_ignored"] == 1 and result["deltas_applied"] == 4
    assert result["resets"] == 2  # one gap-triggered resync plus the explicit _resetsubscriptions
    assert result["reconnects"] == 1 and result["backoff_seconds"] == [0.25]
    assert result["context_id"] == "sim-ctx-002"  # fresh context after the reconnect
    book = result["book"]
    assert (book["bid"], book["ask"], book["quote_unit"]) == (D("10422"), D("10424"), "GBX")
    assert book["last_sequence"] == 21
    kinds = [event["event_type"] for event in result["trace"]]
    gap = kinds.index("SEQUENCE_GAP_DETECTED")
    assert kinds[gap + 1 : gap + 4] == ["CONTROL_RESET_SUBSCRIPTIONS", "SUBSCRIPTION_ACTIVE", "SUBSCRIPTION_RESYNCED"]
    assert kinds[-4:] == ["WS_DISCONNECTED", "WS_CONNECTED", "SUBSCRIPTION_ACTIVE", "RECONNECT_RESUBSCRIBED"][-3:] + [
        "DELTA_APPLIED"
    ]
    # The gap delta (sequence 5) was never applied: the book resynced at sequence 2.
    assert {"event_type": "SUBSCRIPTION_RESYNCED", "sequence": 2} in result["trace"]

    quiet = adapter.replay_stream(equity, quote, [], clock=CLOCK)
    assert quiet["book"]["bid"] == D("10410") and quiet["book"]["last_sequence"] == 1 and quiet["gaps"] == 0


def test_unsupported_and_invalid_inputs(adapter):
    equity = azn()
    quote = make_quote(equity, "10410", "10412")
    order = make_order(equity, broker_id="saxo", venue_id="XLON", quantity="1500", limit_price="10412")
    with pytest.raises(CapabilityUnsupported, match="partial"):
        adapter.execute_paper_order(order, equity, quote, clock=CLOCK, fill_schedule=[D("500"), D("1000")])
    cfd = azn(asset_class=AssetClass.CFD)
    with pytest.raises(CapabilityUnsupported):
        adapter.execute_paper_order(order, cfd, quote, clock=CLOCK)
    with pytest.raises(CapabilityUnsupported, match="Uic"):
        adapter.replay_stream(azn(venue_ids={"XLON": "AZN.L"}), quote, [], clock=CLOCK)
    with pytest.raises(ValidationFailure, match="Etf|ETF"):
        adapter.execute_paper_order(order, azn(asset_class=AssetClass.ETF), quote, clock=CLOCK)
    with pytest.raises(ValidationFailure, match="Uic"):
        adapter.execute_paper_order(order, azn(venue_ids={"saxo": "AZN:Stock"}), quote, clock=CLOCK)

    too_big = make_order(equity, broker_id="saxo", venue_id="XLON", quantity="3000", order_type=OrderType.MARKET)
    with pytest.raises(PolicyDenied) as denied:  # GBP 312,360 > sibling GBP 250,000 single-order cap
        adapter.execute_paper_order(too_big, equity, quote, clock=CLOCK)
    assert denied.value.details["reason_code"] == "MAX_ORDER_NOTIONAL"
    off_tick = make_order(equity, broker_id="saxo", venue_id="XLON", quantity="10", limit_price="10411")
    with pytest.raises(ValidationFailure, match="tick_size"):
        adapter.execute_paper_order(off_tick, equity, quote, clock=CLOCK)
    stale = make_quote(equity, "10410", "10412", as_of=CLOCK - timedelta(minutes=10))
    with pytest.raises(StaleData):
        adapter.execute_paper_order(order, equity, stale, clock=CLOCK)

    usdjpy = gbpusd(instrument_id="FX-USDJPY", symbol="USD/JPY", venue_ids={"saxo": "42:FxSpot"}, quote_unit="JPY",
                    settlement_currency="JPY", tick_size=D("0.01"))
    with pytest.raises(MissingFX):
        adapter.execute_paper_order(
            make_order(usdjpy, broker_id="saxo", venue_id="FX-OTC", quantity="1000", order_type=OrderType.MARKET),
            usdjpy, make_quote(usdjpy, "150.10", "150.12"), clock=CLOCK,
        )
    for bad in ({"kind": "tick"}, {"kind": "delta", "sequence": 0, "bid": D("1"), "ask": D("2")},
                {"kind": "delta", "sequence": 2, "bid": 10412.0, "ask": 10414.0}):
        with pytest.raises(ValidationFailure):
            adapter.replay_stream(equity, quote, [bad], clock=CLOCK)


def test_determinism_and_self_check(adapter):
    equity = azn()
    quote = make_quote(equity, "10410", "10412")
    order = make_order(equity, broker_id="saxo", venue_id="XLON", quantity="1500", limit_price="10412")
    assert canonical_hash(adapter.execute_paper_order(order, equity, quote, clock=CLOCK)) == canonical_hash(
        adapter.execute_paper_order(order, equity, quote, clock=CLOCK)
    )
    assert canonical_hash(adapter.replay_stream(equity, quote, stream_events(), clock=CLOCK)) == canonical_hash(
        adapter.replay_stream(equity, quote, stream_events(), clock=CLOCK)
    )
    evidence = adapter.self_check()
    assert evidence.status == IntegrationStatus.FIXTURE_VERIFIED
    assert evidence.output_sha256 == adapter.self_check().output_sha256
    assert evidence.summary["commission_gbp"] == "13.42"  # 0.05% of 1000 x GBP 26.84
    assert evidence.summary["stream"]["final_sequence"] == 21 and evidence.summary["stream"]["reconnects"] == 1
