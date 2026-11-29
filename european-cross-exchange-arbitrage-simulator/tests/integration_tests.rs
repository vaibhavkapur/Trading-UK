use eu_arb_sim::domain::book::{PriceLevel, Side};
use eu_arb_sim::domain::clock::{NS_PER_MS, NS_PER_US};
use eu_arb_sim::domain::events::{MarketDataPayload, RawFeedRecord};
use eu_arb_sim::domain::instrument::{BookKey, Isin, Mic};
use eu_arb_sim::domain::money::{Bps, Currency, Fixed6, FxQuote};
use eu_arb_sim::engine::detector::{DetectionOutcome, DetectionRejection, OpportunityDetector};
use eu_arb_sim::engine::simulator::ArbitrageSimulator;
use eu_arb_sim::io::config::load_config_from_file;
use eu_arb_sim::io::fixtures::{
    generate_xetr_chix_fragmented_fixture, generate_xlon_xams_dual_listing_fixture,
};
use eu_arb_sim::io::reporting::run_latency_sweep;
use std::collections::HashMap;
use std::path::Path;

fn load_default() -> (
    eu_arb_sim::engine::simulator::SimulatorConfig,
    eu_arb_sim::domain::instrument::InstrumentRegistry,
) {
    load_config_from_file(Path::new("configs/default_sim.json"))
        .expect("default_sim.json should load cleanly")
}

#[test]
fn sequence_gap_invalidates_book_until_snapshot_recovery() {
    let (mut cfg, registry) = load_default();
    cfg.execution = cfg.execution.with_uniform_one_way_latency_ns(10 * NS_PER_US);

    let isin = Isin::new("GB00BP6MXD84").unwrap();
    let xlon = BookKey::new(isin.clone(), Mic::new("XLON").unwrap());
    let xams = BookKey::new(isin.clone(), Mic::new("XAMS").unwrap());
    let t0 = 1_792_054_800_000_000_000u64;

    let feed = vec![
        RawFeedRecord {
            exchange_ts_ns: t0,
            payload: MarketDataPayload::FxUpdate(FxQuote {
                base: Currency::GBP,
                quote: Currency::EUR,
                mid: Fixed6::parse_decimal("1.175000").unwrap(),
                half_spread_bps: Bps::from_hundredths(120),
                timestamp_ns: t0,
            }),
        },
        RawFeedRecord {
            exchange_ts_ns: t0,
            payload: MarketDataPayload::Snapshot {
                key: xlon.clone(),
                seq: 1,
                bids: vec![PriceLevel { price: Fixed6::parse_decimal("2599.50").unwrap(), qty: 500 }],
                asks: vec![PriceLevel { price: Fixed6::parse_decimal("2600.50").unwrap(), qty: 500 }],
            },
        },
        RawFeedRecord {
            exchange_ts_ns: t0,
            payload: MarketDataPayload::Snapshot {
                key: xams.clone(),
                seq: 1,
                bids: vec![PriceLevel { price: Fixed6::parse_decimal("30.5450").unwrap(), qty: 500 }],
                asks: vec![PriceLevel { price: Fixed6::parse_decimal("30.5550").unwrap(), qty: 500 }],
            },
        },
        // Sequence gap on XLON: seq 3 arrives (seq 2 missing) with a huge fake cheap ask!
        RawFeedRecord {
            exchange_ts_ns: t0 + 2 * NS_PER_MS,
            payload: MarketDataPayload::Delta {
                key: xlon.clone(),
                seq: 3,
                side: Side::Ask,
                price: Fixed6::parse_decimal("2550.00").unwrap(),
                qty: 500,
            },
        },
        // Follow-up delta while book is invalidated must still be ignored (no trade submitted!)
        RawFeedRecord {
            exchange_ts_ns: t0 + 3 * NS_PER_MS,
            payload: MarketDataPayload::Delta {
                key: xlon.clone(),
                seq: 4,
                side: Side::Ask,
                price: Fixed6::parse_decimal("2540.00").unwrap(),
                qty: 500,
            },
        },
        // Snapshot recovery on XLON at seq 5 restores valid parity book
        RawFeedRecord {
            exchange_ts_ns: t0 + 6 * NS_PER_MS,
            payload: MarketDataPayload::Snapshot {
                key: xlon.clone(),
                seq: 5,
                bids: vec![PriceLevel { price: Fixed6::parse_decimal("2599.50").unwrap(), qty: 500 }],
                asks: vec![PriceLevel { price: Fixed6::parse_decimal("2600.50").unwrap(), qty: 500 }],
            },
        },
        // After recovery, a genuine executable dislocation on XAMS should trade normally
        RawFeedRecord {
            exchange_ts_ns: t0 + 10 * NS_PER_MS,
            payload: MarketDataPayload::Delta {
                key: xams.clone(),
                seq: 2,
                side: Side::Bid,
                price: Fixed6::parse_decimal("30.6500").unwrap(),
                qty: 300,
            },
        },
    ];

    let sim = ArbitrageSimulator::new(cfg, registry);
    let rep = sim.run(&feed);
    assert_eq!(rep.sequence_gaps_detected, 1);
    assert_eq!(rep.snapshot_recoveries, 1);
    assert!(rep.invalid_book_rejections >= 2);
    // Only the post-recovery dislocation should have traded!
    assert_eq!(rep.attempts_submitted, 1);
    assert_eq!(rep.attempts_hedged_complete, 1);
    assert!(rep.realized_net_pnl_eur.micros() > 0);
}

