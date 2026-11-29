use std::path::Path;

use masor::domain::book::{PriceLevel, Side};
use masor::domain::events::{EventPayload, ScheduledEvent};
use masor::domain::instrument::{AssetClass, Instrument, InstrumentId, InstrumentRegistry};
use masor::domain::money::{Bps, Currency, Fixed6, FxQuote};
use masor::domain::order::{ChildOrderState, ParentOrder, ParentOrderState};
use masor::domain::venue::{
    OrderType, VenueCapability, VenueFeeSchedule, VenueId, VenueRegistry, VenueStatus,
};
use masor::engine::router::RoutingMode;
use masor::engine::simulator::{
    FaultInjection, SimConfig, SimulationEngine, run_baseline_comparison,
};
use masor::io::fixtures::{
    build_default_universe, load_instruments, load_scenario_events, load_sim_config, load_venues,
};

#[test]
fn test_stale_halted_and_desynced_venues_never_receive_child_orders() {
    let (instruments, venues) = build_default_universe();
    let mut cfg = SimConfig::default();
    cfg.risk_config.max_book_staleness_us = 1_000_000; // 1 s

    let t0 = 1_700_000_000_000_000_000u64;
    let events = vec![
        // XLON snapshot at t0 (will be stale at t0 + 5s)
        ScheduledEvent {
            timestamp_ns: t0,
            seq_id: 0,
            payload: EventPayload::BookSnapshot {
                venue: VenueId::new("XLON"),
                instrument: InstrumentId::new("AZN.L"),
                seq: 1,
                bids: vec![PriceLevel { price: Fixed6::from_int(11_495), qty: 5_000 }],
                asks: vec![PriceLevel { price: Fixed6::from_int(11_498), qty: 10_000 }], // best price, but STALE!
            },
        },
        // CHIX snapshot fresh at t0 + 4.9s, then HALTED before order
        ScheduledEvent {
            timestamp_ns: t0 + 4_900_000_000,
            seq_id: 1,
            payload: EventPayload::BookSnapshot {
                venue: VenueId::new("CHIX"),
                instrument: InstrumentId::new("AZN.L"),
                seq: 1,
                bids: vec![PriceLevel { price: Fixed6::from_int(11_496), qty: 5_000 }],
                asks: vec![PriceLevel { price: Fixed6::from_int(11_499), qty: 10_000 }], // great price, but HALTED!
            },
        },
        ScheduledEvent {
            timestamp_ns: t0 + 4_950_000_000,
            seq_id: 2,
            payload: EventPayload::VenueStatusChange {
                venue: VenueId::new("CHIX"),
                status: VenueStatus::Halted,
                reason: "regulatory halt".to_string(),
            },
        },
        // TRQX fresh & open at t0 + 4.9s
        ScheduledEvent {
            timestamp_ns: t0 + 4_900_000_000,
            seq_id: 3,
            payload: EventPayload::BookSnapshot {
                venue: VenueId::new("TRQX"),
                instrument: InstrumentId::new("AZN.L"),
                seq: 1,
                bids: vec![PriceLevel { price: Fixed6::from_int(11_496), qty: 5_000 }],
                asks: vec![PriceLevel { price: Fixed6::from_int(11_505), qty: 5_000 }],
            },
        },
        // Parent order at t0 + 5.0s: ONLY TRQX is eligible!
        ScheduledEvent {
            timestamp_ns: t0 + 5_000_000_000,
            seq_id: 4,
            payload: EventPayload::ParentOrderSubmit {
                order: ParentOrder {
                    parent_id: "P-GATE-1".to_string(),
                    correlation_id: "CORR-GATE-1".to_string(),
                    instrument: InstrumentId::new("AZN.L"),
                    side: Side::Buy,
                    target_qty: 2_000,
                    limit_price: Some(Fixed6::parse_exact("115.20").unwrap()),
                    reporting_ccy: Currency::GBP,
                    order_type: OrderType::Ioc,
                    is_short_sell: false,
                    created_ns: t0 + 5_000_000_000,
                    max_participation_bps: None,
                },
            },
        },
        // Now inject a sequence gap on TRQX (seq 4 instead of 2) -> all 3 venues unusable!
        ScheduledEvent {
            timestamp_ns: t0 + 5_050_000_000,
            seq_id: 5,
            payload: EventPayload::BookDelta {
                venue: VenueId::new("TRQX"),
                instrument: InstrumentId::new("AZN.L"),
                seq: 4,
                side: Side::Sell,
                price: Fixed6::from_int(11_505),
                qty: 2_000,
            },
        },
        ScheduledEvent {
            timestamp_ns: t0 + 5_060_000_000,
            seq_id: 6,
            payload: EventPayload::ParentOrderSubmit {
                order: ParentOrder {
                    parent_id: "P-GATE-2".to_string(),
                    correlation_id: "CORR-GATE-2".to_string(),
                    instrument: InstrumentId::new("AZN.L"),
                    side: Side::Buy,
                    target_qty: 1_000,
                    limit_price: Some(Fixed6::parse_exact("115.20").unwrap()),
                    reporting_ccy: Currency::GBP,
                    order_type: OrderType::Ioc,
                    is_short_sell: false,
                    created_ns: t0 + 5_060_000_000,
                    max_participation_bps: None,
                },
            },
        },
    ];

    let mut engine = SimulationEngine::new(cfg, RoutingMode::SmartNetPrice, instruments, venues);
    engine.load_events(&events);
    let out = engine.run();

    let p1 = out
        .parent_summaries
        .iter()
        .find(|p| p.parent_id == "P-GATE-1")
        .unwrap();
    assert_eq!(p1.filled_qty, 2_000);
    assert_eq!(p1.venue_splits.len(), 1);
    assert_eq!(p1.venue_splits[0].venue, VenueId::new("TRQX"));

    // P-GATE-2 must be rejected because XLON is stale, CHIX is halted, and TRQX is desynced
    let p2 = out
        .parent_summaries
        .iter()
        .find(|p| p.parent_id == "P-GATE-2")
        .unwrap();
    assert_eq!(p2.state, ParentOrderState::Rejected);
    assert_eq!(p2.filled_qty, 0);
    assert_eq!(p2.child_count, 0);
}

