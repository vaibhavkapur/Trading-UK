use std::env;
use std::fs;
use std::path::PathBuf;
use std::time::Instant;

use masor::domain::book::{PriceLevel, Side};
use masor::domain::events::{EventPayload, ScheduledEvent};
use masor::domain::instrument::InstrumentId;
use masor::domain::money::{Currency, Fixed6, FxQuote};
use masor::domain::order::ParentOrder;
use masor::domain::venue::{OrderType, VenueId, VenueStatus};
use masor::engine::metrics::{BaselineComparison, LatencyStats};
use masor::engine::router::RoutingMode;
use masor::engine::simulator::{
    FaultInjection, SimConfig, SimulationEngine, run_baseline_comparison,
};
use masor::io::fixtures::{
    build_default_universe, comparison_to_json, load_instruments, load_scenario_events,
    load_sim_config, load_venues, sim_output_to_json,
};

fn main() {
    let args: Vec<String> = env::args().collect();
    let cmd = args.get(1).map(|s| s.as_str()).unwrap_or("demo");

    match cmd {
        "demo" => cmd_demo(&args[2..]),
        "failure-demo" => cmd_failure_demo(&args[2..]),
        "bench" => cmd_bench(&args[2..]),
        "-h" | "--help" | "help" => print_help(),
        other => {
            eprintln!("Unknown command: {other}");
            print_help();
            std::process::exit(2);
        }
    }
}

fn print_help() {
    println!(
        "masor-cli — Multi-Asset Smart Order Router (Offline Simulation)\n\n\
         USAGE:\n  \
           masor-cli demo [--config configs/default_router.json] [--fixtures fixtures] [--json-out out/demo_report.json]\n  \
           masor-cli failure-demo [--json-out out/failure_report.json]\n  \
           masor-cli bench [--orders 5000] [--iterations 5]\n"
    );
}

fn find_arg(args: &[String], flag: &str) -> Option<String> {
    args.windows(2)
        .find(|w| w[0] == flag)
        .map(|w| w[1].clone())
}

fn cmd_demo(args: &[String]) {
    let config_path = PathBuf::from(
        find_arg(args, "--config").unwrap_or_else(|| "configs/default_router.json".to_string()),
    );
    let fixtures_dir = PathBuf::from(
        find_arg(args, "--fixtures").unwrap_or_else(|| "fixtures".to_string()),
    );
    let json_out = find_arg(args, "--json-out");

    let config = load_sim_config(&config_path).unwrap_or_else(|e| {
        eprintln!("Config error: {e}");
        std::process::exit(1);
    });
    let venues = load_venues(&fixtures_dir.join("venues.json")).unwrap_or_else(|e| {
        eprintln!("Venues fixture error: {e}");
        std::process::exit(1);
    });
    let instruments =
        load_instruments(&fixtures_dir.join("instruments.json")).unwrap_or_else(|e| {
            eprintln!("Instruments fixture error: {e}");
            std::process::exit(1);
        });
    let events = load_scenario_events(&fixtures_dir.join("scenario_events.jsonl"))
        .unwrap_or_else(|e| {
            eprintln!("Scenario events error: {e}");
            std::process::exit(1);
        });

    let comp = run_baseline_comparison(&config, &instruments, &venues, &events);
    print_comparison(&comp);

    if let Some(out_path) = json_out {
        let p = PathBuf::from(&out_path);
        if let Some(parent) = p.parent() {
            let _ = fs::create_dir_all(parent);
        }
        let json = comparison_to_json(&comp);
        fs::write(&p, json).unwrap_or_else(|e| {
            eprintln!("Failed to write JSON report {}: {e}", p.display());
            std::process::exit(1);
        });
        println!("\nSaved structured JSON report -> {}", p.display());
    }
}

