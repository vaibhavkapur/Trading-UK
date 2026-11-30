"""Contract tests for project 24: global multi-currency portfolio engine.

Required proof: fills, cash, fees and FX valuation tie out.

Every expected amount below is computed here with plain ``Decimal`` arithmetic
(or stated as a literal), independently of the adapter and of the sibling:
GBX->GBP is /100, fees are expensed, lots are FIFO, and an FX translation uses
the inverse/product of the quoted mids rounded to 10 decimal places and then
ROUND_HALF_EVEN to pennies (the sibling's documented conventions).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal

import pytest

from tests.helpers import CLOCK, make_instrument, make_quote
from uk_trading.domain.errors import (
    CapabilityUnsupported,
    Conflict,
    MissingFX,
    ReconciliationRequired,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash
from uk_trading.domain.models import (
    AssetClass,
    DataQuality,
    Fill,
    FXRate,
    Instrument,
    IntegrationStatus,
    JournalEntry,
    PortfolioSnapshot,
    Posting,
    Quote,
    Side,
)
from uk_trading.integrations.portfolio.ledger import PortfolioLedgerAdapter

pytestmark = pytest.mark.sibling

D = Decimal
CENT = D("0.01")
RATE_DP = D("0.0000000001")
SEED_TIME = CLOCK - timedelta(hours=1, minutes=30)

AZN = make_instrument(instrument_id="EQ.AZN.XLON", symbol="AZN", name="AstraZeneca PLC (synthetic)", tick_size=D(2))
AAPL = make_instrument(
    instrument_id="EQ.AAPL.XNAS",
    symbol="AAPL",
    name="Apple Inc. (synthetic)",
    venue_ids={"XNAS": "AAPL"},
    quote_unit="USD",
    settlement_currency="USD",
    tick_size=D("0.01"),
)
GILT = make_instrument(
    instrument_id="GILT.UKT-4.5-2036",
    symbol="UKT 4.500% 07/09/2036",
    name="UK Treasury 4.5% 2036 (synthetic)",
    asset_class=AssetClass.GILT,
    venue_ids={"gilts": "UKT_4.5_2036"},
    quote_unit="GBP",
    tick_size=D("0.01"),
    multiplier=D("0.01"),
)
GBPUSD = make_instrument(
    instrument_id="FX.GBPUSD",
    symbol="GBP/USD",
    name="Sterling / US dollar spot",
    asset_class=AssetClass.FX,
    venue_ids={"oanda": "GBP_USD"},
    quote_unit="USD",
    settlement_currency="USD",
    tick_size=D("0.00001"),
)
INSTRUMENTS = {i.instrument_id: i for i in (AZN, AAPL, GILT, GBPUSD)}


def q2(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_EVEN)


def make_fill(
    fill_id: str,
    instrument: Instrument,
    side: Side,
    quantity: str,
    price: str,
    gross: str,
    fee: str,
    *,
    fee_currency: str = "",
    at: datetime = CLOCK,
) -> Fill:
    return Fill(
        fill_id=fill_id,
        exec_id=f"X-{fill_id}",
        order_id=f"O-{fill_id}",
        instrument_id=instrument.instrument_id,
        side=side,
        quantity=D(quantity),
        price=D(price),
        quote_unit=instrument.quote_unit,
        gross_amount=D(gross),
        fee_amount=D(fee),
        fee_currency=fee_currency or instrument.settlement_currency,
        settlement_currency=instrument.settlement_currency,
        executed_at=at,
        venue_id="SIM",
        broker_id="PAPER",
    )


def fx(base: str, quote: str, mid: str, *, at: datetime = CLOCK) -> FXRate:
    return FXRate(base=base, quote=quote, mid=D(mid), timestamp=at, source_id="test-fixture")


def by_account(entry: JournalEntry) -> dict:
    out: dict = {}
    for posting in entry.postings:
        key = (posting.account, posting.currency)
        out[key] = out.get(key, D(0)) + posting.amount
    return out


@pytest.fixture(scope="module")
def adapter(settings) -> PortfolioLedgerAdapter:
    return PortfolioLedgerAdapter(settings)


def snapshot(adapter, entries, quotes, fx_rates, *, as_of=CLOCK, snapshot_id="SNAP-1", **kwargs) -> PortfolioSnapshot:
    return adapter.build_snapshot(
        entries,
        INSTRUMENTS,
        quotes,
        fx_rates,
        portfolio_id="PF-TEST",
        account_id="ACC-TEST",
        as_of=as_of,
        snapshot_id=snapshot_id,
        market_snapshot_id="MS-TEST",
        **kwargs,
    )


AZN_BUY = make_fill("F-AZN-1", AZN, Side.BUY, "1000", "10412", "104120.00", "12.50")


# --------------------------------------------------------------------------
# Fills -> postings
# --------------------------------------------------------------------------


def test_buy_fill_posts_cost_cash_and_expensed_fee(adapter):
    # 1,000 shares at 10,412 GBX: independent arithmetic, pence -> pounds.
    gross = D(1000) * D(10412) / D(100)
    assert gross == D("104120.00")

    entry = adapter.fill_to_journal(AZN_BUY, AZN, entry_id="je-1")

    assert entry.entry_id == "je-1"
    assert entry.posting_id == "fill:F-AZN-1"
    assert entry.fill_ref == "F-AZN-1"
    assert entry.effective_time == CLOCK
    assert by_account(entry) == {
        ("ASSET:POSITION_COST:EQ.AZN.XLON:GBP", "GBP"): D("104120.00"),
        ("EXPENSE:FEE:GBP", "GBP"): D("12.50"),
        ("ASSET:CASH:GBP", "GBP"): -(gross + D("12.50")),
    }
    assert by_account(entry)[("ASSET:CASH:GBP", "GBP")] == D("-104132.50")
    # fees are expensed, not capitalised: cost basis is the gross consideration only
    assert entry.valuation["fee_treatment"] == "EXPENSED"
    assert entry.valuation["cost_basis_method"] == "FIFO"
    assert entry.valuation["engine"] == "portfolio_engine"
    assert sum(p.amount for p in entry.postings) == 0


def test_snapshot_ties_out_cash_position_fees_and_nav(adapter):
    entries = adapter.opening_entries({"cash": [{"currency": "GBP", "amount": "10000000.00"}]}, effective_time=SEED_TIME)
    entries.append(adapter.fill_to_journal(AZN_BUY, AZN, entry_id="je-1", prior_entries=entries))
    quotes = {AZN.instrument_id: make_quote(AZN, "10400", "10420")}  # mid 10,410 GBX

    snap = snapshot(adapter, entries, quotes, [])

    cash = {c.currency: c for c in snap.cash}
    assert set(cash) == {"GBP"}
    assert cash["GBP"].amount == D("10000000.00") - D("104120.00") - D("12.50") == D("9895867.50")
    assert cash["GBP"].amount_base == D("9895867.50")

    (position,) = snap.positions
    assert position.instrument_id == "EQ.AZN.XLON"
    assert position.asset_class == AssetClass.EQUITY
    assert position.quantity == D(1000)
    assert position.cost_basis == D("104120.00")
    assert position.average_cost == D("104.12")
    assert position.market_price == D(10410) and position.quote_unit == "GBX"
    market_value = D(1000) * D(10410) / D(100)
    assert position.market_value_native == market_value == D("104100.00")
    assert position.market_value_base == D("104100.00")
    assert position.unrealised_pnl_base == D("-20.00")
    assert position.exposure_base == D("104100.00")
    assert position.valuation_status == DataQuality.OK

    assert snap.nav_base == D("9895867.50") + D("104100.00") == D("9999967.50")
    assert snap.fees_base == D("12.50")
    assert snap.realised_pnl_base == 0
    assert snap.complete and snap.missing_inputs == []
    assert snap.base_currency == "GBP"
    assert snap.journal_entries == 2
    assert "FIFO" in snap.valuation_policy and "expensed" in snap.valuation_policy

    assert adapter.trial_balance(entries) == {"GBP": D(0)}
    balances = adapter.account_balances(entries)
    assert balances["EQUITY:CAPITAL:GBP"] == {"GBP": D("-10000000.00")}
    assert balances["ASSET:CASH:GBP"] == {"GBP": D("9895867.50")}


def test_sell_uses_fifo_lots_and_books_realised_pnl(adapter):
    entries = adapter.opening_entries({"cash": [{"currency": "GBP", "amount": "1000000.00"}]}, effective_time=SEED_TIME)
    buy_2 = make_fill("F-AZN-2", AZN, Side.BUY, "500", "10600", "53000.00", "6.00", at=CLOCK + timedelta(minutes=1))
    sell = make_fill("F-AZN-3", AZN, Side.SELL, "1200", "10800", "129600.00", "15.00", at=CLOCK + timedelta(minutes=2))
    entries.append(adapter.fill_to_journal(AZN_BUY, AZN, entry_id="je-1", prior_entries=entries))
    entries.append(adapter.fill_to_journal(buy_2, AZN, entry_id="je-2", prior_entries=entries))

    # FIFO by hand: all 1,000 of lot 1 (104,120.00) then 200 of the 500 in lot 2 (53,000 x 200/500).
    cost_consumed = D("104120.00") + D("53000.00") * D(200) / D(500)
    assert cost_consumed == D("125320.00")
    realised = D("129600.00") - cost_consumed
    assert realised == D("4280.00")

    entry = adapter.fill_to_journal(sell, AZN, entry_id="je-3", prior_entries=entries)
    assert by_account(entry) == {
        ("ASSET:CASH:GBP", "GBP"): D("129585.00"),  # proceeds net of the 15.00 fee
        ("EXPENSE:FEE:GBP", "GBP"): D("15.00"),
        ("ASSET:POSITION_COST:EQ.AZN.XLON:GBP", "GBP"): -cost_consumed,
        ("INCOME:REALISED_PNL:GBP", "GBP"): -realised,
    }
    assert entry.valuation["cost_consumed"] == "125320.00"
    assert entry.valuation["realised_pnl"] == "4280.00"
    entries.append(entry)

    as_of = CLOCK + timedelta(minutes=5)
    quotes = {AZN.instrument_id: make_quote(AZN, "10790", "10810", as_of=as_of)}
    snap = snapshot(adapter, entries, quotes, [], as_of=as_of)
    (position,) = snap.positions
    assert position.quantity == D(300)
    assert position.cost_basis == D("53000.00") - D("21200.00") == D("31800.00")
    assert position.average_cost == D(106)
    assert snap.realised_pnl_base == D("4280.00")
    assert snap.fees_base == D("12.50") + D("6.00") + D("15.00")
    cash = D("1000000.00") - D("104132.50") - D("53006.00") + D("129585.00")
    assert snap.cash[0].amount == cash == D("972446.50")
    assert snap.nav_base == cash + D(300) * D(10800) / D(100)
    assert adapter.trial_balance(entries) == {"GBP": D(0)}

    with pytest.raises(ValidationFailure):
        adapter.fill_to_journal(sell, AZN, entry_id="je-x")  # a sell cannot be costed without the journal
    oversell = make_fill("F-AZN-4", AZN, Side.SELL, "301", "10800", "32508.00", "0", at=as_of)
    with pytest.raises(CapabilityUnsupported):
        adapter.fill_to_journal(oversell, AZN, entry_id="je-4", prior_entries=entries)  # would go short


def test_fx_fill_books_both_currencies_through_the_fx_bridge(adapter):
    gross = D(100000) * D("1.2650")
    assert gross == D("126500.00")
    fill = make_fill("F-FX-1", GBPUSD, Side.BUY, "100000", "1.2650", "126500.00", "5.00")

    entry = adapter.fill_to_journal(fill, GBPUSD, entry_id="je-fx")

    assert by_account(entry) == {
        ("CLEARING:FX_BRIDGE:USD", "USD"): D("126500.00"),
        ("ASSET:CASH:USD", "USD"): D("-126505.00"),
        ("EXPENSE:FEE:USD", "USD"): D("5.00"),
        ("ASSET:CASH:GBP", "GBP"): D("100000.00"),
        ("CLEARING:FX_BRIDGE:GBP", "GBP"): D("-100000.00"),
    }
    for currency in ("GBP", "USD"):
        assert sum(p.amount for p in entry.postings if p.currency == currency) == 0


def test_fee_in_another_currency_is_balanced_per_currency(adapter):
    fill = make_fill("F-AAPL-9", AAPL, Side.BUY, "200", "189.50", "37900.00", "0.80", fee_currency="GBP")
    entry = adapter.fill_to_journal(fill, AAPL, entry_id="je-9")
    assert by_account(entry) == {
        ("ASSET:POSITION_COST:EQ.AAPL.XNAS:USD", "USD"): D("37900.00"),
        ("ASSET:CASH:USD", "USD"): D("-37900.00"),
        ("EXPENSE:FEE:GBP", "GBP"): D("0.80"),
        ("ASSET:CASH:GBP", "GBP"): D("-0.80"),
    }


# --------------------------------------------------------------------------
# FX valuation
# --------------------------------------------------------------------------


def usd_book(adapter) -> list:
    entries = adapter.opening_entries(
        {"cash": [{"currency": "GBP", "amount": "1000000.00"}, {"currency": "USD", "amount": "50000.00"}]},
        effective_time=SEED_TIME,
    )
    entries.append(adapter.fill_to_journal(AZN_BUY, AZN, entry_id="je-1", prior_entries=entries))
    buy = make_fill("F-AAPL-1", AAPL, Side.BUY, "200", "189.50", "37900.00", "1.00")
    entries.append(adapter.fill_to_journal(buy, AAPL, entry_id="je-2", prior_entries=entries))
    return entries


USD_QUOTES = {
    AZN.instrument_id: make_quote(AZN, "10400", "10420"),
    AAPL.instrument_id: make_quote(AAPL, "190.00", "190.20"),  # mid 190.10 USD
}


def test_usd_position_values_to_gbp_with_supplied_rate(adapter):
    entries = usd_book(adapter)
    snap = snapshot(adapter, entries, USD_QUOTES, [fx("GBP", "USD", "1.2650")])

    # GBP/USD 1.2650 means 1 USD = 1/1.2650 GBP, carried at 10dp.
    usd_gbp = (D(1) / D("1.2650")).quantize(RATE_DP, rounding=ROUND_HALF_EVEN)
    assert usd_gbp == D("0.7905138340")
    usd_cash = D("50000.00") - D("37900.00") - D("1.00")
    native = D(200) * D("190.10")
    gbp_cash = D("1000000.00") - D("104132.50")

    positions = {p.instrument_id: p for p in snap.positions}
    aapl = positions["EQ.AAPL.XNAS"]
    assert aapl.settlement_currency == "USD" and aapl.quote_unit == "USD"
    assert aapl.market_value_native == native == D("38020.00")
    assert aapl.market_value_base == q2(native * usd_gbp) == D("30055.34")
    assert aapl.unrealised_pnl_base == q2((native - D("37900.00")) * usd_gbp) == D("94.86")
    assert aapl.cost_basis == D("37900.00") and aapl.average_cost == D("189.5")

    cash = {c.currency: c for c in snap.cash}
    assert cash["USD"].amount == usd_cash == D("12099.00")
    assert cash["USD"].amount_base == q2(usd_cash * usd_gbp) == D("9564.43")
    assert cash["GBP"].amount == cash["GBP"].amount_base == gbp_cash

    # NAV adds up: it is the sum of the rounded components shown on the snapshot ...
    assert snap.nav_base == gbp_cash + D("104100.00") + D("9564.43") + D("30055.34") == D("1039587.27")
    assert snap.nav_base == sum(c.amount_base for c in snap.cash) + sum(p.market_value_base for p in snap.positions)
    # ... which is within a penny of translating the unrounded total once (the sibling's own NAV convention)
    assert abs(snap.nav_base - q2(gbp_cash + D("104100.00") + (usd_cash + native) * usd_gbp)) <= D("0.01")
    assert snap.fees_base == D("12.50") + q2(D("1.00") * usd_gbp)
    assert snap.complete and snap.missing_inputs == []
    assert any(ref.startswith("USD/GBP=0.7905138340") for ref in snap.fx_refs)
    assert adapter.trial_balance(entries) == {"GBP": D(0), "USD": D(0)}


def test_missing_fx_is_never_zero(adapter):
    entries = usd_book(adapter)
    snap = snapshot(adapter, entries, USD_QUOTES, [])

    assert snap.complete is False
    assert snap.nav_base is None
    assert snap.missing_inputs == ["fx:USD/GBP"]
    positions = {p.instrument_id: p for p in snap.positions}
    aapl = positions["EQ.AAPL.XNAS"]
    assert aapl.valuation_status == DataQuality.MISSING
    assert aapl.market_value_base is None and aapl.unrealised_pnl_base is None and aapl.exposure_base is None
    assert aapl.quantity == D(200) and aapl.cost_basis == D("37900.00")  # ledger facts survive
    cash = {c.currency: c for c in snap.cash}
    assert cash["USD"].amount == D("12099.00") and cash["USD"].amount_base is None
    # everything that can be valued still is
    assert positions["EQ.AZN.XLON"].market_value_base == D("104100.00")
    assert positions["EQ.AZN.XLON"].valuation_status == DataQuality.OK
    assert cash["GBP"].amount_base == D("895867.50")

    stale = snapshot(adapter, entries, USD_QUOTES, [fx("GBP", "USD", "1.2650", at=CLOCK - timedelta(days=4))])
    assert stale.missing_inputs == ["fx_stale:USD/GBP"] and stale.nav_base is None


def test_missing_price_is_never_zero(adapter):
    entries = usd_book(adapter)
    quotes = {AZN.instrument_id: USD_QUOTES[AZN.instrument_id]}
    snap = snapshot(adapter, entries, quotes, [fx("GBP", "USD", "1.2650")])

    assert snap.complete is False and snap.nav_base is None
    assert snap.missing_inputs == ["price:EQ.AAPL.XNAS"]
    aapl = {p.instrument_id: p for p in snap.positions}["EQ.AAPL.XNAS"]
    assert aapl.valuation_status == DataQuality.MISSING
    assert aapl.market_price is None and aapl.market_value_native is None and aapl.market_value_base is None
    assert {c.currency: c.amount_base for c in snap.cash}["USD"] == D("9564.43")


def test_convert_direct_inverse_and_triangulated(adapter):
    rates = [fx("GBP", "USD", "1.2650"), fx("EUR", "GBP", "0.8600")]

    assert adapter.convert(D("1000.00"), "GBP", "USD", rates) == D("1265.00")
    assert adapter.convert(D("1265.00"), "USD", "GBP", rates) == q2(D("1265.00") * D("0.7905138340"))
    # EUR -> GBP -> USD: 0.8600 x 1.2650 = 1.08790
    assert adapter.convert(D("1000.00"), "EUR", "USD", rates) == D("1087.90")
    usd_eur = (D(1) / (D("0.8600") * D("1.2650"))).quantize(RATE_DP, rounding=ROUND_HALF_EVEN)
    assert adapter.convert(D("1000.00"), "USD", "EUR", rates) == q2(D(1000) * usd_eur) == D("919.20")
    assert adapter.convert(D("12.34"), "GBP", "GBP", rates) == D("12.34")
    assert adapter.convert(D("1000.00"), "EUR", "USD", rates, exact=True) == D("1087.9000000000000")

    with pytest.raises(MissingFX) as excinfo:
        adapter.convert(D("1000"), "JPY", "GBP", rates)
    assert excinfo.value.code == "MISSING_FX"
    with pytest.raises(MissingFX):
        adapter.convert(D("1000"), "USD", "GBP", [])
    with pytest.raises(ValidationFailure):
        adapter.convert(1000.0, "USD", "GBP", rates)  # floats never enter the ledger


# --------------------------------------------------------------------------
# Unsupported / invalid
# --------------------------------------------------------------------------


def test_asset_classes_the_ledger_cannot_represent_are_rejected(adapter):
    gilt_fill = make_fill("F-GILT-1", GILT, Side.BUY, "100000", "99.21", "99210.00", "0")
    with pytest.raises(CapabilityUnsupported) as excinfo:
        adapter.fill_to_journal(gilt_fill, GILT, entry_id="je-g")
    assert excinfo.value.code == "CAPABILITY_UNSUPPORTED"
    assert "accrued interest" in excinfo.value.message

    for asset_class in (AssetClass.OPTION, AssetClass.METAL_FORWARD, AssetClass.CFD, AssetClass.SPREAD_BET):
        derivative = make_instrument(instrument_id=f"X.{asset_class.value}", asset_class=asset_class, quote_unit="GBP")
        fill = make_fill("F-D-1", derivative, Side.BUY, "1", "100", "100.00", "0")
        with pytest.raises(CapabilityUnsupported):
            adapter.fill_to_journal(fill, derivative, entry_id="je-d")

    seed = {"positions": [{"instrument_id": GILT.instrument_id, "quantity": "100000", "cost_basis": "99210.00", "settlement_currency": "GBP"}]}
    with pytest.raises(CapabilityUnsupported):
        adapter.opening_entries(seed, effective_time=SEED_TIME, instruments=INSTRUMENTS)


def test_inconsistent_or_sub_penny_fills_are_rejected(adapter):
    wrong_gross = make_fill("F-BAD-1", AZN, Side.BUY, "1000", "10412", "104000.00", "12.50")
    with pytest.raises(ValidationFailure):
        adapter.fill_to_journal(wrong_gross, AZN, entry_id="je-b1")
    sub_penny = make_fill("F-BAD-2", AZN, Side.BUY, "1000", "10412", "104120.00", "12.505")
    with pytest.raises(ValidationFailure):
        adapter.fill_to_journal(sub_penny, AZN, entry_id="je-b2")
    with pytest.raises(ValidationFailure):
        adapter.fill_to_journal(AZN_BUY, AAPL, entry_id="je-b3")  # wrong instrument
    with pytest.raises(ValidationFailure):
        adapter.opening_entries({"cash": [{"currency": "GBP", "amount": "-1.00"}]}, effective_time=SEED_TIME)


def test_tampered_or_foreign_journal_is_not_valued(adapter):
    entries = adapter.opening_entries({"cash": [{"currency": "GBP", "amount": "10000000.00"}]}, effective_time=SEED_TIME)
    good = adapter.fill_to_journal(AZN_BUY, AZN, entry_id="je-1", prior_entries=entries)
    quotes = {AZN.instrument_id: make_quote(AZN, "10400", "10420")}

    # still balanced, but no longer what the ledger rules derive from the fill
    tampered = good.model_copy(
        update={
            "postings": [
                Posting(account="ASSET:POSITION_COST:EQ.AZN.XLON:GBP", currency="GBP", amount=D("104120.00")),
                Posting(account="ASSET:CASH:GBP", currency="GBP", amount=D("-104120.00")),
            ]
        }
    )
    with pytest.raises(ReconciliationRequired):
        snapshot(adapter, [*entries, tampered], quotes, [])

    foreign = JournalEntry(
        entry_id="je-manual",
        posting_id="manual:1",
        effective_time=CLOCK,
        description="hand-written entry",
        postings=[
            Posting(account="ASSET:CASH:GBP", currency="GBP", amount=D("5.00")),
            Posting(account="EQUITY:CAPITAL:GBP", currency="GBP", amount=D("-5.00")),
        ],
    )
    with pytest.raises(ValidationFailure):
        snapshot(adapter, [*entries, foreign], quotes, [])
    # the postings themselves are still a valid, balanced ledger
    assert adapter.trial_balance([*entries, good, foreign]) == {"GBP": D(0)}

    changed = good.model_copy(update={"entry_id": "je-1b", "description": "edited"})
    assert snapshot(adapter, [*entries, good, changed], quotes, []).journal_entries == 2  # same content: idempotent
    conflicting = adapter.fill_to_journal(
        make_fill("F-AZN-1", AZN, Side.BUY, "2000", "10412", "208240.00", "12.50"), AZN, entry_id="je-1c"
    )
    with pytest.raises(Conflict):
        snapshot(adapter, [*entries, good, conflicting], quotes, [])


# --------------------------------------------------------------------------
# Opening entries, reconciliation, determinism, registry
# --------------------------------------------------------------------------


def test_opening_entries_are_balanced_with_stable_idempotency_keys(adapter):
    seed = {
        "cash": [{"currency": "GBP", "amount": "979957.99"}, {"currency": "USD", "amount": "650000.00"}],
        "positions": [
            {"instrument_id": "EQ.AZN.XLON", "quantity": "12000", "cost_basis": "1200000.00", "settlement_currency": "GBP"},
            {"instrument_id": "EQ.AAPL.XNAS", "quantity": "2500", "cost_basis": "550000.00", "settlement_currency": "USD"},
        ],
    }
    entries = adapter.opening_entries(seed, effective_time=SEED_TIME, instruments=INSTRUMENTS)

    assert [e.posting_id for e in entries] == [
        "opening:cash:GBP",
        "opening:cash:USD",
        "opening:EQ.AZN.XLON",
        "opening:EQ.AAPL.XNAS",
    ]
    assert all(e.effective_time == SEED_TIME for e in entries)
    assert by_account(entries[0]) == {
        ("ASSET:CASH:GBP", "GBP"): D("979957.99"),
        ("EQUITY:CAPITAL:GBP", "GBP"): D("-979957.99"),
    }
    # a position at cost: capital vs position cost, cash nets to zero inside the entry
    assert by_account(entries[2]) == {
        ("ASSET:POSITION_COST:EQ.AZN.XLON:GBP", "GBP"): D("1200000.00"),
        ("EQUITY:CAPITAL:GBP", "GBP"): D("-1200000.00"),
        ("ASSET:CASH:GBP", "GBP"): D(0),
    }
    assert adapter.trial_balance(entries) == {"GBP": D(0), "USD": D(0)}
    balances = adapter.account_balances(entries)
    assert balances["EQUITY:CAPITAL:GBP"]["GBP"] == -(D("979957.99") + D("1200000.00"))
    assert balances["EQUITY:CAPITAL:USD"]["USD"] == -(D("650000.00") + D("550000.00"))
    assert balances["ASSET:CASH:USD"]["USD"] == D("650000.00")

    snap = snapshot(adapter, entries, {}, [fx("GBP", "USD", "1.2500")])
    assert {p.instrument_id: (p.quantity, p.cost_basis, p.average_cost) for p in snap.positions} == {
        "EQ.AZN.XLON": (D(12000), D("1200000.00"), D(100)),
        "EQ.AAPL.XNAS": (D(2500), D("550000.00"), D(220)),
    }
    assert snap.missing_inputs == ["price:EQ.AAPL.XNAS", "price:EQ.AZN.XLON"]
    assert canonical_hash(entries) == canonical_hash(
        adapter.opening_entries(seed, effective_time=SEED_TIME, instruments=INSTRUMENTS)
    )


def test_flagship_seed_portfolio_opens_balanced(adapter, settings):
    path = settings.fixtures / "portfolios" / "PF-DEMO-001.json"
    if not path.is_file():
        pytest.skip("flagship seed portfolio fixture not present")
    seed = json.loads(path.read_text(encoding="utf-8"))
    entries = adapter.opening_entries(seed, effective_time=SEED_TIME)

    expected_capital: dict = {}
    for row in seed["cash"]:
        expected_capital[row["currency"]] = expected_capital.get(row["currency"], D(0)) + D(row["amount"])
    for row in seed["positions"]:
        ccy = row["settlement_currency"]
        expected_capital[ccy] = expected_capital.get(ccy, D(0)) + D(row["cost_basis"])

    assert len(entries) == len([r for r in seed["cash"] if D(r["amount"]) != 0]) + len(seed["positions"])
    assert all(value == 0 for value in adapter.trial_balance(entries).values())
    balances = adapter.account_balances(entries)
    for currency, capital in expected_capital.items():
        assert balances[f"EQUITY:CAPITAL:{currency}"][currency] == -capital
    for row in seed["cash"]:
        assert balances[f"ASSET:CASH:{row['currency']}"][row["currency"]] == D(row["amount"])


def test_flagship_golden_scenario_values_and_adds_up(adapter, settings):
    seed_path = settings.fixtures / "portfolios" / "PF-DEMO-001.json"
    instruments_path = settings.fixtures / "instruments" / "instruments.json"
    if not (seed_path.is_file() and instruments_path.is_file()):
        pytest.skip("flagship fixtures not present")
    seed = json.loads(seed_path.read_text(encoding="utf-8"))
    market_path = settings.fixtures / "market-data" / f"{seed['market_snapshot_id'].replace('MS-', '', 1)}.json"
    if not market_path.is_file():
        pytest.skip("flagship market snapshot not present")
    raw = json.loads(instruments_path.read_text(encoding="utf-8"))
    instruments = {
        row["instrument_id"]: Instrument(provenance=raw["provenance"], **row) for row in raw["instruments"]
    }
    market = json.loads(market_path.read_text(encoding="utf-8"))
    quotes = {row["instrument_id"]: Quote(**row) for row in market["quotes"]}
    rates = [FXRate(**row) for row in market["fx_rates"]]
    seeded = datetime.fromisoformat(seed["seed_effective_time"].replace("Z", "+00:00"))
    as_of = datetime.fromisoformat(market["scenario_clock"].replace("Z", "+00:00"))

    entries = adapter.opening_entries(seed, effective_time=seeded, instruments=instruments)
    snap = adapter.build_snapshot(
        entries, instruments, quotes, rates, portfolio_id=seed["portfolio_id"], account_id=seed["account_id"],
        as_of=as_of, snapshot_id="SNAP-GOLDEN", market_snapshot_id=market["snapshot_id"],
    )
    assert snap.complete and snap.missing_inputs == []
    assert len(snap.positions) == len(seed["positions"])
    assert snap.nav_base == sum(c.amount_base for c in snap.cash) + sum(p.market_value_base for p in snap.positions)
    # independent valuation: quantity x mid (pence -> pounds), translated with the supplied mids
    to_gbp = {"GBP": D(1)}
    for rate in rates:
        if rate.quote == "GBP":
            to_gbp[rate.base] = rate.mid.quantize(RATE_DP, rounding=ROUND_HALF_EVEN)
        elif rate.base == "GBP":
            to_gbp[rate.quote] = (D(1) / rate.mid).quantize(RATE_DP, rounding=ROUND_HALF_EVEN)
    held = {p.instrument_id: p for p in snap.positions}
    for row in seed["positions"]:
        instrument = instruments[row["instrument_id"]]
        quote = quotes[row["instrument_id"]]
        mid = (quote.bid + quote.ask) / 2
        native = q2(D(row["quantity"]) * (mid / 100 if instrument.quote_unit == "GBX" else mid))
        position = held[row["instrument_id"]]
        assert position.market_value_native == native
        assert position.market_value_base == q2(native * to_gbp[instrument.settlement_currency])
        assert position.cost_basis == D(row["cost_basis"])
    statement = {
        "cash": {row["currency"]: row["amount"] for row in seed["cash"]},
        "positions": {row["instrument_id"]: row["quantity"] for row in seed["positions"]},
    }
    assert adapter.reconcile(entries, statement)["passed"] is True


def test_reconcile_lists_breaks_against_an_independent_statement(adapter):
    entries = usd_book(adapter)
    statement = {
        "source": "PAPER-BROKER-STATEMENT",
        "cash": {"GBP": "895867.50", "USD": "12099.00"},
        "positions": {"EQ.AZN.XLON": "1000", "EQ.AAPL.XNAS": "200"},
    }
    clean = adapter.reconcile(entries, statement)
    assert clean["passed"] is True and clean["breaks"] == []
    assert clean["ledger_cash"] == {"GBP": D("895867.50"), "USD": D("12099.00")}
    assert clean["ledger_positions"] == {"EQ.AAPL.XNAS": D(200), "EQ.AZN.XLON": D(1000)}
    assert clean["trial_balance_balanced"] and clean["lot_cost_ties_to_ledger"]
    assert clean["sibling_controls"] is None  # no market data supplied

    # the sibling's NAV bridge translates the 08:00 USD funding at the rate of that time
    history = [fx("GBP", "USD", "1.2600", at=SEED_TIME), fx("GBP", "USD", "1.2650")]
    with pytest.raises(MissingFX):
        adapter.reconcile(
            entries, statement, instruments=INSTRUMENTS, quotes=USD_QUOTES, fx_rates=history[1:], as_of=CLOCK
        )
    full = adapter.reconcile(entries, statement, instruments=INSTRUMENTS, quotes=USD_QUOTES, fx_rates=history, as_of=CLOCK)
    assert full["passed"] is True
    assert {c["check_name"]: c["passed"] for c in full["sibling_controls"]} == {
        "double_entry_trial_balance": True,
        "lot_to_ledger_cost_basis_tie_out": True,
        "nav_change_attribution_bridge": True,
        "deterministic_idempotent_replay": True,
        "external_custodian_tie_out": True,
    }

    off = dict(statement, cash={"GBP": "895767.50", "USD": "12099.00"}, positions={"EQ.AZN.XLON": "1000"})
    broken = adapter.reconcile(entries, off, instruments=INSTRUMENTS, quotes=USD_QUOTES, fx_rates=history, as_of=CLOCK)
    assert broken["passed"] is False
    assert broken["breaks"] == [
        {"kind": "CASH", "key": "GBP", "ledger": D("895867.50"), "expected": D("895767.50"), "difference": D("100.00")},
        {"kind": "POSITION", "key": "EQ.AAPL.XNAS", "ledger": D(200), "expected": D(0), "difference": D(200)},
    ]
    custody = [c for c in broken["sibling_controls"] if c["check_name"] == "external_custodian_tie_out"]
    assert custody[0]["passed"] is False


def test_replay_is_deterministic_and_duplicate_entries_are_idempotent(adapter):
    entries = usd_book(adapter)
    rates = [fx("GBP", "USD", "1.2650")]
    first = snapshot(adapter, entries, USD_QUOTES, rates)
    second = snapshot(adapter, list(entries), USD_QUOTES, rates)
    doubled = snapshot(adapter, entries + entries, USD_QUOTES, rates)
    shuffled = snapshot(adapter, list(reversed(entries)), USD_QUOTES, rates)

    assert first.canonical_hash() == second.canonical_hash() == doubled.canonical_hash()
    assert shuffled.nav_base == first.nav_base and shuffled.journal_entries == first.journal_entries
    assert canonical_hash(usd_book(adapter)) == canonical_hash(entries)
    assert adapter.trial_balance(entries + entries) == adapter.trial_balance(entries)

    # as-of valuation ignores later entries
    earlier = snapshot(adapter, entries, {}, [], as_of=SEED_TIME)
    assert earlier.journal_entries == 2 and earlier.positions == []
    assert {c.currency: c.amount for c in earlier.cash} == {"GBP": D("1000000.00"), "USD": D("50000.00")}

    reserved = snapshot(adapter, entries, USD_QUOTES, rates, reserved_cash={"GBP": D("2500.00")}, pending_exposure_base=D("750"))
    assert {c.currency: c.reserved for c in reserved.cash} == {"GBP": D("2500.00"), "USD": D(0)}
    assert reserved.pending_exposure_base == D(750) and reserved.nav_base == first.nav_base


def test_registry_resolves_adapter_and_self_check_is_deterministic(registry):
    adapter = registry.get(24)
    assert isinstance(adapter, PortfolioLedgerAdapter)
    assert registry.by_capability("PortfolioLedgerAdapter") is adapter
    descriptor = adapter.describe()
    assert descriptor.status == IntegrationStatus.FIXTURE_VERIFIED
    assert "build_snapshot" in descriptor.operations and "fill_to_journal" in descriptor.operations
    assert any("gilts" in text for text in descriptor.limitations)

    evidence = adapter.self_check()
    assert evidence.project_number == 24
    assert evidence.proof == "fills, cash, fees and FX valuation tie out"
    assert evidence.summary["gbp_cash_after"] == "9895867.50"
    assert evidence.summary["trial_balance"] == {"GBP": "0.00", "USD": "0.00"}
    assert evidence.summary["missing_fx_snapshot"] == {"complete": False, "nav_base": None, "missing_inputs": ["fx:USD/GBP"]}
    # the sibling's own 5-day fixture replay still reproduces its documented NAV
    assert evidence.summary["sibling_fixture_replay"]["nav_base"] == "110030.59"
    assert any("PortfolioEngine.apply_event" in call for call in evidence.invoked)
    assert adapter.self_check().output_sha256 == evidence.output_sha256