#[test]
fn test_uncertain_child_disables_failover_until_reconciled_and_never_overfills() {
    let (instruments, venues) = build_default_universe();
    let mut cfg = SimConfig::default();
    cfg.risk_config.ack_timeout_us = 20_000; // 20 ms
    cfg.fault_injection = FaultInjection {
        drop_ack_venue: Some(VenueId::new("CHIX")),
        drop_ack_wave: 1,
        reconciliation_delay_us: 40_000, // arrives 40ms after timeout
        reconciled_fill_pct: 50,         // 50% of CHIX child actually filled!
        force_reject_venue: None,
        force_reject_wave: 0,
    };

    let t0 = 1_700_000_000_000_000_000u64;
    let events = vec![
        ScheduledEvent {
            timestamp_ns: t0,
            seq_id: 0,
            payload: EventPayload::BookSnapshot {
                venue: VenueId::new("CHIX"),
                instrument: InstrumentId::new("AZN.L"),
                seq: 1,
                bids: vec![PriceLevel { price: Fixed6::from_int(11_495), qty: 5_000 }],
                asks: vec![PriceLevel { price: Fixed6::from_int(11_500), qty: 4_000 }],
            },
        },
        ScheduledEvent {
            timestamp_ns: t0,
            seq_id: 1,
            payload: EventPayload::BookSnapshot {
                venue: VenueId::new("TRQX"),
                instrument: InstrumentId::new("AZN.L"),
                seq: 1,
                bids: vec![PriceLevel { price: Fixed6::from_int(11_495), qty: 5_000 }],
                asks: vec![PriceLevel { price: Fixed6::from_int(11_501), qty: 6_000 }],
            },
        },
        ScheduledEvent {
            timestamp_ns: t0 + 1_000_000,
            seq_id: 2,
            payload: EventPayload::ParentOrderSubmit {
                order: ParentOrder {
                    parent_id: "P-RECON-1".to_string(),
                    correlation_id: "CORR-RECON-1".to_string(),
                    instrument: InstrumentId::new("AZN.L"),
                    side: Side::Buy,
                    target_qty: 6_000,
                    limit_price: Some(Fixed6::parse_exact("115.20").unwrap()),
                    reporting_ccy: Currency::GBP,
                    order_type: OrderType::Ioc,
                    is_short_sell: false,
                    created_ns: t0 + 1_000_000,
                    max_participation_bps: None,
                },
            },
        },
    ];

    let mut engine = SimulationEngine::new(cfg, RoutingMode::SmartNetPrice, instruments, venues);
    engine.load_events(&events);
    let out = engine.run();

    let p = &out.parent_summaries[0];
    // Wave 1: CHIX gets 4000 (drops ack -> UNCERTAIN), TRQX gets 2000 (fills 2000).
    // Reconciliation confirms CHIX filled 2000 (50% of 4000) and canceled 2000.
    // Wave 2 failover then routes ONLY the remaining 2000 to TRQX (CHIX circuit breaker is open!).
    // Total filled = 2000 (TRQX W1) + 2000 (CHIX reconciled) + 2000 (TRQX W2) = 6000 EXACTLY!
    assert_eq!(p.filled_qty, 6_000);
    assert_eq!(p.reserved_qty, 0);
    assert_eq!(p.state, ParentOrderState::Filled);
    assert_eq!(p.waves, 2);

    // Verify audit log shows CHILD_UNCERTAIN_FAILOVER_DISABLED before RECONCILIATION_RESOLVED and Wave 2
    let idx_uncertain = out
        .audit_log
        .iter()
        .position(|a| a.event_type == "CHILD_UNCERTAIN_FAILOVER_DISABLED")
        .expect("missing CHILD_UNCERTAIN_FAILOVER_DISABLED audit event");
    let idx_recon = out
        .audit_log
        .iter()
        .position(|a| a.event_type == "RECONCILIATION_RESOLVED")
        .expect("missing RECONCILIATION_RESOLVED audit event");
    let idx_wave2 = out
        .audit_log
        .iter()
        .position(|a| a.event_type == "WAVE_ROUTED" && a.detail.contains("wave=2"))
        .expect("missing wave 2 audit event");
    assert!(idx_uncertain < idx_recon, "uncertain must precede reconciliation");
    assert!(
        idx_recon < idx_wave2,
        "failover wave 2 MUST NOT happen until reconciliation resolves"
    );

    // Verify CHIX circuit breaker opened due to timeout
    assert_eq!(
        engine.router.risk.venue_health(&VenueId::new("CHIX")),
        masor::domain::venue::VenueHealth::CircuitOpen
    );
    // Double check no child remained uncertain
    let ledger = &engine.router.ledgers["P-RECON-1"];
    assert!(!ledger.has_uncertain_children());
    assert!(ledger
        .children
        .iter()
        .all(|c| c.state != ChildOrderState::Uncertain));
}