fn print_comparison(comp: &BaselineComparison) {
    println!("================================================================================");
    println!(" Multi-Asset Smart Order Router — Offline Portfolio Simulation & Baseline Study");
    println!(" Config Version: {}", comp.smart_router.config_version);
    println!("================================================================================\n");

    println!("1) Per-Parent Smart Order Router (SMART_NET_PRICE) Execution Breakdown:");
    println!(
        "{:<12} {:<14} {:<5} {:>9} {:>9} {:>7} {:>12} {:>10} {:>10}",
        "ParentID", "Instrument", "Side", "Target", "Filled", "Fill%", "AvgNet(Rep)", "Fees(Rep)", "IS(bps)"
    );
    println!("{}", "-".repeat(96));
    for p in &comp.smart_router.parent_summaries {
        let avg_net = p
            .avg_net_price_rep
            .map(|v| format!("{:.4}", v.to_f64()))
            .unwrap_or_else(|| "N/A".to_string());
        let is_bps = p
            .impl_shortfall_bps
            .map(|v| format!("{:+.2}", v))
            .unwrap_or_else(|| "N/A".to_string());
        println!(
            "{:<12} {:<14} {:<5} {:>9} {:>9} {:>6.1}% {:>12} {:>10.4} {:>10}",
            p.parent_id,
            p.instrument,
            p.side.as_str(),
            p.target_qty,
            p.filled_qty,
            p.fill_rate_pct,
            avg_net,
            p.total_fees_rep.to_f64(),
            is_bps
        );
        let splits: Vec<String> = p
            .venue_splits
            .iter()
            .map(|s| format!("{}:{} ({:.2} fee)", s.venue, s.filled_qty, s.fees_rep.to_f64()))
            .collect();
        println!("   └─ Venue split [{}]: {}", p.reporting_ccy, splits.join(" | "));
    }

    println!("\n2) Strategy Comparison (Identical Event Replay across All 3 Modes):");
    println!(
        "{:<22} {:>10} {:>10} {:>8} {:>12} {:>14}",
        "Strategy", "TargetQty", "FilledQty", "Fill%", "TotalFees", "AvgIS(bps)"
    );
    println!("{}", "-".repeat(82));
    for s in [
        &comp.smart_router,
        &comp.naive_best_price,
        &comp.single_primary_venue,
    ] {
        println!(
            "{:<22} {:>10} {:>10} {:>7.2}% {:>12.4} {:>+14.2}",
            s.mode.as_str(),
            s.total_target_qty,
            s.total_filled_qty,
            s.overall_fill_rate_pct,
            s.total_fees_rep.to_f64(),
            s.avg_impl_shortfall_bps
        );
    }

    println!("\n3) Per-Parent Net Execution Price & Fill Rate Comparison:");
    for idx in 0..comp.smart_router.parent_summaries.len() {
        let sor = &comp.smart_router.parent_summaries[idx];
        let naive = &comp.naive_best_price.parent_summaries[idx];
        let single = &comp.single_primary_venue.parent_summaries[idx];
        println!(
            "  {} ({} {} {} {}):",
            sor.parent_id, sor.side, sor.target_qty, sor.instrument, sor.reporting_ccy
        );
        println!(
            "    SMART_NET_PRICE      : fill={:6.2}% | avg_net={:>10} | fees={:>8.4} | IS={:>7} bps",
            sor.fill_rate_pct,
            sor.avg_net_price_rep.map(|v| format!("{:.5}", v.to_f64())).unwrap_or_else(|| "N/A".into()),
            sor.total_fees_rep.to_f64(),
            sor.impl_shortfall_bps.map(|v| format!("{:+.2}", v)).unwrap_or_else(|| "N/A".into()),
        );
        println!(
            "    NAIVE_BEST_PRICE     : fill={:6.2}% | avg_net={:>10} | fees={:>8.4} | IS={:>7} bps",
            naive.fill_rate_pct,
            naive.avg_net_price_rep.map(|v| format!("{:.5}", v.to_f64())).unwrap_or_else(|| "N/A".into()),
            naive.total_fees_rep.to_f64(),
            naive.impl_shortfall_bps.map(|v| format!("{:+.2}", v)).unwrap_or_else(|| "N/A".into()),
        );
        println!(
            "    SINGLE_PRIMARY_VENUE : fill={:6.2}% | avg_net={:>10} | fees={:>8.4} | IS={:>7} bps",
            single.fill_rate_pct,
            single.avg_net_price_rep.map(|v| format!("{:.5}", v.to_f64())).unwrap_or_else(|| "N/A".into()),
            single.total_fees_rep.to_f64(),
            single.impl_shortfall_bps.map(|v| format!("{:+.2}", v)).unwrap_or_else(|| "N/A".into()),
        );
    }
}