#[test]
fn positive_headline_spread_becomes_negative_net_after_costs() {
    let (cfg, registry) = load_default();
    let detector = OpportunityDetector::new(cfg.detector.clone());

    let isin = Isin::new("GB00BP6MXD84").unwrap();
    let xlon = Mic::new("XLON").unwrap();
    let xams = Mic::new("XAMS").unwrap();
    let t0 = 1_792_054_800_000_000_000u64;

    let mut books = HashMap::new();
    let mut lon_book = eu_arb_sim::domain::book::OrderBook::new(BookKey::new(isin.clone(), xlon.clone()));
    lon_book.apply_snapshot(
        1,
        t0,
        t0,
        &[PriceLevel { price: Fixed6::parse_decimal("2599.50").unwrap(), qty: 500 }],
        &[PriceLevel { price: Fixed6::parse_decimal("2600.50").unwrap(), qty: 500 }],
    );
    // XLON ask = 26.005 GBP * 1.175 = 30.555875 EUR.
    // XAMS bid = 30.5630 EUR -> headline gross = +0.007125 EUR/sh (+2.33 bps),
    // but FX half-spread (1.20 bps) + taker fees (0.45 + 0.55 bps) + settlement (0.60 + 0.60 bps)
    // + fixed clearing (0.18 EUR) = ~3.7 bps -> NET NEGATIVE!
    let mut ams_book = eu_arb_sim::domain::book::OrderBook::new(BookKey::new(isin.clone(), xams.clone()));
    ams_book.apply_snapshot(
        1,
        t0,
        t0,
        &[PriceLevel { price: Fixed6::parse_decimal("30.5630").unwrap(), qty: 500 }],
        &[PriceLevel { price: Fixed6::parse_decimal("30.5700").unwrap(), qty: 500 }],
    );
    books.insert(BookKey::new(isin.clone(), xlon.clone()), lon_book);
    books.insert(BookKey::new(isin.clone(), xams.clone()), ams_book);

    let mut fx = HashMap::new();
    fx.insert(
        (Currency::GBP, Currency::EUR),
        FxQuote {
            base: Currency::GBP,
            quote: Currency::EUR,
            mid: Fixed6::parse_decimal("1.175000").unwrap(),
            half_spread_bps: Bps::from_hundredths(120),
            timestamp_ns: t0,
        },
    );

    let outcome = detector.evaluate_pair(t0 + 100 * NS_PER_US, &isin, &xlon, &xams, &books, &registry, &fx);
    match outcome {
        DetectionOutcome::Rejected(DetectionRejection::PositiveHeadlineNegativeNet {
            gross_pnl_eur,
            net_pnl_eur,
            ..
        }) => {
            assert!(gross_pnl_eur.micros() > 0, "Headline spread must be positive");
            assert!(net_pnl_eur.micros() <= 0, "Net spread after costs must be negative/non-positive");
        }
        other => panic!("Expected PositiveHeadlineNegativeNet, got {other:?}"),
    }
}