#[test]
fn test_identical_event_replay_determinism_and_duplicate_suppression() {
    let config = load_sim_config(Path::new("configs/default_router.json")).unwrap();
    let venues = load_venues(Path::new("fixtures/venues.json")).unwrap();
    let instruments = load_instruments(Path::new("fixtures/instruments.json")).unwrap();
    let mut events = load_scenario_events(Path::new("fixtures/scenario_events.jsonl")).unwrap();

    // Run 1 (clean replay)
    let mut e1 = SimulationEngine::new(
        config.clone(),
        RoutingMode::SmartNetPrice,
        instruments.clone(),
        venues.clone(),
    );
    e1.load_events(&events);
    let out1 = e1.run();

    // Run 2 (identical replay)
    let mut e2 = SimulationEngine::new(
        config.clone(),
        RoutingMode::SmartNetPrice,
        instruments.clone(),
        venues.clone(),
    );
    e2.load_events(&events);
    let out2 = e2.run();

    assert_eq!(out1.events_processed, out2.events_processed);
    assert_eq!(out1.total_filled_qty, out2.total_filled_qty);
    assert_eq!(out1.total_fees_rep, out2.total_fees_rep);
    assert_eq!(out1.parent_summaries.len(), out2.parent_summaries.len());
    for (a, b) in out1.parent_summaries.iter().zip(out2.parent_summaries.iter()) {
        assert_eq!(a.parent_id, b.parent_id);
        assert_eq!(a.filled_qty, b.filled_qty);
        assert_eq!(a.avg_net_price_rep, b.avg_net_price_rep);
        assert_eq!(a.total_fees_rep, b.total_fees_rep);
        assert_eq!(a.child_count, b.child_count);
    }

    // Run 3: duplicate every PARENT_ORDER event -> idempotency must suppress duplicates!
    let extra_dups: Vec<ScheduledEvent> = events
        .iter()
        .filter(|e| matches!(e.payload, EventPayload::ParentOrderSubmit { .. }))
        .cloned()
        .collect();
    events.extend(extra_dups);

    let mut e3 = SimulationEngine::new(config, RoutingMode::SmartNetPrice, instruments, venues);
    e3.load_events(&events);
    let out3 = e3.run();
    assert_eq!(out3.total_filled_qty, out1.total_filled_qty);
    assert_eq!(out3.total_fees_rep, out1.total_fees_rep);
    for (a, c) in out1.parent_summaries.iter().zip(out3.parent_summaries.iter()) {
        assert_eq!(a.child_count, c.child_count);
        assert_eq!(a.filled_qty, c.filled_qty);
    }
    assert!(out3
        .audit_log
        .iter()
        .any(|a| a.event_type == "DUPLICATE_PARENT_IGNORED"));
}