fn cmd_failure_demo(args: &[String]) {
    let json_out = find_arg(args, "--json-out");
    let (instruments, venues) = build_default_universe();
    let mut cfg = SimConfig::default();
    cfg.risk_config.ack_timeout_us = 25_000; // 25 ms
    cfg.fault_injection = FaultInjection {
        drop_ack_venue: Some(VenueId::new("CHIX")),
        drop_ack_wave: 1,
        reconciliation_delay_us: 30_000, // 30 ms after timeout
        reconciled_fill_pct: 50,         // drop-copy reveals 50% filled, 50% canceled
        force_reject_venue: None,
        force_reject_wave: 0,
    };

    let t0 = 1_700_000_000_000_000_000u64;
    let events = vec![
        ScheduledEvent {
            timestamp_ns: t0,
            seq_id: 0,
            payload: EventPayload::FxUpdate {
                quote: FxQuote {
                    base: Currency::GBP,
                    quote: Currency::EUR,
                    bid: Fixed6::parse_exact("1.1700").unwrap(),
                    ask: Fixed6::parse_exact("1.1710").unwrap(),
                    timestamp_ns: t0,
                },
            },
        },
        // Initial snapshots on 3 UK venues
        ScheduledEvent {
            timestamp_ns: t0 + 1_000_000,
            seq_id: 1,
            payload: EventPayload::BookSnapshot {
                venue: VenueId::new("XLON"),
                instrument: InstrumentId::new("AZN.L"),
                seq: 1,
                bids: vec![PriceLevel { price: Fixed6::from_int(11_495), qty: 5_000 }],
                asks: vec![
                    PriceLevel { price: Fixed6::from_int(11_502), qty: 3_000 },
                    PriceLevel { price: Fixed6::from_int(11_505), qty: 5_000 },
                ],
            },
        },
        ScheduledEvent {
            timestamp_ns: t0 + 1_000_000,
            seq_id: 2,
            payload: EventPayload::BookSnapshot {
                venue: VenueId::new("CHIX"),
                instrument: InstrumentId::new("AZN.L"),
                seq: 1,
                bids: vec![PriceLevel { price: Fixed6::from_int(11_496), qty: 4_000 }],
                asks: vec![
                    PriceLevel { price: Fixed6::from_int(11_500), qty: 4_000 },
                    PriceLevel { price: Fixed6::from_int(11_504), qty: 3_000 },
                ],
            },
        },
        ScheduledEvent {
            timestamp_ns: t0 + 1_000_000,
            seq_id: 3,
            payload: EventPayload::BookSnapshot {
                venue: VenueId::new("TRQX"),
                instrument: InstrumentId::new("AZN.L"),
                seq: 1,
                bids: vec![PriceLevel { price: Fixed6::from_int(11_495), qty: 4_000 }],
                asks: vec![
                    PriceLevel { price: Fixed6::from_int(11_501), qty: 4_000 },
                    PriceLevel { price: Fixed6::from_int(11_504), qty: 4_000 },
                ],
            },
        },
        // Fault 1: TRQX experiences a sequence gap (seq 5 instead of 2) -> book invalidated!
        ScheduledEvent {
            timestamp_ns: t0 + 2_000_000,
            seq_id: 4,
            payload: EventPayload::BookDelta {
                venue: VenueId::new("TRQX"),
                instrument: InstrumentId::new("AZN.L"),
                seq: 5,
                side: Side::Sell,
                price: Fixed6::from_int(11_501),
                qty: 3_500,
            },
        },
        // Parent order arrives while TRQX is Desynced -> routes only to CHIX + XLON.
        // Fault 2: CHIX drops its ack -> enters UNCERTAIN -> failover blocked!
        ScheduledEvent {
            timestamp_ns: t0 + 3_000_000,
            seq_id: 5,
            payload: EventPayload::ParentOrderSubmit {
                order: ParentOrder {
                    parent_id: "P-FAIL-001".to_string(),
                    correlation_id: "CORR-FAIL-001".to_string(),
                    instrument: InstrumentId::new("AZN.L"),
                    side: Side::Buy,
                    target_qty: 7_000,
                    limit_price: Some(Fixed6::parse_exact("115.20").unwrap()),
                    reporting_ccy: Currency::GBP,
                    order_type: OrderType::Ioc,
                    is_short_sell: false,
                    created_ns: t0 + 3_000_000,
                    max_participation_bps: None,
                },
            },
        },
        // Recovery 1: TRQX recovers via authoritative snapshot at t0 + 10ms (before reconciliation resolves CHIX!)
        ScheduledEvent {
            timestamp_ns: t0 + 10_000_000,
            seq_id: 6,
            payload: EventPayload::BookSnapshot {
                venue: VenueId::new("TRQX"),
                instrument: InstrumentId::new("AZN.L"),
                seq: 6,
                bids: vec![PriceLevel { price: Fixed6::from_int(11_495), qty: 4_000 }],
                asks: vec![
                    PriceLevel { price: Fixed6::from_int(11_501), qty: 4_000 },
                    PriceLevel { price: Fixed6::from_int(11_504), qty: 4_000 },
                ],
            },
        },
        // Also test VenueStatusChange: XLON halts briefly then reopens
        ScheduledEvent {
            timestamp_ns: t0 + 12_000_000,
            seq_id: 7,
            payload: EventPayload::VenueStatusChange {
                venue: VenueId::new("XLON"),
                status: VenueStatus::Halted,
                reason: "volatility auction pause".to_string(),
            },
        },
    ];

    let mut engine = SimulationEngine::new(cfg, RoutingMode::SmartNetPrice, instruments, venues);
    engine.load_events(&events);
    let out = engine.run();

    println!("================================================================================");
    println!(" Failure & Recovery Scenario (Sequence Gap + Ack Timeout + Reconciliation Gate)");
    println!("================================================================================");
    for p in &out.parent_summaries {
        println!(
            "Parent {}: state={} filled={}/{} ({:.2}%) waves={} children={} avg_net={:?} GBP",
            p.parent_id,
            p.state.as_str(),
            p.filled_qty,
            p.target_qty,
            p.fill_rate_pct,
            p.waves,
            p.child_count,
            p.avg_net_price_rep.map(|v| v.to_string())
        );
        for s in &p.venue_splits {
            println!(
                "  Venue {:<5}: filled={} children={} gross={:.2} fees={:.4}",
                s.venue,
                s.filled_qty,
                s.child_count,
                s.gross_rep.to_f64(),
                s.fees_rep.to_f64()
            );
        }
    }
    println!("\nAudit Trail (Correlation ID + Event Progression):");
    for rec in &out.audit_log {
        let rel_ms = (rec.timestamp_ns.saturating_sub(t0)) as f64 / 1_000_000.0;
        println!(
            "  +{:6.2} ms | {} | {:<32} | {}",
            rel_ms, rec.correlation_id, rec.event_type, rec.detail
        );
    }

    if let Some(out_path) = json_out {
        let p = PathBuf::from(&out_path);
        if let Some(parent) = p.parent() {
            let _ = fs::create_dir_all(parent);
        }
        fs::write(&p, sim_output_to_json(&out)).expect("write failure report json");
        println!("\nSaved failure/recovery JSON report -> {}", p.display());
    }
}

