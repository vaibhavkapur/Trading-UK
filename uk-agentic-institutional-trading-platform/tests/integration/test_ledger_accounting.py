"""C16: double-entry ledger tie-out against independently computed expectations, plus conservation properties."""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from tests.support import ACCOUNT, PORTFOLIO, approved, execute, make_platform, orders_for
from uk_trading.config import load_settings
from uk_trading.domain.models import Fill, Side
from uk_trading.domain.money import notional_in_settlement, round_money
from uk_trading.integrations.base import CapabilityRegistry
from uk_trading.services.execution import SimulationProfile
from uk_trading.services.market_data import MarketDataService

pytestmark = pytest.mark.sibling
D = Decimal


@pytest.fixture(scope="module")
def world():
    cfg = load_settings(database_url="sqlite:///:unused:")
    market = MarketDataService(cfg)
    adapter = CapabilityRegistry.load(cfg).by_capability("PortfolioLedgerAdapter")
    seed = json.loads((cfg.fixtures / "portfolios" / "PF-DEMO-001.json").read_text())
    return cfg, market, adapter, seed


def test_c16_seed_portfolio_balances_and_values_to_the_generator_target(world):
    cfg, market, adapter, seed = world
    opening = adapter.opening_entries(seed, effective_time=cfg.scenario_clock - timedelta(hours=1, minutes=30),
                                      instruments=market.instruments)
    assert all(v == 0 for v in adapter.trial_balance(opening).values())
    snapshot = adapter.build_snapshot(opening, market.instruments, market.quotes(), market.fx_rates(),
                                      portfolio_id=PORTFOLIO, account_id=ACCOUNT, as_of=cfg.scenario_clock,
                                      snapshot_id="s", market_snapshot_id=market.snapshot.snapshot_id)
    # Independent valuation from the fixture files, in Decimal, without the sibling engine.
    usd_per_gbp = next(r.mid for r in market.fx_rates() if (r.base, r.quote) == ("GBP", "USD"))
    gbp_per_eur = next(r.mid for r in market.fx_rates() if (r.base, r.quote) == ("EUR", "GBP"))

    def to_gbp(amount: Decimal, currency: str) -> Decimal:
        return {"GBP": amount, "USD": amount / usd_per_gbp, "EUR": amount * gbp_per_eur}[currency]

    expected = D("0")
    for row in seed["cash"]:
        expected += round_money(to_gbp(D(row["amount"]), row["currency"]))
    for row in seed["positions"]:
        instrument = market.instrument(row["instrument_id"])
        native = notional_in_settlement(D(row["quantity"]), market.quote(row["instrument_id"]).mid,
                                        instrument.quote_unit, instrument.multiplier)
        expected += round_money(to_gbp(native, instrument.settlement_currency))
    assert snapshot.complete and abs(snapshot.nav_base - expected) <= D("0.01")
    assert snapshot.nav_base == D(seed["target_nav_gbp"]) == D("10000000.00")
    assert {c.currency: c.amount for c in snapshot.cash} == {r["currency"]: D(r["amount"]) for r in seed["cash"]}
    assert {x.instrument_id: x.quantity for x in snapshot.positions} == \
        {r["instrument_id"]: D(r["quantity"]) for r in seed["positions"]}


def test_c16_pipeline_fills_fees_cash_and_positions_reconcile(tmp_path):
    p = make_platform(tmp_path)
    try:
        seed = p.portfolio_fixture(PORTFOLIO)
        buy = approved(p, [{"instrument_id": "EQ.AZN.XLON", "side": "BUY", "quantity": "1200"}])
        p.execution.set_profile(SimulationProfile(fill_schedule=[D("500"), D("700")]))
        execute(p, *buy, key="buy")
        sell = approved(p, [{"instrument_id": "EQ.VOD.XLON", "side": "SELL", "quantity": "100000"}])
        p.execution.set_profile(SimulationProfile())
        execute(p, *sell, key="sell")
        with p.db.transaction() as conn:
            fills = p.oms.fills(conn)
            entries = p.ledger.entries(conn, PORTFOLIO)
            snapshot = p.ledger.snapshot(conn, portfolio_id=PORTFOLIO, account_id=ACCOUNT, market=p.market)
            balances = p.ledger.account_balances(conn, PORTFOLIO)
        assert len(fills) == 4 and orders_for(p, sell[0])[0].side == Side.SELL
        # Expected cash from first principles: opening cash - buys - fees + sells.
        gbp = D(next(r["amount"] for r in seed["cash"] if r["currency"] == "GBP"))
        fees = D("0")
        for fill in fills:
            assert fill.gross_amount == round_money(fill.quantity * fill.price / 100)       # GBX -> GBP
            gbp += fill.gross_amount if fill.side == Side.SELL else -fill.gross_amount
            gbp -= fill.fee_amount
            fees += fill.fee_amount
        cash = {c.currency: c.amount for c in snapshot.cash}
        positions = {x.instrument_id: x.quantity for x in snapshot.positions}
        assert cash["GBP"] == gbp
        assert cash["USD"] == D("650000.00") and cash["EUR"] == D("420000.00")              # untouched currencies
        assert positions["EQ.AZN.XLON"] == D("15200") and positions["EQ.VOD.XLON"] == D("1100000")
        assert snapshot.fees_base == fees
        assert balances["EXPENSE:FEE:GBP"]["GBP"] == fees
        # FIFO realised P&L on the VOD sale: proceeds - cost of the lots sold (opening cost 900,000 / 1,200,000 sh).
        sold = [f for f in fills if f.side == Side.SELL]
        proceeds = sum((f.gross_amount for f in sold), D("0"))
        cost = D("900000.00") / D("1200000") * D("100000")
        assert snapshot.realised_pnl_base == proceeds - cost
        with p.db.transaction() as conn:
            assert all(v == 0 for v in p.ledger.trial_balance(conn, PORTFOLIO).values())
            report = p.ledger.adapter.reconcile(entries, {"cash": cash, "positions": positions})
        assert report["passed"] is True and report["breaks"] == []
        wrong = p.ledger.adapter.reconcile(entries, {"cash": dict(cash, GBP=cash["GBP"] + D("0.01")),
                                                     "positions": positions})
        assert wrong["passed"] is False and wrong["breaks"][0]["key"] == "GBP"            # a 1p break is detected
    finally:
        p.close()