#[test]
fn test_fee_aware_net_price_beats_headline_naive_price() {
    let mut venues = VenueRegistry::new();
    // Venue A: cheaper headline ask (100.00 EUR), but huge 35 bps fee
    venues.register(
        VenueCapability {
            venue_id: VenueId::new("VEN_A"),
            name: "High Fee Lit".to_string(),
            supported_assets: vec![AssetClass::EuEquity],
            supported_order_types: vec![OrderType::Ioc],
            one_way_latency_us: 300,
            jitter_us: 0,
            max_participation_bps: Bps::from_bps(10_000),
            allows_short_sell: true,
            min_child_notional: Fixed6::from_int(10),
            fee_schedule: VenueFeeSchedule {
                taker_fee_bps: Bps::from_bps(35),
                maker_fee_bps: Bps::ZERO,
                clearing_fee_bps: Bps::ZERO,
                fixed_ticket_fee: Fixed6::ZERO,
                fee_ccy: Currency::EUR,
            },
            quote_ccy_override: None,
            stamp_duty_exempt: true,
        },
        VenueStatus::Open,
    );
    // Venue B: slightly higher headline ask (100.02 EUR = +2 bps), but tiny 2 bps fee -> net 100.04 vs 100.35!
    venues.register(
        VenueCapability {
            venue_id: VenueId::new("VEN_B"),
            name: "Low Fee Lit".to_string(),
            supported_assets: vec![AssetClass::EuEquity],
            supported_order_types: vec![OrderType::Ioc],
            one_way_latency_us: 300,
            jitter_us: 0,
            max_participation_bps: Bps::from_bps(10_000),
            allows_short_sell: true,
            min_child_notional: Fixed6::from_int(10),
            fee_schedule: VenueFeeSchedule {
                taker_fee_bps: Bps::from_bps(2),
                maker_fee_bps: Bps::ZERO,
                clearing_fee_bps: Bps::ZERO,
                fixed_ticket_fee: Fixed6::ZERO,
                fee_ccy: Currency::EUR,
            },
            quote_ccy_override: None,
            stamp_duty_exempt: true,
        },
        VenueStatus::Open,
    );

    let mut instruments = InstrumentRegistry::new();
    instruments.register(Instrument {
        id: InstrumentId::new("TEST.EU"),
        isin: "EU0000000001".to_string(),
        asset_class: AssetClass::EuEquity,
        default_quote_ccy: Currency::EUR,
        settlement_ccy: Currency::EUR,
        tick_size: Fixed6::parse_exact("0.01").unwrap(),
        lot_size: 1,
        min_order_qty: 1,
        min_notional: Fixed6::from_int(10),
        buy_tax_bps: Bps::ZERO,
        primary_venue: VenueId::new("VEN_A"),
        eligible_venues: vec![VenueId::new("VEN_A"), VenueId::new("VEN_B")],
    });

    let t0 = 1_700_000_000_000_000_000u64;
    let events = vec![
        ScheduledEvent {
            timestamp_ns: t0,
            seq_id: 0,
            payload: EventPayload::BookSnapshot {
                venue: VenueId::new("VEN_A"),
                instrument: InstrumentId::new("TEST.EU"),
                seq: 1,
                bids: vec![PriceLevel { price: Fixed6::parse_exact("99.95").unwrap(), qty: 1_000 }],
                asks: vec![PriceLevel { price: Fixed6::parse_exact("100.00").unwrap(), qty: 1_000 }],
            },
        },
        ScheduledEvent {
            timestamp_ns: t0,
            seq_id: 1,
            payload: EventPayload::BookSnapshot {
                venue: VenueId::new("VEN_B"),
                instrument: InstrumentId::new("TEST.EU"),
                seq: 1,
                bids: vec![PriceLevel { price: Fixed6::parse_exact("99.95").unwrap(), qty: 1_000 }],
                asks: vec![PriceLevel { price: Fixed6::parse_exact("100.02").unwrap(), qty: 1_000 }],
            },
        },
        ScheduledEvent {
            timestamp_ns: t0 + 1_000_000,
            seq_id: 2,
            payload: EventPayload::ParentOrderSubmit {
                order: ParentOrder {
                    parent_id: "P-FEE-1".to_string(),
                    correlation_id: "CORR-FEE-1".to_string(),
                    instrument: InstrumentId::new("TEST.EU"),
                    side: Side::Buy,
                    target_qty: 500,
                    limit_price: Some(Fixed6::parse_exact("101.00").unwrap()),
                    reporting_ccy: Currency::EUR,
                    order_type: OrderType::Ioc,
                    is_short_sell: false,
                    created_ns: t0 + 1_000_000,
                    max_participation_bps: None,
                },
            },
        },
    ];

    let comp = run_baseline_comparison(&SimConfig::default(), &instruments, &venues, &events);
    let sor = &comp.smart_router.parent_summaries[0];
    let naive = &comp.naive_best_price.parent_summaries[0];

    // SOR picks VEN_B (better all-in net price), Naive picks VEN_A (better headline price)
    assert_eq!(sor.venue_splits[0].venue, VenueId::new("VEN_B"));
    assert_eq!(naive.venue_splits[0].venue, VenueId::new("VEN_A"));
    assert!(
        sor.avg_net_price_rep.unwrap() < naive.avg_net_price_rep.unwrap(),
        "SOR net price {:?} should beat Naive net price {:?}",
        sor.avg_net_price_rep,
        naive.avg_net_price_rep
    );
}

