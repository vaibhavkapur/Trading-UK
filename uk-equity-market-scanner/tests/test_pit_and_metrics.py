"""Phase 2 tests: Point-in-time controls, quote staleness, future filings, and null-safe metrics."""

from __future__ import annotations

import math
import unittest
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

from uk_equity_scanner.adapters.fixture_loader import LocalFixtureRepository, load_config
from uk_equity_scanner.domain.metrics import compute_equity_metrics
from uk_equity_scanner.domain.models import (
    FinancialStatement,
    Instrument,
    OHLCVBar,
    Quote,
    ScannerConfig,
    parse_utc_timestamp,
)
from uk_equity_scanner.domain.pit import (
    evaluate_quote_freshness,
    filter_pit_ohlcv,
    is_instrument_active,
    resolve_pit_fundamental,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestPITAndNullSafeMetrics(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_config(PROJECT_ROOT / "configs" / "scanner_config_v1.json")
        self.repo = LocalFixtureRepository(PROJECT_ROOT / self.config.fixtures_dir)

    def test_stale_future_and_corrupt_quotes_never_qualify(self) -> None:
        as_of = parse_utc_timestamp("2026-03-10T15:30:00Z")

        stale_q = Quote(
            isin="GB00TEST0001",
            ticker="TST.L",
            quote_timestamp=parse_utc_timestamp("2026-03-10T14:59:59Z"),  # 1801s old > 900s
            currency="GBX",
            price_native=Decimal("500.00"),
            bid_native=Decimal("499.50"),
            ask_native=Decimal("500.50"),
            volume=100_000,
            source="TEST",
            revision="r1",
            licence="TEST",
        )
        res_stale = evaluate_quote_freshness([stale_q], as_of, self.config)
        self.assertFalse(res_stale.is_fresh)
        self.assertIn("STALE_QUOTE", res_stale.reason or "")

        future_q = Quote(
            isin="GB00TEST0001",
            ticker="TST.L",
            quote_timestamp=parse_utc_timestamp("2026-03-10T15:31:00Z"),
            currency="GBX",
            price_native=Decimal("500.00"),
            bid_native=Decimal("499.50"),
            ask_native=Decimal("500.50"),
            volume=100_000,
            source="TEST",
            revision="r1",
            licence="TEST",
        )
        res_future = evaluate_quote_freshness([future_q], as_of, self.config)
        self.assertFalse(res_future.is_fresh)
        self.assertEqual(res_future.reason, "FUTURE_QUOTE_ONLY")

        crossed_q = Quote(
            isin="GB00TEST0001",
            ticker="TST.L",
            quote_timestamp=parse_utc_timestamp("2026-03-10T15:29:00Z"),
            currency="GBX",
            price_native=Decimal("500.00"),
            bid_native=Decimal("502.00"),
            ask_native=Decimal("500.00"),
            volume=100_000,
            source="TEST",
            revision="r1",
            licence="TEST",
        )
        res_crossed = evaluate_quote_freshness([crossed_q], as_of, self.config)
        self.assertFalse(res_crossed.is_fresh)
        self.assertEqual(res_crossed.reason, "CROSSED_QUOTE_BID_GT_ASK")

        missing_res = evaluate_quote_freshness([], as_of, self.config)
        self.assertFalse(missing_res.is_fresh)
        self.assertEqual(missing_res.reason, "MISSING_QUOTE")

    def test_unpublished_future_filings_blocked_and_restatements_pit_resolved(self) -> None:
        stmts = self.repo.load_financial_statements()

        # AZN.L has FY2024 (pub 2025-02-20), FY2025 (pub 2026-02-18), Q1 2026 FUTURE (pub 2026-04-28)
        azn_stmts = [s for s in stmts if s.ticker == "AZN.L"]
        res_mar = resolve_pit_fundamental(azn_stmts, parse_utc_timestamp("2026-03-10T15:30:00Z"), self.config)
        self.assertEqual(res_mar.status, "AVAILABLE_PIT")
        self.assertIsNotNone(res_mar.statement)
        assert res_mar.statement is not None
        self.assertEqual(res_mar.statement.filing_id, "RNS-AZN-FY2025-R1")
        self.assertEqual(res_mar.excluded_future_count, 1)

        # On 2026-01-10, FY2025 (published Feb 18) is ALSO invisible -> must fall back to FY2024!
        res_jan = resolve_pit_fundamental(azn_stmts, parse_utc_timestamp("2026-01-10T15:30:00Z"), self.config)
        self.assertEqual(res_jan.status, "AVAILABLE_PIT")
        assert res_jan.statement is not None
        self.assertEqual(res_jan.statement.filing_id, "RNS-AZN-FY2024-R1")
        self.assertEqual(res_jan.excluded_future_count, 2)

        # BARC.L restatement: rev 1 published 2026-02-18, rev 2 published 2026-03-02
        barc_stmts = [s for s in stmts if s.ticker == "BARC.L"]
        res_before_restate = resolve_pit_fundamental(
            barc_stmts, parse_utc_timestamp("2026-02-25T12:00:00Z"), self.config
        )
        assert res_before_restate.statement is not None
        self.assertEqual(res_before_restate.statement.revision, 1)

        res_after_restate = resolve_pit_fundamental(
            barc_stmts, parse_utc_timestamp("2026-03-10T15:30:00Z"), self.config
        )
        assert res_after_restate.statement is not None
        self.assertEqual(res_after_restate.statement.revision, 2)

    def test_effective_dates_for_delisting_and_recent_ipo(self) -> None:
        instruments = {i.ticker: i for i in self.repo.load_instruments()}
        jan = parse_utc_timestamp("2026-01-10T15:30:00Z")
        mar = parse_utc_timestamp("2026-03-10T15:30:00Z")

        # DARK.L delisted 2026-01-20
        self.assertTrue(is_instrument_active(instruments["DARK.L"], jan))
        self.assertFalse(is_instrument_active(instruments["DARK.L"], mar))

        # NEWT.L IPO 2026-02-26
        self.assertFalse(is_instrument_active(instruments["NEWT.L"], jan))
        self.assertTrue(is_instrument_active(instruments["NEWT.L"], mar))

    def test_null_safe_ratios_and_short_history_metrics(self) -> None:
        instruments = {i.ticker: i for i in self.repo.load_instruments()}
        quotes = self.repo.load_quotes()
        bars = self.repo.load_ohlcv_bars()
        stmts = self.repo.load_financial_statements()
        as_of = parse_utc_timestamp("2026-03-10T15:30:00Z")

        # LOSS.L has negative net income and negative EBITDA -> P/E and EV/EBITDA must be None, P/B valid
        loss_inst = instruments["LOSS.L"]
        loss_q = evaluate_quote_freshness(
            [q for q in quotes if q.isin == loss_inst.isin], as_of, self.config
        ).quote
        loss_bars = filter_pit_ohlcv([b for b in bars if b.isin == loss_inst.isin], as_of)
        loss_stmt = resolve_pit_fundamental(
            [s for s in stmts if s.isin == loss_inst.isin], as_of, self.config
        ).statement
        loss_metrics = compute_equity_metrics(loss_inst, loss_q, loss_bars, loss_stmt, self.config)
        self.assertIsNone(loss_metrics.pe_ratio)
        self.assertIsNone(loss_metrics.ev_ebitda)
        self.assertIsNotNone(loss_metrics.pb_ratio)
        self.assertIsNotNone(loss_metrics.market_cap_gbp)

        # NEWT.L has only 8 bars and no fundamentals -> vol20/mom20/mom60/pe must be None, mom5 computed
        newt_inst = instruments["NEWT.L"]
        newt_q = evaluate_quote_freshness(
            [q for q in quotes if q.isin == newt_inst.isin], as_of, self.config
        ).quote
        newt_bars = filter_pit_ohlcv([b for b in bars if b.isin == newt_inst.isin], as_of)
        newt_stmt = resolve_pit_fundamental(
            [s for s in stmts if s.isin == newt_inst.isin], as_of, self.config
        ).statement
        self.assertIsNone(newt_stmt)
        newt_metrics = compute_equity_metrics(newt_inst, newt_q, newt_bars, newt_stmt, self.config)
        self.assertIsNotNone(newt_metrics.momentum_5d)
        self.assertIsNone(newt_metrics.momentum_20d)
        self.assertIsNone(newt_metrics.momentum_60d)
        self.assertIsNone(newt_metrics.volatility_20d)
        self.assertIsNone(newt_metrics.pe_ratio)

    def test_exact_volatility_and_momentum_numerical_tolerance(self) -> None:
        inst = Instrument(
            isin="GB00MATH0001",
            mic="XLON",
            ticker="MATH.L",
            name="Math Check plc",
            exchange_currency="GBX",
            sector="Tech",
            segment="FTSE 100",
            effective_from=date(2020, 1, 1),
            effective_to=None,
            shares_outstanding=1_000_000,
            source="TEST",
            revision="r1",
            licence="TEST",
        )
        # 15 alternating bars +1% / -1% in GBX starting at 1000p (£10)
        bars = []
        px = Decimal("1000.00")
        for day_i in range(1, 16):
            if day_i > 1:
                factor = Decimal("1.01") if day_i % 2 == 0 else Decimal("0.99")
                px = (px * factor).quantize(Decimal("0.01"))
            bars.append(
                OHLCVBar(
                    isin=inst.isin,
                    ticker=inst.ticker,
                    trade_date=date(2026, 2, day_i),
                    bar_timestamp=datetime(2026, 2, day_i, 16, 30, tzinfo=timezone.utc),
                    currency="GBX",
                    open_native=px,
                    high_native=px,
                    low_native=px,
                    close_native=px,
                    volume=100_000,
                    adjustment_factor=Decimal("1.0"),
                    source="TEST",
                    revision="r1",
                    licence="TEST",
                )
            )
        metrics = compute_equity_metrics(inst, None, bars, None, ScannerConfig())
        self.assertIsNotNone(metrics.volatility_20d)
        # Verify against manual sample std of log returns * sqrt(252)
        closes = [float(b.close_native) / 100.0 for b in bars]
        rets = [math.log(c2 / c1) for c1, c2 in zip(closes[:-1], closes[1:])]
        mean_r = sum(rets) / len(rets)
        expected_vol = math.sqrt(sum((r - mean_r) ** 2 for r in rets) / (len(rets) - 1)) * math.sqrt(252)
        assert metrics.volatility_20d is not None
        self.assertAlmostEqual(metrics.volatility_20d, expected_vol, places=5)


if __name__ == "__main__":
    unittest.main()
