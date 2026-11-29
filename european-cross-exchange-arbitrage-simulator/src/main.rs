use eu_arb_sim::engine::simulator::ArbitrageSimulator;
use eu_arb_sim::io::config::load_config_from_file;
use eu_arb_sim::io::fixtures::{
    generate_benchmark_feed, generate_xetr_chix_fragmented_fixture,
    generate_xlon_xams_dual_listing_fixture, load_ndjson_fixture, write_ndjson_fixture,
};
use eu_arb_sim::io::json::json_escape;
use eu_arb_sim::io::reporting::{
    latency_stats_json, print_demo_summary, print_failure_recovery_excerpt, print_sweep_table,
    render_latency_histogram_ascii, report_to_json, run_latency_sweep, sweep_to_json,
    write_text_file,
};
use std::env;
use std::path::PathBuf;
use std::process;

fn main() {
    let args: Vec<String> = env::args().collect();
    if args.len() < 2 {
        print_usage();
        process::exit(1);
    }

    let cmd = args[1].as_str();
    let res = match cmd {
        "demo" => cmd_demo(&args[2..]),
        "sweep" => cmd_sweep(&args[2..]),
        "bench" => cmd_bench(&args[2..]),
        "gen-fixtures" => cmd_gen_fixtures(&args[2..]),
        "-h" | "--help" | "help" => {
            print_usage();
            Ok(())
        }
        other => Err(format!("Unknown command '{other}'")),
    };

    if let Err(e) = res {
        eprintln!("Error: {e}");
        process::exit(1);
    }
}

fn print_usage() {
    println!("European Cross-Exchange Arbitrage Simulator (offline prototype)");
    println!("Usage:");
    println!("  eu-arb-sim demo         [--config configs/default_sim.json] [--fixture fixtures/xlon_xams_dual_listing.ndjson] [--out-json PATH]");
    println!("  eu-arb-sim sweep        [--config configs/default_sim.json] [--fixture fixtures/xlon_xams_dual_listing.ndjson] [--latencies-us 0,50,150,350,750,1500,3000,5000] [--out-json PATH]");
    println!("  eu-arb-sim bench        [--config configs/default_sim.json] [--records 100000] [--iterations 5] [--out-json PATH]");
    println!("  eu-arb-sim gen-fixtures [--out-dir fixtures]");
}

fn get_arg(args: &[String], flag: &str, default: &str) -> String {
    for i in 0..args.len() {
        if args[i] == flag && i + 1 < args.len() {
            return args[i + 1].clone();
        }
    }
    default.to_string()
}

fn get_opt_arg(args: &[String], flag: &str) -> Option<String> {
    for i in 0..args.len() {
        if args[i] == flag && i + 1 < args.len() {
            return Some(args[i + 1].clone());
        }
    }
    None
}

fn cmd_demo(args: &[String]) -> Result<(), String> {
    let config_path = PathBuf::from(get_arg(args, "--config", "configs/default_sim.json"));
    let fixture_path = PathBuf::from(get_arg(
        args,
        "--fixture",
        "fixtures/xlon_xams_dual_listing.ndjson",
    ));
    let (cfg, registry) = load_config_from_file(&config_path)?;
    let feed = load_ndjson_fixture(&fixture_path)?;
    let sim = ArbitrageSimulator::new(cfg, registry);
    let report = sim.run(&feed);
    let label = fixture_path.display().to_string();
    print_demo_summary(&report, &label);
    print_failure_recovery_excerpt(&report);

    if let Some(out) = get_opt_arg(args, "--out-json") {
        let json = report_to_json(&report, &label);
        write_text_file(&PathBuf::from(&out), &json)?;
        println!("\nWrote JSON report to {out}");
    }
    Ok(())
}

fn cmd_sweep(args: &[String]) -> Result<(), String> {
    let config_path = PathBuf::from(get_arg(args, "--config", "configs/default_sim.json"));
    let fixture_path = PathBuf::from(get_arg(
        args,
        "--fixture",
        "fixtures/xlon_xams_dual_listing.ndjson",
    ));
    let lat_str = get_arg(
        args,
        "--latencies-us",
        "0,50,150,350,750,1500,3000,5000",
    );
    let latencies_us: Vec<u64> = lat_str
        .split(',')
        .map(|s| {
            s.trim()
                .parse::<u64>()
                .map_err(|e| format!("Invalid latency '{s}': {e}"))
        })
        .collect::<Result<_, _>>()?;

    let (cfg, registry) = load_config_from_file(&config_path)?;
    let feed = load_ndjson_fixture(&fixture_path)?;
    let points = run_latency_sweep(&cfg, &registry, &feed, &latencies_us);
    let label = fixture_path.display().to_string();
    print_sweep_table(&points);

    if let Some(out) = get_opt_arg(args, "--out-json") {
        let json = sweep_to_json(&points, &label);
        write_text_file(&PathBuf::from(&out), &json)?;
        println!("Wrote sweep JSON to {out}");
    }
    Ok(())
}