#[test]
fn test_stale_fx_price_collar_and_kill_switch_controls() {
    let (instruments, venues) = build_default_universe();
    let mut cfg = SimConfig::default();
    cfg.cost_config.max_fx_staleness_us = 1_000_000; // 1 s
    cfg.risk_config.max_fx_staleness_us = 1_000_000;
    cfg.risk_config.price_collar_bps = Bps::from_bps(100); // 1%

    let t0 = 1_700_000_000_000_000_000u64;
    let events = vec![
        // Stale FX quote at t0 (order at t0 + 5s)
        ScheduledEvent {
            timestamp_ns: t0,
            seq_id: 0,
            payload: EventPayload::FxUpdate {
                quote: FxQuote {
                    base: Currency::EUR,
                    quote: Currency::GBP,
                    bid: Fixed6::parse_exact("0.8548").unwrap(),
                    ask: Fixed6::parse_exact("0.8552").unwrap(),
                    timestamp_ns: t0,
                },
            },
        },
        ScheduledEvent {
            timestamp_ns: t0 + 4_900_000_000,
            seq_id: 1,
            payload: EventPayload::BookSnapshot {
                venue: VenueId::new("XETR"),
                instrument: InstrumentId::new("SAP.DE"),
                seq: 1,
                bids: vec![PriceLevel { price: Fixed6::parse_exact("224.80").unwrap(), qty: 1_000 }],
                asks: vec![PriceLevel { price: Fixed6::parse_exact("225.00").unwrap(), qty: 1_000 }],
            },
        },
        // Cross-currency order with stale EUR/GBP FX -> cannot route any children
        ScheduledEvent {
            timestamp_ns: t0 + 5_000_000_000,
            seq_id: 2,
            payload: EventPayload::ParentOrderSubmit {
                order: ParentOrder {
                    parent_id: "P-STALE-FX".to_string(),
                    correlation_id: "CORR-FX".to_string(),
                    instrument: InstrumentId::new("SAP.DE"),
                    side: Side::Buy,
                    target_qty: 100,
                    limit_price: Some(Fixed6::parse_exact("195.00").unwrap()),
                    reporting_ccy: Currency::GBP,
                    order_type: OrderType::Ioc,
                    is_short_sell: false,
                    created_ns: t0 + 5_000_000_000,
                    max_participation_bps: None,
                },
            },
        },
        // Fresh UK book + order breaching 1% price collar (limit 130 GBP vs 115 GBP mid)
        ScheduledEvent {
            timestamp_ns: t0 + 5_100_000_000,
            seq_id: 3,
            payload: EventPayload::BookSnapshot {
                venue: VenueId::new("XLON"),
                instrument: InstrumentId::new("AZN.L"),
                seq: 1,
                bids: vec![PriceLevel { price: Fixed6::from_int(11_490), qty: 1_000 }],
                asks: vec![PriceLevel { price: Fixed6::from_int(11_510), qty: 1_000 }],
            },
        },
        ScheduledEvent {
            timestamp_ns: t0 + 5_110_000_000,
            seq_id: 4,
            payload: EventPayload::ParentOrderSubmit {
                order: ParentOrder {
                    parent_id: "P-COLLAR".to_string(),
                    correlation_id: "CORR-COL".to_string(),
                    instrument: InstrumentId::new("AZN.L"),
                    side: Side::Buy,
                    target_qty: 100,
                    limit_price: Some(Fixed6::from_int(130)), // +13% above mid -> breaches 1% collar
                    reporting_ccy: Currency::GBP,
                    order_type: OrderType::Ioc,
                    is_short_sell: false,
                    created_ns: t0 + 5_110_000_000,
                    max_participation_bps: None,
                },
            },
        },
        // Activate kill switch -> next valid order rejected
        ScheduledEvent {
            timestamp_ns: t0 + 5_120_000_000,
            seq_id: 5,
            payload: EventPayload::KillSwitchToggle {
                active: true,
                reason: "manual risk halt".to_string(),
            },
        },
        ScheduledEvent {
            timestamp_ns: t0 + 5_130_000_000,
            seq_id: 6,
            payload: EventPayload::ParentOrderSubmit {
                order: ParentOrder {
                    parent_id: "P-KILL".to_string(),
                    correlation_id: "CORR-KILL".to_string(),
                    instrument: InstrumentId::new("AZN.L"),
                    side: Side::Buy,
                    target_qty: 100,
                    limit_price: Some(Fixed6::parse_exact("115.50").unwrap()),
                    reporting_ccy: Currency::GBP,
                    order_type: OrderType::Ioc,
                    is_short_sell: false,
                    created_ns: t0 + 5_130_000_000,
                    max_participation_bps: None,
                },
            },
        },
    ];

    let mut engine = SimulationEngine::new(cfg, RoutingMode::SmartNetPrice, instruments, venues);
    engine.load_events(&events);
    let out = engine.run();

    let p_fx = out.parent_summaries.iter().find(|p| p.parent_id == "P-STALE-FX").unwrap();
    assert_eq!(p_fx.filled_qty, 0);
    assert_eq!(p_fx.child_count, 0);

    let p_col = out.parent_summaries.iter().find(|p| p.parent_id == "P-COLLAR").unwrap();
    assert_eq!(p_col.state, ParentOrderState::Rejected);
    assert!(p_col.reject_reason.as_deref().unwrap_or("").contains("collar"));

    let p_kill = out.parent_summaries.iter().find(|p| p.parent_id == "P-KILL").unwrap();
    assert_eq!(p_kill.state, ParentOrderState::Rejected);
    assert!(p_kill.reject_reason.as_deref().unwrap_or("").contains("kill switch"));
}