#[test]
fn stale_quote_and_stale_fx_are_rejected() {
    let (cfg, registry) = load_default();
    let detector = OpportunityDetector::new(cfg.detector.clone());

    let isin = Isin::new("GB00BP6MXD84").unwrap();
    let xlon = Mic::new("XLON").unwrap();
    let xams = Mic::new("XAMS").unwrap();
    let t0 = 1_792_054_800_000_000_000u64;

    let mut books = HashMap::new();
    let mut lon_book = eu_arb_sim::domain::book::OrderBook::new(BookKey::new(isin.clone(), xlon.clone()));
    lon_book.apply_snapshot(
        1,
        t0 + 200 * NS_PER_MS, // fresh
        t0 + 200 * NS_PER_MS,
        &[PriceLevel { price: Fixed6::parse_decimal("2580.00").unwrap(), qty: 500 }],
        &[PriceLevel { price: Fixed6::parse_decimal("2581.00").unwrap(), qty: 500 }],
    );
    let mut ams_book = eu_arb_sim::domain::book::OrderBook::new(BookKey::new(isin.clone(), xams.clone()));
    ams_book.apply_snapshot(
        1,
        t0, // 200ms old > 150ms max_quote_age_ms
        t0,
        &[PriceLevel { price: Fixed6::parse_decimal("30.6000").unwrap(), qty: 500 }],
        &[PriceLevel { price: Fixed6::parse_decimal("30.6100").unwrap(), qty: 500 }],
    );
    books.insert(BookKey::new(isin.clone(), xlon.clone()), lon_book);
    books.insert(BookKey::new(isin.clone(), xams.clone()), ams_book);

    let mut fx = HashMap::new();
    fx.insert(
        (Currency::GBP, Currency::EUR),
        FxQuote {
            base: Currency::GBP,
            quote: Currency::EUR,
            mid: Fixed6::parse_decimal("1.175000").unwrap(),
            half_spread_bps: Bps::from_hundredths(120),
            timestamp_ns: t0 + 200 * NS_PER_MS,
        },
    );

    let out = detector.evaluate_pair(t0 + 200 * NS_PER_MS, &isin, &xlon, &xams, &books, &registry, &fx);
    assert!(
        matches!(out, DetectionOutcome::Rejected(DetectionRejection::QuoteStale { .. })),
        "Expected QuoteStale rejection, got {out:?}"
    );

    // Refresh XAMS, make FX stale (>5000ms old) -> must reject with FxMissingOrStale
    books.get_mut(&BookKey::new(isin.clone(), xams.clone())).unwrap().apply_snapshot(
        2,
        t0 + 10_000 * NS_PER_MS,
        t0 + 10_000 * NS_PER_MS,
        &[PriceLevel { price: Fixed6::parse_decimal("30.6000").unwrap(), qty: 500 }],
        &[PriceLevel { price: Fixed6::parse_decimal("30.6100").unwrap(), qty: 500 }],
    );
    books.get_mut(&BookKey::new(isin.clone(), xlon.clone())).unwrap().apply_snapshot(
        2,
        t0 + 10_000 * NS_PER_MS,
        t0 + 10_000 * NS_PER_MS,
        &[PriceLevel { price: Fixed6::parse_decimal("2580.00").unwrap(), qty: 500 }],
        &[PriceLevel { price: Fixed6::parse_decimal("2581.00").unwrap(), qty: 500 }],
    );
    let out_fx = detector.evaluate_pair(t0 + 10_000 * NS_PER_MS, &isin, &xlon, &xams, &books, &registry, &fx);
    assert!(
        matches!(out_fx, DetectionOutcome::Rejected(DetectionRejection::FxMissingOrStale { .. })),
        "Expected FxMissingOrStale rejection, got {out_fx:?}"
    );
}