fn cmd_bench(args: &[String]) -> Result<(), String> {
    let config_path = PathBuf::from(get_arg(args, "--config", "configs/default_sim.json"));
    let records: usize = get_arg(args, "--records", "100000")
        .parse()
        .map_err(|_| "Invalid --records")?;
    let iterations: usize = get_arg(args, "--iterations", "5")
        .parse()
        .map_err(|_| "Invalid --iterations")?;

    let (mut cfg, registry) = load_config_from_file(&config_path)?;
    cfg.capture_audit_log = false;
    let feed = generate_benchmark_feed(cfg.seed, records);

    // Warmup run (unmeasured throughput)
    let warmup_sim = ArbitrageSimulator::new(cfg.clone(), registry.clone());
    let _ = warmup_sim.run(&feed);

    // Throughput runs (no per-event Instant::now overhead)
    let mut throughputs = Vec::with_capacity(iterations);
    let mut last_events = 0u64;
    let mut last_wall_ns = 0u64;
    for _ in 0..iterations {
        let sim = ArbitrageSimulator::new(cfg.clone(), registry.clone());
        let rep = sim.run(&feed);
        throughputs.push(rep.events_per_sec);
        last_events = rep.total_events_processed;
        last_wall_ns = rep.wall_time_ns;
    }
    throughputs.sort_by(|a, b| a.partial_cmp(b).unwrap());
    let median_eps = throughputs[throughputs.len() / 2];
    let mean_eps = throughputs.iter().sum::<f64>() / (throughputs.len() as f64);

    // Dedicated per-event latency histogram pass on a 25,000-record slice
    let mut lat_cfg = cfg.clone();
    lat_cfg.measure_per_event_latency = true;
    let lat_feed = generate_benchmark_feed(cfg.seed, records.min(25_000));
    let lat_sim = ArbitrageSimulator::new(lat_cfg, registry);
    let lat_rep = lat_sim.run(&lat_feed);
    let s = &lat_rep.event_processing_ns_stats;

    println!("=============================================================================");
    println!("  THROUGHPUT & PER-EVENT PROCESSING LATENCY BENCHMARK");
    println!("=============================================================================");
    println!("  Workload         : {} synthetic dual-venue feed records -> {} sim events/run", feed.len(), last_events);
    println!("  Iterations       : {} measured (+ 1 warmup)", iterations);
    println!("  Median Throughput: {:.0} events/sec ({:.2} ms/run)", median_eps, last_wall_ns as f64 / 1_000_000.0);
    println!("  Mean Throughput  : {:.0} events/sec", mean_eps);
    println!("  Per-Event Latency (n={}): min={}ns  p50={}ns  p90={}ns  p95={}ns  p99={}ns  max={}ns  mean={:.1}ns",
        s.samples, s.min_ns, s.p50_ns, s.p90_ns, s.p95_ns, s.p99_ns, s.max_ns, s.mean_ns);
    println!("-----------------------------------------------------------------------------");
    print!(
        "{}",
        render_latency_histogram_ascii(
            "  Per-Event Processing Latency Histogram",
            &lat_rep.event_processing_samples_ns
        )
    );
    println!("=============================================================================");

    if let Some(out) = get_opt_arg(args, "--out-json") {
        let json = format!(
            "{{\n  \"feed_records\": {},\n  \"sim_events_per_run\": {},\n  \"iterations\": {},\n  \"median_events_per_sec\": {:.2},\n  \"mean_events_per_sec\": {:.2},\n  \"per_event_latency_ns\": {},\n  \"arch\": {},\n  \"os\": {}\n}}\n",
            feed.len(),
            last_events,
            iterations,
            median_eps,
            mean_eps,
            latency_stats_json(s),
            json_escape(env::consts::ARCH),
            json_escape(env::consts::OS),
        );
        write_text_file(&PathBuf::from(&out), &json)?;
        println!("Wrote benchmark JSON to {out}");
    }
    Ok(())
}

fn cmd_gen_fixtures(args: &[String]) -> Result<(), String> {
    let out_dir = PathBuf::from(get_arg(args, "--out-dir", "fixtures"));
    let f1 = generate_xlon_xams_dual_listing_fixture(20261015, 60);
    let p1 = out_dir.join("xlon_xams_dual_listing.ndjson");
    write_ndjson_fixture(&p1, &f1)?;

    let f2 = generate_xetr_chix_fragmented_fixture(20261015, 40);
    let p2 = out_dir.join("xetr_chix_fragmented.ndjson");
    write_ndjson_fixture(&p2, &f2)?;

    println!(
        "Generated fixtures: {} ({} records), {} ({} records)",
        p1.display(),
        f1.len(),
        p2.display(),
        f2.len()
    );
    Ok(())
}