#[test]
fn test_portfolio_fixture_sor_outperforms_baselines() {
    let config = load_sim_config(Path::new("configs/default_router.json")).unwrap();
    let venues = load_venues(Path::new("fixtures/venues.json")).unwrap();
    let instruments = load_instruments(Path::new("fixtures/instruments.json")).unwrap();
    let events = load_scenario_events(Path::new("fixtures/scenario_events.jsonl")).unwrap();

    let comp = run_baseline_comparison(&config, &instruments, &venues, &events);

    // SOR must fill 100% across all 4 multi-asset parent orders
    assert_eq!(comp.smart_router.total_filled_qty, comp.smart_router.total_target_qty);
    assert!((comp.smart_router.overall_fill_rate_pct - 100.0).abs() < 1e-6);

    // SOR must strictly beat NaiveBestPrice on overall fill rate AND average implementation shortfall
    assert!(
        comp.smart_router.overall_fill_rate_pct > comp.naive_best_price.overall_fill_rate_pct,
        "expected SOR fill rate {} > Naive {}",
        comp.smart_router.overall_fill_rate_pct,
        comp.naive_best_price.overall_fill_rate_pct
    );
    assert!(
        comp.smart_router.avg_impl_shortfall_bps < comp.naive_best_price.avg_impl_shortfall_bps,
        "expected SOR IS {} < Naive IS {}",
        comp.smart_router.avg_impl_shortfall_bps,
        comp.naive_best_price.avg_impl_shortfall_bps
    );

    // SOR must strictly beat SinglePrimaryVenue on average implementation shortfall & total fees
    assert!(
        comp.smart_router.avg_impl_shortfall_bps < comp.single_primary_venue.avg_impl_shortfall_bps,
        "expected SOR IS {} < SingleVenue IS {}",
        comp.smart_router.avg_impl_shortfall_bps,
        comp.single_primary_venue.avg_impl_shortfall_bps
    );

    // Verify quantity conservation invariant on every parent across all 3 strategies
    for run in [
        &comp.smart_router,
        &comp.naive_best_price,
        &comp.single_primary_venue,
    ] {
        for p in &run.parent_summaries {
            assert!(p.filled_qty + p.reserved_qty <= p.target_qty);
        }
    }
}