#[test]
fn one_leg_fill_triggers_bounded_recovery_and_flattens_inventory() {
    let (mut cfg, registry) = load_default();
    // 300 us one-way latency -> signal arrives at +300 us, order hits venue at ~+650 us.
    cfg.execution = cfg.execution.with_uniform_one_way_latency_ns(300 * NS_PER_US);
    cfg.execution.queue_erosion_pct_per_ms = 0.0;

    let isin = Isin::new("GB00BP6MXD84").unwrap();
    let xlon = BookKey::new(isin.clone(), Mic::new("XLON").unwrap());
    let xams = BookKey::new(isin.clone(), Mic::new("XAMS").unwrap());
    let t0 = 1_792_054_800_000_000_000u64;

    let feed = vec![
        RawFeedRecord {
            exchange_ts_ns: t0,
            payload: MarketDataPayload::FxUpdate(FxQuote {
                base: Currency::GBP,
                quote: Currency::EUR,
                mid: Fixed6::parse_decimal("1.175000").unwrap(),
                half_spread_bps: Bps::from_hundredths(120),
                timestamp_ns: t0,
            }),
        },
        RawFeedRecord {
            exchange_ts_ns: t0,
            payload: MarketDataPayload::Snapshot {
                key: xlon.clone(),
                seq: 1,
                bids: vec![PriceLevel { price: Fixed6::parse_decimal("2599.50").unwrap(), qty: 500 }],
                asks: vec![PriceLevel { price: Fixed6::parse_decimal("2600.50").unwrap(), qty: 500 }],
            },
        },
        RawFeedRecord {
            exchange_ts_ns: t0,
            payload: MarketDataPayload::Snapshot {
                key: xams.clone(),
                seq: 1,
                bids: vec![PriceLevel { price: Fixed6::parse_decimal("30.5450").unwrap(), qty: 500 }],
                asks: vec![PriceLevel { price: Fixed6::parse_decimal("30.5550").unwrap(), qty: 500 }],
            },
        },
        // XAMS bid jumps up at t0+2ms -> triggers Buy XLON / Sell XAMS
        RawFeedRecord {
            exchange_ts_ns: t0 + 2 * NS_PER_MS,
            payload: MarketDataPayload::Delta {
                key: xams.clone(),
                seq: 2,
                side: Side::Bid,
                price: Fixed6::parse_decimal("30.6500").unwrap(),
                qty: 200,
            },
        },
        // XAMS high bid disappears 200 us later (before our sell order can arrive at t0+2.65ms),
        // while XLON ask remains -> XLON Buy fills, XAMS Sell cancels -> ONE-LEG RISK!
        RawFeedRecord {
            exchange_ts_ns: t0 + 2 * NS_PER_MS + 200 * NS_PER_US,
            payload: MarketDataPayload::Delta {
                key: xams.clone(),
                seq: 3,
                side: Side::Bid,
                price: Fixed6::parse_decimal("30.6500").unwrap(),
                qty: 0,
            },
        },
    ];

    let sim = ArbitrageSimulator::new(cfg, registry);
    let rep = sim.run(&feed);
    assert_eq!(rep.attempts_submitted, 1);
    assert_eq!(rep.one_leg_events, 1, "Must detect one-leg fill exposure");
    assert_eq!(rep.successful_recoveries, 1, "Bounded unwind must recover cleanly");
    assert_eq!(rep.ending_abs_inventory_shares, 0, "Inventory must flatten back to 0");
    assert!(
        rep.realized_net_pnl_eur.micros() < 0,
        "Unwinding a one-legged fill across spread + fees must lose money (no guaranteed arbitrage)"
    );
}

