"""Property-based ledger, lot, idempotency, and P&L attribution invariant tests.

Runs both:
1. A deterministic seeded 60-scenario randomized property test suite using Python stdlib
   (always active in zero-dependency CI/local runs).
2. Native Hypothesis `@given` property tests automatically enabled whenever `hypothesis` is installed.
"""

from __future__ import annotations

import random
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Dict, List

from portfolio_engine.config import EngineConfig
from portfolio_engine.engine import PortfolioEngine
from portfolio_engine.fx import FxRateGraph, FxRateQuote
from portfolio_engine.market_data import MarketPriceStore, PriceQuote
from portfolio_engine.models import (
    DepositEvent,
    DividendEvent,
    FeeEvent,
    FxConversionEvent,
    LedgerEvent,
    StockSplitEvent,
    TradeEvent,
    TradeSide,
    WithdrawalEvent,
)
from portfolio_engine.money import ZERO

try:
    from hypothesis import given, settings
    from hypothesis import strategies as st

    HAS_HYPOTHESIS = True
except ImportError:  # pragma: no cover - optional dependency
    HAS_HYPOTHESIS = False


INSTRUMENTS = {
    "UK1.L": "GBP",
    "US1": "USD",
    "EU1.DE": "EUR",
    "JP1.T": "JPY",
}


def _money_str(rng: random.Random, low: int, high: int, ccy: str) -> Decimal:
    if ccy == "JPY":
        return Decimal(str(rng.randint(low, high)))
    cents = rng.randint(low * 100, high * 100)
    return Decimal(cents) / Decimal("100")