#[test]
fn test_asset_constraints_lot_fok_and_short_sell_filtering() {
    let (instruments, mut venues) = build_default_universe();
    // Disable short selling on CHIX
    if let Some(mut cap) = venues.get(&VenueId::new("CHIX")).cloned() {
        cap.allows_short_sell = false;
        venues.register(cap, VenueStatus::Open);
    }

    let t0 = 1_700_000_000_000_000_000u64;
    let events = vec![
        // FOK order on AZN.L: TRQX does NOT support FOK, CHIX prohibits short-sell -> ONLY XLON eligible!
        ScheduledEvent {
            timestamp_ns: t0,
            seq_id: 0,
            payload: EventPayload::BookSnapshot {
                venue: VenueId::new("TRQX"),
                instrument: InstrumentId::new("AZN.L"),
                seq: 1,
                bids: vec![PriceLevel { price: Fixed6::from_int(11_505), qty: 5_000 }],
                asks: vec![PriceLevel { price: Fixed6::from_int(11_510), qty: 5_000 }],
            },
        },
        ScheduledEvent {
            timestamp_ns: t0,
            seq_id: 1,
            payload: EventPayload::BookSnapshot {
                venue: VenueId::new("CHIX"),
                instrument: InstrumentId::new("AZN.L"),
                seq: 1,
                bids: vec![PriceLevel { price: Fixed6::from_int(11_504), qty: 5_000 }],
                asks: vec![PriceLevel { price: Fixed6::from_int(11_510), qty: 5_000 }],
            },
        },
        ScheduledEvent {
            timestamp_ns: t0,
            seq_id: 2,
            payload: EventPayload::BookSnapshot {
                venue: VenueId::new("XLON"),
                instrument: InstrumentId::new("AZN.L"),
                seq: 1,
                bids: vec![PriceLevel { price: Fixed6::from_int(11_500), qty: 5_000 }],
                asks: vec![PriceLevel { price: Fixed6::from_int(11_510), qty: 5_000 }],
            },
        },
        ScheduledEvent {
            timestamp_ns: t0 + 1_000_000,
            seq_id: 3,
            payload: EventPayload::ParentOrderSubmit {
                order: ParentOrder {
                    parent_id: "P-FOK-SHORT".to_string(),
                    correlation_id: "CORR-FOK-SHORT".to_string(),
                    instrument: InstrumentId::new("AZN.L"),
                    side: Side::Sell,
                    target_qty: 1_000,
                    limit_price: Some(Fixed6::parse_exact("114.90").unwrap()),
                    reporting_ccy: Currency::GBP,
                    order_type: OrderType::Fok,
                    is_short_sell: true,
                    created_ns: t0 + 1_000_000,
                    max_participation_bps: None,
                },
            },
        },
        // FX order with invalid non-lot quantity (10_500 vs lot_size 1_000) -> rejected by pre-trade risk
        ScheduledEvent {
            timestamp_ns: t0 + 2_000_000,
            seq_id: 4,
            payload: EventPayload::ParentOrderSubmit {
                order: ParentOrder {
                    parent_id: "P-BAD-LOT".to_string(),
                    correlation_id: "CORR-BAD-LOT".to_string(),
                    instrument: InstrumentId::new("EUR/GBP"),
                    side: Side::Buy,
                    target_qty: 10_500,
                    limit_price: Some(Fixed6::parse_exact("0.8600").unwrap()),
                    reporting_ccy: Currency::GBP,
                    order_type: OrderType::Ioc,
                    is_short_sell: false,
                    created_ns: t0 + 2_000_000,
                    max_participation_bps: None,
                },
            },
        },
    ];

    let mut engine =
        SimulationEngine::new(SimConfig::default(), RoutingMode::SmartNetPrice, instruments, venues);
    engine.load_events(&events);
    let out = engine.run();

    let p_fok = out
        .parent_summaries
        .iter()
        .find(|p| p.parent_id == "P-FOK-SHORT")
        .unwrap();
    assert_eq!(p_fok.filled_qty, 1_000);
    assert_eq!(p_fok.venue_splits.len(), 1);
    assert_eq!(p_fok.venue_splits[0].venue, VenueId::new("XLON"));

    let p_lot = out
        .parent_summaries
        .iter()
        .find(|p| p.parent_id == "P-BAD-LOT")
        .unwrap();
    assert_eq!(p_lot.state, ParentOrderState::Rejected);
    assert!(p_lot.reject_reason.as_deref().unwrap_or("").contains("lot_size"));
}

