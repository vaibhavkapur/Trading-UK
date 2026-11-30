"""Contract tests for project 3 (ig-algorithmic-trading-engine) via IGBrokerAdapter."""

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
from uk_trading.integrations.brokers.ig import MARGIN_CODES, IGBrokerAdapter

pytestmark = pytest.mark.sibling

D = Decimal
CFD_EPIC = "IX.D.FTSE.CFD.IP"
BET_EPIC = "IX.D.FTSE.DAILY.IP"


def ftse_cfd(**overrides):
    base = {
        "instrument_id": "CFD-FTSE100-IG", "symbol": "FTSE100", "name": "FTSE 100 Cash CFD (synthetic)",
        "asset_class": AssetClass.CFD, "venue_ids": {"ig": CFD_EPIC}, "quote_unit": "GBP", "settlement_currency": "GBP",
        "tick_size": D("0.1"), "lot_size": D("0.5"), "multiplier": D("10"),
    }
    base.update(overrides)
    return make_instrument(**base)


def ftse_bet(**overrides):
    return ftse_cfd(**{"instrument_id": "SB-FTSE100-IG", "name": "FTSE 100 Daily Funded Bet (synthetic)",
                              "asset_class": AssetClass.SPREAD_BET, "venue_ids": {"ig": BET_EPIC}, "multiplier": D("1"),
                       **overrides})


def deal(instrument, quantity, **kwargs):
    kwargs.setdefault("order_type", OrderType.MARKET)
    return make_order(instrument, broker_id="ig", venue_id="IG-OTC", quantity=quantity, **kwargs)


@pytest.fixture()
def adapter(registry) -> IGBrokerAdapter:
    return registry.get(3)


def test_registry_resolves_adapter_and_capabilities(registry, adapter):
    assert registry.adapter_class(3) is IGBrokerAdapter
    caps = adapter.capabilities()
    assert caps.asset_classes == [AssetClass.CFD, AssetClass.SPREAD_BET]
    assert caps.order_types == [OrderType.MARKET] and caps.supports_partial_fills is False
    assert CFD_EPIC in caps.constraints["epics"] and BET_EPIC in caps.constraints["epics"]
    assert any(item.startswith("order_type:LIMIT") for item in caps.unsupported)
    assert "asset_class:EQUITY" in caps.unsupported


def test_cfd_and_spread_bet_exposure_known_answers(adapter):
    cfd, bet = ftse_cfd(), ftse_bet()
    cfd_exposure = adapter.exposure(cfd, make_quote(cfd, "8250", "8252"), side=Side.BUY, size=D("2"), clock=CLOCK)
    bet_exposure = adapter.exposure(bet, make_quote(bet, "8248", "8250"), side=Side.BUY, size=D("2"), clock=CLOCK)

    # CFD: 2 contracts x GBP 10 per point x 8252 points; 5% margin.
    assert cfd_exposure["sizing"] == "contracts" and cfd_exposure["product_type"] == "CFD"
    assert cfd_exposure["value_per_point"] == D("2") * D("10") == D("20")
    assert cfd_exposure["reference_price"] == D("8252")
    assert cfd_exposure["notional_account_ccy"] == D("2") * D("10") * D("8252") == D("165040.00")
    assert cfd_exposure["required_margin_account_ccy"] == D("165040.00") * D("0.05") == D("8252.00")

    # Spread bet: GBP 2 per point stake x 8250 points; 5% margin.
    assert bet_exposure["sizing"] == "stake_per_point" and bet_exposure["product_type"] == "SPREAD_BET"
    assert bet_exposure["value_per_point"] == D("2")
    assert bet_exposure["notional_account_ccy"] == D("2") * D("8250") == D("16500.00")
    assert bet_exposure["required_margin_account_ccy"] == D("825.00")
    # Same size, same index level: the CFD carries ten times the spread-bet exposure.
    assert cfd_exposure["value_per_point"] == 10 * bet_exposure["value_per_point"]

    short = adapter.exposure(cfd, make_quote(cfd, "8250", "8252"), side=Side.SELL, size=D("2"), clock=CLOCK)
    assert short["reference_price"] == D("8250") and short["notional_account_ccy"] == D("165000.00")
    assert cfd_exposure["catalogue_sha256"] == bet_exposure["catalogue_sha256"]