def test_c16_a_tampered_journal_is_rejected_rather_than_valued(world):
    from uk_trading.domain.errors import PlatformError

    cfg, market, adapter, seed = world
    opening = adapter.opening_entries(seed, effective_time=cfg.scenario_clock - timedelta(hours=1),
                                      instruments=market.instruments)
    body = opening[0].model_dump(mode="json")
    body["postings"][0]["amount"] = str(D(body["postings"][0]["amount"]) + 1000)
    body["postings"][1]["amount"] = str(D(body["postings"][1]["amount"]) - 1000)
    forged = type(opening[0]).model_validate(body)              # still balanced, but not what the engine derives
    with pytest.raises(PlatformError):
        adapter.build_snapshot([forged] + opening[1:], market.instruments, market.quotes(), market.fx_rates(),
                               portfolio_id=PORTFOLIO, account_id=ACCOUNT, as_of=cfg.scenario_clock,
                               snapshot_id="s", market_snapshot_id=market.snapshot.snapshot_id)


TRADES = st.lists(
    st.tuples(st.sampled_from(["EQ.AZN.XLON", "EQ.HSBA.XLON", "EQ.VOD.XLON", "EQ.BARC.XLON"]),
              st.sampled_from(["BUY", "SELL"]), st.integers(min_value=1, max_value=4000),
              st.integers(min_value=0, max_value=5000)),
    min_size=1, max_size=12)


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(trades=TRADES)
def test_c16_property_ledger_conserves_value_for_any_fill_sequence(world, trades):
    """For any sequence of fills: every entry balances per currency, cash moves by exactly the
    fills, and quantity is conserved. (Sells never exceed holdings: the ledger is long-only.)"""
    cfg, market, adapter, seed = world
    start = cfg.scenario_clock
    entries = adapter.opening_entries(seed, effective_time=start - timedelta(hours=1), instruments=market.instruments)
    cash = D(next(r["amount"] for r in seed["cash"] if r["currency"] == "GBP"))
    holdings = {r["instrument_id"]: D(r["quantity"]) for r in seed["positions"]}
    for index, (instrument_id, side, quantity, fee_pence) in enumerate(trades):
        instrument = market.instrument(instrument_id)
        qty = D(quantity)
        if side == "SELL" and qty > holdings[instrument_id]:
            side = "BUY"
        quote = market.quote(instrument_id)
        price = quote.ask if side == "BUY" else quote.bid
        gross = round_money(notional_in_settlement(qty, price, instrument.quote_unit, instrument.multiplier))
        fee = D(fee_pence) / 100
        fill = Fill(fill_id=f"fill-{index}", exec_id=f"exec-{index}", order_id=f"ord-{index}",
                    instrument_id=instrument_id, side=Side(side), quantity=qty, price=price,
                    quote_unit=instrument.quote_unit, gross_amount=gross, fee_amount=fee, fee_currency="GBP",
                    settlement_currency="GBP", executed_at=start + timedelta(seconds=index + 1),
                    venue_id="XLON", broker_id="ibkr")
        entry = adapter.fill_to_journal(fill, instrument, entry_id=f"je-{index}", prior_entries=entries)
        totals: dict = {}
        for posting in entry.postings:
            totals[posting.currency] = totals.get(posting.currency, D("0")) + posting.amount
        assert all(total == 0 for total in totals.values())
        entries.append(entry)
        cash += gross if side == "SELL" else -gross
        cash -= fee
        holdings[instrument_id] += qty if side == "BUY" else -qty
    assert all(v == 0 for v in adapter.trial_balance(entries).values())
    snapshot = adapter.build_snapshot(entries, market.instruments, market.quotes(), market.fx_rates(),
                                      portfolio_id=PORTFOLIO, account_id=ACCOUNT,
                                      as_of=start + timedelta(seconds=len(trades) + 2), snapshot_id="s",
                                      market_snapshot_id=market.snapshot.snapshot_id)
    assert next(c.amount for c in snapshot.cash if c.currency == "GBP") == cash
    for position in snapshot.positions:
        assert position.quantity == holdings[position.instrument_id]
    assert {x.instrument_id for x in snapshot.positions} == {k for k, v in holdings.items() if v != 0}