def _run_random_portfolio_scenario(seed: int, cost_basis_method: str) -> None:
    """Generate a random multi-currency 3-day portfolio and assert all accounting invariants."""
    rng = random.Random(seed)
    base_day = datetime(2026, 2, 2, 9, 0, tzinfo=timezone.utc)

    # Generate FX rates (GBP/USD, GBP/EUR, EUR/JPY -> tests direct, inverse & 2-hop triangulation)
    fx_quotes: List[FxRateQuote] = []
    price_quotes: List[PriceQuote] = []

    usd_rate = Decimal(rng.randint(115, 135)) / Decimal("100")
    eur_rate = Decimal(rng.randint(110, 125)) / Decimal("100")
    eur_jpy_rate = Decimal(rng.randint(150, 175))

    prices_state: Dict[str, Decimal] = {
        "UK1.L": Decimal(rng.randint(50, 150)),
        "US1": Decimal(rng.randint(80, 220)),
        "EU1.DE": Decimal(rng.randint(60, 180)),
        "JP1.T": Decimal(rng.randint(1000, 5000)),
    }

    day_eods: List[datetime] = []
    for day_idx in range(3):
        open_ts = base_day + timedelta(days=day_idx)
        eod_ts = open_ts + timedelta(hours=8)
        day_eods.append(eod_ts)

        # Morning FX quotes for intraday events
        fx_quotes.extend([
            FxRateQuote("GBP", "USD", usd_rate, open_ts, source="PROP_FX"),
            FxRateQuote("GBP", "EUR", eur_rate, open_ts, source="PROP_FX"),
            FxRateQuote("EUR", "JPY", eur_jpy_rate, open_ts, source="PROP_FX"),
        ])

        # Perturb FX and prices for EOD
        usd_rate = max(Decimal("0.80"), usd_rate + Decimal(rng.randint(-4, 4)) / Decimal("100"))
        eur_rate = max(Decimal("0.80"), eur_rate + Decimal(rng.randint(-4, 4)) / Decimal("100"))
        eur_jpy_rate = max(Decimal("100"), eur_jpy_rate + Decimal(rng.randint(-5, 5)))

        fx_quotes.extend([
            FxRateQuote("GBP", "USD", usd_rate, eod_ts, source="PROP_FX"),
            FxRateQuote("GBP", "EUR", eur_rate, eod_ts, source="PROP_FX"),
            FxRateQuote("EUR", "JPY", eur_jpy_rate, eod_ts, source="PROP_FX"),
        ])

        for sym, ccy in INSTRUMENTS.items():
            bump = Decimal(rng.randint(-10, 12)) if ccy != "JPY" else Decimal(rng.randint(-200, 250))
            prices_state[sym] = max(Decimal("5"), prices_state[sym] + bump)
            price_quotes.append(PriceQuote(sym, ccy, prices_state[sym], eod_ts, source="PROP_PX"))

    cfg = EngineConfig(
        cost_basis_method=cost_basis_method,
        capitalize_trade_fees=bool(seed % 2 == 0),
        reconciliation_tolerance_gbp=Decimal("0.02"),
    )
    fx_graph = FxRateGraph(quotes=fx_quotes, max_staleness_hours=72)
    price_store = MarketPriceStore(quotes=price_quotes, max_staleness_hours=72)
    engine = PortfolioEngine(config=cfg, fx_graph=fx_graph, price_store=price_store)

    held: Dict[str, Decimal] = {sym: ZERO for sym in INSTRUMENTS}
    events: List[LedgerEvent] = []
    ev_counter = 0

    def next_id() -> str:
        nonlocal ev_counter
        ev_counter += 1
        return f"P-{seed}-{ev_counter:03d}"

    # Initial multi-currency funding on Day 0 morning
    for ccy, amt in (("GBP", Decimal("100000")), ("USD", Decimal("80000")), ("EUR", Decimal("60000")), ("JPY", Decimal("5000000"))):
        events.append(DepositEvent(event_id=next_id(), timestamp=base_day + timedelta(minutes=5), currency=ccy, amount=amt))

    # Generate random valid events across 3 trading days
    for day_idx in range(3):
        day_start = base_day + timedelta(days=day_idx, minutes=30)
        for step in range(8):
            ts = day_start + timedelta(minutes=step * 30)
            action = rng.choice(["BUY", "BUY", "SELL", "FX", "DIV", "FEE", "DEP", "WDR", "SPLIT"])

            if action == "BUY":
                sym = rng.choice(list(INSTRUMENTS.keys()))
                ccy = INSTRUMENTS[sym]
                qty = Decimal(rng.randint(5, 40))
                px = _money_str(rng, 20, 200, ccy) if ccy != "JPY" else _money_str(rng, 1000, 4000, ccy)
                fee = _money_str(rng, 0, 15, ccy) if ccy != "JPY" else _money_str(rng, 0, 500, ccy)
                settle_days = rng.choice([0, 1, 2])
                events.append(
                    TradeEvent(
                        event_id=next_id(),
                        timestamp=ts,
                        settlement_date=ts + timedelta(days=settle_days),
                        instrument_id=sym,
                        side=TradeSide.BUY,
                        quantity=qty,
                        price=px,
                        currency=ccy,
                        fee_amount=fee,
                    )
                )
                held[sym] += qty

            elif action == "SELL":
                candidates = [s for s, q in held.items() if q >= Decimal("2")]
                if not candidates:
                    continue
                sym = rng.choice(candidates)
                ccy = INSTRUMENTS[sym]
                max_q = int(held[sym])
                qty = Decimal(rng.randint(1, max(1, max_q)))
                px = _money_str(rng, 20, 200, ccy) if ccy != "JPY" else _money_str(rng, 1000, 4000, ccy)
                fee = _money_str(rng, 0, 10, ccy) if ccy != "JPY" else _money_str(rng, 0, 300, ccy)
                events.append(
                    TradeEvent(
                        event_id=next_id(),
                        timestamp=ts,
                        settlement_date=ts + timedelta(days=rng.choice([0, 1, 2])),
                        instrument_id=sym,
                        side=TradeSide.SELL,
                        quantity=qty,
                        price=px,
                        currency=ccy,
                        fee_amount=fee,
                    )
                )
                held[sym] -= qty

            elif action == "FX":
                s_ccy, b_ccy = rng.sample(["GBP", "USD", "EUR", "JPY"], 2)
                s_amt = _money_str(rng, 100, 2000, s_ccy) if s_ccy != "JPY" else _money_str(rng, 10000, 200000, s_ccy)
                b_amt = _money_str(rng, 100, 2000, b_ccy) if b_ccy != "JPY" else _money_str(rng, 10000, 200000, b_ccy)
                events.append(
                    FxConversionEvent(
                        event_id=next_id(),
                        timestamp=ts,
                        sell_currency=s_ccy,
                        sell_amount=s_amt,
                        buy_currency=b_ccy,
                        buy_amount=b_amt,
                        fee_currency=s_ccy,
                        fee_amount=_money_str(rng, 0, 10, s_ccy),
                    )
                )

            elif action == "DIV":
                sym = rng.choice(list(INSTRUMENTS.keys()))
                ccy = INSTRUMENTS[sym]
                gross = _money_str(rng, 10, 300, ccy)
                wht = (gross * Decimal("0.15")).quantize(Decimal("1") if ccy == "JPY" else Decimal("0.01"))
                events.append(
                    DividendEvent(
                        event_id=next_id(),
                        timestamp=ts,
                        pay_date=ts + timedelta(days=rng.choice([0, 1])),
                        instrument_id=sym,
                        currency=ccy,
                        gross_amount=gross,
                        withholding_tax=wht,
                    )
                )

            elif action == "FEE":
                ccy = rng.choice(["GBP", "USD", "EUR"])
                events.append(FeeEvent(event_id=next_id(), timestamp=ts, currency=ccy, amount=_money_str(rng, 1, 25, ccy)))

            elif action == "DEP":
                ccy = rng.choice(["GBP", "USD", "EUR"])
                events.append(DepositEvent(event_id=next_id(), timestamp=ts, currency=ccy, amount=_money_str(rng, 50, 1000, ccy)))

            elif action == "WDR":
                ccy = rng.choice(["GBP", "USD", "EUR"])
                events.append(WithdrawalEvent(event_id=next_id(), timestamp=ts, currency=ccy, amount=_money_str(rng, 50, 500, ccy)))

            elif action == "SPLIT":
                candidates = [s for s, q in held.items() if q >= Decimal("1")]
                if not candidates:
                    continue
                sym = rng.choice(candidates)
                factor = rng.choice([2, 3])
                events.append(
                    StockSplitEvent(
                        event_id=next_id(),
                        timestamp=ts,
                        instrument_id=sym,
                        numerator=Decimal(factor),
                        denominator=Decimal(1),
                    )
                )
                held[sym] *= Decimal(factor)

    # Apply events and check invariants after every single event
    for evt in events:
        engine.apply_event(evt)
        assert engine.ledger.is_balanced(), f"Seed {seed}: ledger unbalanced after {evt.event_id}"

        # Lot cost basis must equal ledger POSITION_COST exactly
        lot_costs = engine.lots.total_cost_by_instrument()
        ledger_costs = {
            k: v for k, v in engine.ledger.position_cost_by_instrument().items() if v != ZERO
        }
        assert lot_costs == ledger_costs, (
            f"Seed {seed}: cost basis mismatch after {evt.event_id}: lots={lot_costs} vs ledger={ledger_costs}"
        )

    # Idempotency check: re-applying every event must not change state digest
    digest_before = engine.state_digest()
    engine.apply_events(events)
    digest_after = engine.state_digest()
    assert digest_before == digest_after, f"Seed {seed}: non-idempotent replay"

    # Valuation and exact P&L attribution bridge across all 3 days + cumulative inception-to-date
    prev_eod = None
    for eod in day_eods:
        attr = engine.attribute_pnl(prev_eod, eod)
        assert attr.within_tolerance, (
            f"Seed {seed} ({cost_basis_method}) attribution residual {attr.residual_base} exceeded tolerance"
        )
        prev_eod = eod

    cum = engine.attribute_pnl(None, day_eods[-1])
    assert cum.within_tolerance, (
        f"Seed {seed} ({cost_basis_method}) cumulative attribution residual {cum.residual_base} exceeded tolerance"
    )


class TestPropertyBasedLedgerInvariants(unittest.TestCase):
    def test_randomized_portfolios_fifo_and_average_cost(self) -> None:
        for seed in range(1, 31):
            _run_random_portfolio_scenario(seed, "FIFO")
            _run_random_portfolio_scenario(seed, "AVERAGE_COST")

    if HAS_HYPOTHESIS:  # pragma: no cover - runs when hypothesis is installed

        @settings(max_examples=25, deadline=None)
        @given(
            seed=st.integers(min_value=1000, max_value=99999),
            method=st.sampled_from(["FIFO", "AVERAGE_COST"]),
        )
        def test_hypothesis_portfolio_invariants(self, seed: int, method: str) -> None:
            _run_random_portfolio_scenario(seed, method)


if __name__ == "__main__":
    unittest.main()