def test_paper_deal_fills_at_offer_without_fees(adapter):
    cfd = ftse_cfd()
    quote = make_quote(cfd, "8250", "8252")
    order = deal(cfd, "2")
    reports = adapter.execute_paper_order(order, cfd, quote, clock=CLOCK)
    assert [(r.sequence, r.exec_type) for r in reports] == [(1, "NEW"), (2, "FILL")]
    fill = reports[1]
    assert fill.last_quantity == D("2") and fill.last_price == D("8252") and fill.leaves_quantity == 0
    assert fill.fee_amount == 0 and fill.fee_currency == "GBP" and fill.executed_at == CLOCK
    assert adapter.check_margin(order, cfd, quote, clock=CLOCK)["approved"] is True

    status = adapter.order_status(order, reports)
    assert status["native_status"] == "ACCEPTED" and status["cumulative_quantity"] == D("2")
    assert status["average_price"] == D("8252")
    assert adapter.order_status(order, reports[:1])["native_status"] == "UNCONFIRMED"


def test_margin_breach_is_policy_denied_with_reason_code(adapter):
    cfd = ftse_cfd()
    quote = make_quote(cfd, "8250", "8252")
    order = deal(cfd, "2")  # needs GBP 8,252.00 margin

    with pytest.raises(PolicyDenied) as utilisation:
        adapter.check_margin(order, cfd, quote, clock=CLOCK, account_equity=D("10000"))
    details = utilisation.value.details
    assert details["reason_code"] == "MARGIN_UTILIZATION_EXCEEDED" and details["reason_code"] in MARGIN_CODES
    assert details["reason_codes"] == ["MARGIN_UTILIZATION_EXCEEDED"]  # 8252 > 50% of 10,000
    assert details["required_margin_account_ccy"] == "8252.00" and details["account_equity"] == "10000"

    with pytest.raises(PolicyDenied) as insufficient:
        adapter.check_margin(order, cfd, quote, clock=CLOCK, account_equity=D("5000"))
    assert insufficient.value.details["reason_codes"] == ["MARGIN_UTILIZATION_EXCEEDED", "INSUFFICIENT_AVAILABLE_MARGIN"]

    with pytest.raises(PolicyDenied) as executed:
        adapter.execute_paper_order(order, cfd, quote, clock=CLOCK, account_equity=D("10000"))
    assert executed.value.details["reason_code"] == "MARGIN_UTILIZATION_EXCEEDED"
    assert executed.value.code == "POLICY_DENIED"

    # The same stake as a spread bet needs a tenth of the margin and is accepted.
    bet = ftse_bet()
    accepted = adapter.execute_paper_order(deal(bet, "2"), bet, make_quote(bet, "8250", "8252"), clock=CLOCK,
                                           account_equity=D("10000"))
    assert accepted[-1].exec_type == "FILL"