#[test]
fn exhausted_unwind_retries_triggers_kill_switch() {
    let (mut cfg, registry) = load_default();
    cfg.execution = cfg.execution.with_uniform_one_way_latency_ns(200 * NS_PER_US);
    cfg.execution.queue_erosion_pct_per_ms = 0.0;
    cfg.risk.max_unwind_retries = 2;
    cfg.risk.unwind_retry_delay_ns = 1 * NS_PER_MS;

    let isin = Isin::new("GB00BP6MXD84").unwrap();
    let xlon = BookKey::new(isin.clone(), Mic::new("XLON").unwrap());
    let xams = BookKey::new(isin.clone(), Mic::new("XAMS").unwrap());
    let t0 = 1_792_054_800_000_000_000u64;

    let feed = vec![
        RawFeedRecord {
            exchange_ts_ns: t0,
            payload: MarketDataPayload::FxUpdate(FxQuote {
                base: Currency::GBP,
                quote: Currency::EUR,
                mid: Fixed6::parse_decimal("1.175000").unwrap(),
                half_spread_bps: Bps::from_hundredths(120),
                timestamp_ns: t0,
            }),
        },
        RawFeedRecord {
            exchange_ts_ns: t0,
            payload: MarketDataPayload::Snapshot {
                key: xlon.clone(),
                seq: 1,
                bids: vec![PriceLevel { price: Fixed6::parse_decimal("2599.50").unwrap(), qty: 500 }],
                asks: vec![PriceLevel { price: Fixed6::parse_decimal("2600.50").unwrap(), qty: 500 }],
            },
        },
        RawFeedRecord {
            exchange_ts_ns: t0,
            payload: MarketDataPayload::Snapshot {
                key: xams.clone(),
                seq: 1,
                bids: vec![PriceLevel { price: Fixed6::parse_decimal("30.6500").unwrap(), qty: 200 }],
                asks: vec![PriceLevel { price: Fixed6::parse_decimal("30.6600").unwrap(), qty: 200 }],
            },
        },
        // Immediately wipe ALL bids on both venues before orders arrive so Buy XLON fills,
        // Sell XAMS cancels, and unwind sells have zero bid liquidity -> retries exhaust -> kill switch!
        RawFeedRecord {
            exchange_ts_ns: t0 + 100 * NS_PER_US,
            payload: MarketDataPayload::Delta {
                key: xams.clone(),
                seq: 2,
                side: Side::Bid,
                price: Fixed6::parse_decimal("30.6500").unwrap(),
                qty: 0,
            },
        },
        RawFeedRecord {
            exchange_ts_ns: t0 + 150 * NS_PER_US,
            payload: MarketDataPayload::Delta {
                key: xlon.clone(),
                seq: 2,
                side: Side::Bid,
                price: Fixed6::parse_decimal("2599.50").unwrap(),
                qty: 0,
            },
        },
    ];

    let sim = ArbitrageSimulator::new(cfg, registry);
    let rep = sim.run(&feed);
    assert_eq!(rep.one_leg_events, 1);
    assert_eq!(rep.escalated_recoveries, 1);
    assert!(rep.kill_switch_triggered, "Kill switch must trigger when bounded retries exhaust");
}

#[test]
fn latency_sweep_shows_opportunity_degradation_and_determinism() {
    let (cfg, registry) = load_default();
    let feed = generate_xlon_xams_dual_listing_fixture(20261015, 60);

    let sweep1 = run_latency_sweep(&cfg, &registry, &feed, &[0, 250, 1500, 5000]);
    let sweep2 = run_latency_sweep(&cfg, &registry, &feed, &[0, 250, 1500, 5000]);

    // Determinism check: identical runs yield identical PnL and counts
    for (a, b) in sweep1.iter().zip(sweep2.iter()) {
        assert_eq!(a.report.realized_net_pnl_eur, b.report.realized_net_pnl_eur);
        assert_eq!(a.report.attempts_hedged_complete, b.report.attempts_hedged_complete);
        assert_eq!(a.report.one_leg_events, b.report.one_leg_events);
    }

    // Economic realism check: zero-latency captures strictly more net PnL than 5ms latency
    let pnl_0 = sweep1[0].report.realized_net_pnl_eur;
    let pnl_5000 = sweep1[3].report.realized_net_pnl_eur;
    assert!(
        pnl_0 > pnl_5000,
        "Expected 0us net PnL ({pnl_0}) > 5000us net PnL ({pnl_5000})"
    );
    assert!(sweep1[0].report.sequence_gaps_detected >= 1);
    assert!(sweep1[0].report.snapshot_recoveries >= 1);
    assert!(sweep1[0].report.positive_headline_negative_net_count >= 1);
}