fn cmd_bench(args: &[String]) {
    let orders: usize = find_arg(args, "--orders")
        .and_then(|s| s.parse().ok())
        .unwrap_or(5_000);
    let iterations: usize = find_arg(args, "--iterations")
        .and_then(|s| s.parse().ok())
        .unwrap_or(5);

    let (instruments, venues) = build_default_universe();
    let cfg = SimConfig::default();

    let mut events_per_sec = Vec::with_capacity(iterations);
    let mut orders_per_sec = Vec::with_capacity(iterations);
    let mut decision_latencies_ns = Vec::with_capacity(orders);

    let t0 = 1_700_000_000_000_000_000u64;
    let mut total_events_per_run = 0u64;

    for iter in 0..iterations {
        let mut engine = SimulationEngine::new(
            cfg.clone(),
            RoutingMode::SmartNetPrice,
            instruments.clone(),
            venues.clone(),
        );
        // Seed FX + 3 fresh books
        engine.fx_book.upsert(FxQuote {
            base: Currency::GBP,
            quote: Currency::EUR,
            bid: Fixed6::parse_exact("1.1700").unwrap(),
            ask: Fixed6::parse_exact("1.1710").unwrap(),
            timestamp_ns: t0,
        });

        let mut base_events = Vec::with_capacity(orders * 4 + 4);
        for (idx, (v, px)) in [("XLON", 11_502), ("CHIX", 11_500), ("TRQX", 11_501)]
            .iter()
            .enumerate()
        {
            base_events.push(ScheduledEvent {
                timestamp_ns: t0,
                seq_id: idx as u64,
                payload: EventPayload::BookSnapshot {
                    venue: VenueId::new(*v),
                    instrument: InstrumentId::new("AZN.L"),
                    seq: 1,
                    bids: vec![PriceLevel { price: Fixed6::from_int(11_495), qty: 100_000 }],
                    asks: vec![
                        PriceLevel { price: Fixed6::from_int(*px), qty: 1_000_000 },
                        PriceLevel { price: Fixed6::from_int(*px + 2), qty: 1_000_000 },
                    ],
                },
            });
        }

        for i in 0..orders {
            let ts = t0 + ((i as u64) + 1) * 100_000; // every 100 us
            // Refresh books periodically so they stay fresh
            if i % 10 == 0 {
                for (v, px) in [("XLON", 11_502), ("CHIX", 11_500), ("TRQX", 11_501)] {
                    base_events.push(ScheduledEvent {
                        timestamp_ns: ts.saturating_sub(1_000),
                        seq_id: 0,
                        payload: EventPayload::BookSnapshot {
                            venue: VenueId::new(v),
                            instrument: InstrumentId::new("AZN.L"),
                            seq: (i as u64) + 2,
                            bids: vec![PriceLevel { price: Fixed6::from_int(11_495), qty: 50_000 }],
                            asks: vec![
                                PriceLevel { price: Fixed6::from_int(px), qty: 2_000 },
                                PriceLevel { price: Fixed6::from_int(px + 2), qty: 5_000 },
                            ],
                        },
                    });
                }
            }
            base_events.push(ScheduledEvent {
                timestamp_ns: ts,
                seq_id: 0,
                payload: EventPayload::ParentOrderSubmit {
                    order: ParentOrder {
                        parent_id: format!("B-{i:06}"),
                        correlation_id: format!("CORR-B-{i:06}"),
                        instrument: InstrumentId::new("AZN.L"),
                        side: Side::Buy,
                        target_qty: 1_500,
                        limit_price: Some(Fixed6::parse_exact("115.20").unwrap()),
                        reporting_ccy: Currency::GBP,
                        order_type: OrderType::Ioc,
                        is_short_sell: false,
                        created_ns: ts,
                        max_participation_bps: None,
                    },
                },
            });
        }

        engine.load_events(&base_events);
        let start = Instant::now();
        let out = engine.run();
        let elapsed = start.elapsed();

        total_events_per_run = out.events_processed;
        let secs = elapsed.as_secs_f64();
        events_per_sec.push((out.events_processed as f64) / secs);
        orders_per_sec.push((orders as f64) / secs);

        // Measure direct per-parent routing decision latency on final iteration
        if iter + 1 == iterations {
            let mut single_engine = SimulationEngine::new(
                cfg.clone(),
                RoutingMode::SmartNetPrice,
                instruments.clone(),
                venues.clone(),
            );
            single_engine.fx_book.upsert(FxQuote {
                base: Currency::GBP,
                quote: Currency::EUR,
                bid: Fixed6::parse_exact("1.1700").unwrap(),
                ask: Fixed6::parse_exact("1.1710").unwrap(),
                timestamp_ns: t0,
            });
            for (v, px) in [("XLON", 11_502), ("CHIX", 11_500), ("TRQX", 11_501)] {
                let mut ob = masor::domain::book::OrderBook::new(
                    VenueId::new(v),
                    InstrumentId::new("AZN.L"),
                    Currency::GBX,
                );
                ob.apply_snapshot(
                    1,
                    t0,
                    &[PriceLevel { price: Fixed6::from_int(11_495), qty: 5_000 }],
                    &[
                        PriceLevel { price: Fixed6::from_int(px), qty: 800 },
                        PriceLevel { price: Fixed6::from_int(px + 2), qty: 2_000 },
                        PriceLevel { price: Fixed6::from_int(px + 4), qty: 4_000 },
                    ],
                );
                single_engine
                    .router_books
                    .insert((VenueId::new(v), InstrumentId::new("AZN.L")), ob);
            }
            for i in 0..orders {
                let parent = ParentOrder {
                    parent_id: format!("L-{i:06}"),
                    correlation_id: format!("CORR-L-{i:06}"),
                    instrument: InstrumentId::new("AZN.L"),
                    side: Side::Buy,
                    target_qty: 2_500,
                    limit_price: Some(Fixed6::parse_exact("115.20").unwrap()),
                    reporting_ccy: Currency::GBP,
                    order_type: OrderType::Ioc,
                    is_short_sell: false,
                    created_ns: t0 + 1_000,
                    max_participation_bps: None,
                };
                let t_dec = Instant::now();
                let _ = single_engine.router.submit_parent_order(
                    parent,
                    &single_engine.instruments,
                    &single_engine.venues,
                    &single_engine.router_books,
                    &single_engine.fx_book,
                    t0 + 1_000,
                );
                decision_latencies_ns.push(t_dec.elapsed().as_nanos() as u64);
            }
        }
    }

    events_per_sec.sort_by(|a, b| a.partial_cmp(b).unwrap());
    orders_per_sec.sort_by(|a, b| a.partial_cmp(b).unwrap());
    let med_ev = events_per_sec[iterations / 2];
    let med_ord = orders_per_sec[iterations / 2];
    let stats = LatencyStats::from_samples(decision_latencies_ns);

    println!("================================================================================");
    println!(" Multi-Asset Smart Order Router — Measured Throughput & Latency Benchmark");
    println!("================================================================================");
    println!("Workload          : {} parent orders x 3 venues ({} sim events/run), {} iterations", orders, total_events_per_run, iterations);
    println!("Median throughput : {:.0} sim events/sec | {:.0} parent orders/sec", med_ev, med_ord);
    println!("Routing decision latency ({} samples, 3-venue L2 depth walk + FX + fees + risk):", stats.samples);
    println!("  min  : {:>6} ns", stats.min_ns);
    println!("  p50  : {:>6} ns", stats.p50_ns);
    println!("  p95  : {:>6} ns", stats.p95_ns);
    println!("  p99  : {:>6} ns", stats.p99_ns);
    println!("  p99.9: {:>6} ns", stats.p999_ns);
    println!("  max  : {:>6} ns", stats.max_ns);
    println!("  mean : {:>6.1} ns", stats.mean_ns);
}