def test_unsupported_and_invalid_inputs(adapter):
    cfd = ftse_cfd()
    quote = make_quote(cfd, "8250", "8252")
    with pytest.raises(CapabilityUnsupported, match="LIMIT"):
        adapter.execute_paper_order(deal(cfd, "2", order_type=OrderType.LIMIT, limit_price="8000"), cfd, quote,
                                    clock=CLOCK)
    with pytest.raises(CapabilityUnsupported, match="partial"):
        adapter.execute_paper_order(deal(cfd, "2"), cfd, quote, clock=CLOCK, fill_schedule=[D("1"), D("1")])
    equity = make_instrument(venue_ids={"ig": CFD_EPIC})
    with pytest.raises(CapabilityUnsupported):
        adapter.execute_paper_order(deal(equity, "2"), equity, make_quote(equity, "70", "71"), clock=CLOCK)
    with pytest.raises(CapabilityUnsupported, match="catalogue"):
        adapter.exposure(ftse_cfd(venue_ids={"ig": "IX.D.NOPE.CFD.IP"}), quote, side=Side.BUY, size=D("1"),
                         clock=CLOCK)
    with pytest.raises(ValidationFailure, match="SPREAD_BET"):
        adapter.exposure(ftse_cfd(venue_ids={"ig": BET_EPIC}), quote, side=Side.BUY, size=D("1"), clock=CLOCK)
    with pytest.raises(ValidationFailure, match="multiplier"):
        adapter.exposure(ftse_cfd(multiplier=D("1")), quote, side=Side.BUY, size=D("1"), clock=CLOCK)
    with pytest.raises(ValidationFailure, match="SIZE_BELOW_MINIMUM"):
        adapter.execute_paper_order(deal(cfd, "0.3"), cfd, quote, clock=CLOCK)
    with pytest.raises(ValidationFailure):
        adapter.exposure(cfd, quote, side=Side.BUY, size=2.0, clock=CLOCK)  # floats are rejected
    stale = make_quote(cfd, "8250", "8252", as_of=CLOCK - timedelta(minutes=10))
    with pytest.raises(StaleData):
        adapter.execute_paper_order(deal(cfd, "2"), cfd, stale, clock=CLOCK)

    dax = ftse_cfd(instrument_id="CFD-DAX-IG", venue_ids={"ig": "IX.D.DAX.CFD.IP"}, quote_unit="EUR",
                   settlement_currency="EUR", multiplier=D("25"))
    dax_quote = make_quote(dax, "19410", "19412")
    with pytest.raises(MissingFX):
        adapter.exposure(dax, dax_quote, side=Side.BUY, size=D("1"), clock=CLOCK)
    priced = adapter.exposure(dax, dax_quote, side=Side.BUY, size=D("1"), clock=CLOCK,
                              fx_rates_to_gbp={"EUR": D("0.85")})
    assert priced["notional_account_ccy"] == D("1") * D("25") * D("19412") * D("0.85") == D("412505.00")
    with pytest.raises(PolicyDenied) as closed:  # the sibling catalogue marks this market CLOSED
        adapter.execute_paper_order(deal(dax, "0.5"), dax, dax_quote, clock=CLOCK, fx_rates_to_gbp={"EUR": D("0.85")})
    assert "MARKET_NOT_TRADEABLE" in closed.value.details["reason_codes"]


def test_determinism_and_self_check(adapter):
    cfd = ftse_cfd()
    quote = make_quote(cfd, "8250", "8252")
    order = deal(cfd, "2")
    assert canonical_hash(adapter.execute_paper_order(order, cfd, quote, clock=CLOCK)) == canonical_hash(
        adapter.execute_paper_order(order, cfd, quote, clock=CLOCK)
    )
    assert canonical_hash(adapter.exposure(cfd, quote, side=Side.BUY, size=D("2"), clock=CLOCK)) == canonical_hash(
        adapter.exposure(cfd, quote, side=Side.BUY, size=D("2"), clock=CLOCK)
    )
    evidence = adapter.self_check()
    assert evidence.status == IntegrationStatus.FIXTURE_VERIFIED
    assert evidence.output_sha256 == adapter.self_check().output_sha256
    assert evidence.summary["cfd"]["notional_gbp"] == "165020.00"  # 2 x 10 x fixture offer 8251
    assert evidence.summary["spread_bet"]["notional_gbp"] == "16502.00"
    assert evidence.summary["margin_breach"]["reason_code"] == "MARGIN_UTILIZATION_EXCEEDED"