#[test]
fn same_currency_fragmented_xetr_chix_fixture_runs_cleanly() {
    let (cfg, registry) = load_default();
    let feed = generate_xetr_chix_fragmented_fixture(20261015, 30);
    let sim = ArbitrageSimulator::new(cfg, registry);
    let rep = sim.run(&feed);
    assert!(rep.attempts_submitted > 0);
    assert_eq!(rep.total_fx_cost_eur, Fixed6::ZERO, "Same-currency EUR/EUR must incur zero FX cost");
    assert_eq!(rep.ending_abs_inventory_shares, 0);
}

#[test]
fn gross_notional_limit_and_reconciliation_gate_block_excess_risk() {
    let (mut cfg, registry) = load_default();
    cfg.risk.max_gross_notional_eur = Fixed6::parse_decimal("5000.00").unwrap();
    let feed = generate_xetr_chix_fragmented_fixture(20261015, 10);
    let sim = ArbitrageSimulator::new(cfg, registry);
    let rep = sim.run(&feed);
    assert_eq!(rep.attempts_submitted, 0);
    assert!(rep.risk_limit_blocks > 0, "Gross notional limit must block oversized attempts");

    // Reconciliation gate: two rapid updates while primary orders are in-flight (long RTT) must block second entry
    let (mut cfg2, registry2) = load_default();
    cfg2.execution = cfg2.execution.with_uniform_one_way_latency_ns(2 * NS_PER_MS);
    cfg2.risk.entry_cooldown_ns = 0; // disable cooldown to test reconciliation gate directly
    let isin = Isin::new("DE0007164600").unwrap();
    let xetr = BookKey::new(isin.clone(), Mic::new("XETR").unwrap());
    let chix = BookKey::new(isin.clone(), Mic::new("CHIX").unwrap());
    let t0 = 1_792_054_800_000_000_000u64;
    let rapid_feed = vec![
        RawFeedRecord {
            exchange_ts_ns: t0,
            payload: MarketDataPayload::Snapshot {
                key: xetr.clone(),
                seq: 1,
                bids: vec![PriceLevel { price: Fixed6::parse_decimal("209.98").unwrap(), qty: 300 }],
                asks: vec![PriceLevel { price: Fixed6::parse_decimal("210.02").unwrap(), qty: 300 }],
            },
        },
        RawFeedRecord {
            exchange_ts_ns: t0,
            payload: MarketDataPayload::Snapshot {
                key: chix.clone(),
                seq: 1,
                bids: vec![PriceLevel { price: Fixed6::parse_decimal("210.30").unwrap(), qty: 150 }],
                asks: vec![PriceLevel { price: Fixed6::parse_decimal("210.40").unwrap(), qty: 150 }],
            },
        },
        // 500 us later (still in-flight since 1-way is 2ms -> RTT ~4ms), another quote update triggers a scan
        RawFeedRecord {
            exchange_ts_ns: t0 + 500 * NS_PER_US,
            payload: MarketDataPayload::Delta {
                key: chix.clone(),
                seq: 2,
                side: Side::Bid,
                price: Fixed6::parse_decimal("210.32").unwrap(),
                qty: 150,
            },
        },
    ];
    let sim2 = ArbitrageSimulator::new(cfg2, registry2);
    let rep2 = sim2.run(&rapid_feed);
    assert_eq!(rep2.attempts_submitted, 1);
    assert!(
        rep2.reconciliation_blocks >= 1,
        "Reconciliation gate must block duplicate entry while orders are in flight"
    );
}
