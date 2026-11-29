//! Structured reporting, latency sensitivity sweeps, ASCII latency histograms,
//! and throughput benchmarking with hardware & workload metadata.

use crate::domain::clock::{format_utc_ns, NS_PER_US};
use crate::domain::events::RawFeedRecord;
use crate::domain::instrument::InstrumentRegistry;
use crate::engine::simulator::{ArbitrageSimulator, LatencyStats, SimulationReport, SimulatorConfig};
use crate::io::json::json_escape;
use std::fs;
use std::path::Path;

#[derive(Debug, Clone)]
pub struct SweepPoint {
    pub one_way_latency_us: u64,
    pub report: SimulationReport,
}

pub fn run_latency_sweep(
    base_cfg: &SimulatorConfig,
    registry: &InstrumentRegistry,
    feed: &[RawFeedRecord],
    latencies_us: &[u64],
) -> Vec<SweepPoint> {
    let mut results = Vec::with_capacity(latencies_us.len());
    for &lat_us in latencies_us {
        let mut cfg = base_cfg.clone();
        cfg.capture_audit_log = false;
        cfg.execution = cfg
            .execution
            .with_uniform_one_way_latency_ns(lat_us * NS_PER_US);
        let sim = ArbitrageSimulator::new(cfg, registry.clone());
        let report = sim.run(feed);
        results.push(SweepPoint {
            one_way_latency_us: lat_us,
            report,
        });
    }
    results
}

pub fn print_demo_summary(report: &SimulationReport, fixture_label: &str) {
    println!("=============================================================================");
    println!("  EUROPEAN CROSS-EXCHANGE ARBITRAGE SIMULATOR — OFFLINE REPLAY REPORT");
    println!("=============================================================================");
    println!("  Fixture          : {fixture_label}");
    println!("  Config Version   : {}", report.config_version);
    println!("  Seed             : {}", report.seed);
    println!(
        "  Events Processed : {} ({} feed records) in {:.2} ms ({:.0} events/sec)",
        report.total_events_processed,
        report.feed_records_ingested,
        (report.wall_time_ns as f64) / 1_000_000.0,
        report.events_per_sec
    );
    println!("-----------------------------------------------------------------------------");
    println!("  FEED & DATA INTEGRITY");
    println!("    Sequence gaps detected         : {}", report.sequence_gaps_detected);
    println!("    Snapshot recoveries            : {}", report.snapshot_recoveries);
    println!("    Invalid-book rejections        : {}", report.invalid_book_rejections);
    println!("    Stale-quote rejections         : {}", report.stale_quote_rejections);
    println!(
        "    Headline(+) -> Net(-) rejected : {}",
        report.positive_headline_negative_net_count
    );
    println!("-----------------------------------------------------------------------------");
    println!("  EXECUTION & LEG-RISK CONTROLS");
    println!("    Executable signals detected    : {}", report.opportunities_detected);
    println!("    Two-leg attempts submitted     : {}", report.attempts_submitted);
    println!("    Cleanly hedged (both filled)   : {}", report.attempts_hedged_complete);
    println!("    Both legs unfilled (IOC/cancel): {}", report.attempts_both_unfilled);
    println!("    One-leg fill risk events       : {}", report.one_leg_events);
    println!("    Bounded unwind recoveries      : {}", report.successful_recoveries);
    println!("    Escalated recoveries           : {}", report.escalated_recoveries);
    println!("    Reconciliation gate blocks     : {}", report.reconciliation_blocks);
    println!("    Risk limit blocks              : {}", report.risk_limit_blocks);
    println!(
        "    Kill switch triggered          : {}{}",
        report.kill_switch_triggered,
        report
            .kill_switch_reason
            .as_ref()
            .map(|r| format!(" ({r})"))
            .unwrap_or_default()
    );
    println!(
        "    Ending |net inventory| (shares): {}",
        report.ending_abs_inventory_shares
    );
    println!("-----------------------------------------------------------------------------");
    println!("  PNL & COST ATTRIBUTION (EUR, exact Fixed6 arithmetic)");
    println!(
        "    Expected Headline Gross PnL    : {:>12} EUR",
        report.expected_gross_pnl_eur
    );
    println!(
        "    Expected Net PnL (pre-flight)  : {:>12} EUR",
        report.expected_net_pnl_eur
    );
    println!(
        "    Realized Net PnL (post-costs)  : {:>12} EUR",
        report.realized_net_pnl_eur
    );
    println!(
        "    Venue + Clearing + Settlement  : {:>12} EUR",
        report.total_fees_eur
    );
    println!(
        "    FX Conversion Half-Spread Cost : {:>12} EUR",
        report.total_fx_cost_eur
    );
    println!(
        "    Leg-Risk Unwind Cost           : {:>12} EUR",
        report.total_unwind_cost_eur
    );
    println!(
        "    Max Observed Drawdown          : {:>12} EUR",
        report.max_drawdown_eur
    );
    println!("-----------------------------------------------------------------------------");
    println!(
        "  ORDER ROUND-TRIP LATENCY (simulated, n={}): min={:.0}us  p50={:.0}us  p95={:.0}us  p99={:.0}us  max={:.0}us",
        report.order_rtt_stats.samples,
        report.order_rtt_stats.min_ns as f64 / 1_000.0,
        report.order_rtt_stats.p50_ns as f64 / 1_000.0,
        report.order_rtt_stats.p95_ns as f64 / 1_000.0,
        report.order_rtt_stats.p99_ns as f64 / 1_000.0,
        report.order_rtt_stats.max_ns as f64 / 1_000.0,
    );
    println!("=============================================================================");
    println!("  NOTE: Synthetic offline simulation only; not expected live trading returns.");
}

pub fn print_failure_recovery_excerpt(report: &SimulationReport) {
    println!("\n--- Key Failure & Recovery Audit Excerpt (correlation-ID linked) ---");
    let interesting = [
        "BOOK_GAP",
        "BOOK_RECOVERY",
        "ONE_LEG_RISK",
        "UNWIND_SUBMIT",
        "RECOVERY_ESCALATED",
    ];
    let mut shown = 0usize;
    for rec in &report.audit_log {
        if interesting.contains(&rec.category.as_str()) {
            let cid = rec
                .correlation_id
                .map(|c| c.to_string())
                .unwrap_or_else(|| "FEED-BOOK".into());
            println!(
                "  [{}] [{}] {:14} {}",
                format_utc_ns(rec.sim_ts_ns),
                cid,
                rec.category,
                rec.message
            );
            shown += 1;
            if shown >= 16 {
                break;
            }
        }
    }
}

pub fn print_sweep_table(points: &[SweepPoint]) {
    println!("=============================================================================================");
    println!("  LATENCY SENSITIVITY SWEEP (Uniform One-Way Latency vs Net Realized Arbitrage)");
    println!("=============================================================================================");
    println!(
        "  {:>9} | {:>8} | {:>6} | {:>7} | {:>8} | {:>12} | {:>12} | {:>10}",
        "1-Way(us)", "Attempts", "Hedged", "One-Leg", "Unfilled", "Exp GrossEUR", "Real Net EUR", "Unwind EUR"
    );
    println!("  ----------+----------+--------+---------+----------+--------------+--------------+-----------");
    for p in points {
        let r = &p.report;
        println!(
            "  {:>9} | {:>8} | {:>6} | {:>7} | {:>8} | {:>12.2} | {:>12.2} | {:>10.2}",
            p.one_way_latency_us,
            r.attempts_submitted,
            r.attempts_hedged_complete,
            r.one_leg_events,
            r.attempts_both_unfilled,
            r.expected_gross_pnl_eur.to_f64(),
            r.realized_net_pnl_eur.to_f64(),
            r.total_unwind_cost_eur.to_f64(),
        );
    }
    println!("=============================================================================================");
}

pub fn render_latency_histogram_ascii(title: &str, samples_ns: &[u64]) -> String {
    let buckets: &[(u64, &str)] = &[
        (100, "  0 - 100 ns"),
        (250, "100 - 250 ns"),
        (500, "250 - 500 ns"),
        (1_000, "500 - 1000ns"),
        (2_500, "1.0 - 2.5 us"),
        (5_000, "2.5 - 5.0 us"),
        (10_000, "5.0 - 10  us"),
        (u64::MAX, "    > 10  us"),
    ];
    let mut counts = vec![0usize; buckets.len()];
    for &s in samples_ns {
        for (i, &(upper, _)) in buckets.iter().enumerate() {
            if s <= upper {
                counts[i] += 1;
                break;
            }
        }
    }
    let max_count = counts.iter().copied().max().unwrap_or(1).max(1);
    let total = samples_ns.len().max(1);
    let mut out = String::new();
    out.push_str(&format!("{title} (n={})\n", samples_ns.len()));
    for (i, &(_, label)) in buckets.iter().enumerate() {
        let c = counts[i];
        let pct = (c as f64) * 100.0 / (total as f64);
        let bar_len = (c * 32) / max_count;
        let bar: String = "#".repeat(bar_len);
        out.push_str(&format!("  {label} | {bar:<32} | {c:>7} ({pct:5.2}%)\n"));
    }
    out
}

pub fn report_to_json(report: &SimulationReport, fixture_label: &str) -> String {
    format!(
        concat!(
            "{{\n",
            "  \"fixture\": {},\n",
            "  \"config_version\": {},\n",
            "  \"seed\": {},\n",
            "  \"feed_records_ingested\": {},\n",
            "  \"total_events_processed\": {},\n",
            "  \"wall_time_ns\": {},\n",
            "  \"events_per_sec\": {:.2},\n",
            "  \"sequence_gaps_detected\": {},\n",
            "  \"snapshot_recoveries\": {},\n",
            "  \"stale_quote_rejections\": {},\n",
            "  \"invalid_book_rejections\": {},\n",
            "  \"positive_headline_negative_net_count\": {},\n",
            "  \"opportunities_detected\": {},\n",
            "  \"attempts_submitted\": {},\n",
            "  \"attempts_hedged_complete\": {},\n",
            "  \"attempts_both_unfilled\": {},\n",
            "  \"one_leg_events\": {},\n",
            "  \"successful_recoveries\": {},\n",
            "  \"escalated_recoveries\": {},\n",
            "  \"risk_limit_blocks\": {},\n",
            "  \"reconciliation_blocks\": {},\n",
            "  \"kill_switch_triggered\": {},\n",
            "  \"ending_abs_inventory_shares\": {},\n",
            "  \"expected_gross_pnl_eur\": {:.6},\n",
            "  \"expected_net_pnl_eur\": {:.6},\n",
            "  \"realized_net_pnl_eur\": {:.6},\n",
            "  \"total_fees_eur\": {:.6},\n",
            "  \"total_fx_cost_eur\": {:.6},\n",
            "  \"total_unwind_cost_eur\": {:.6},\n",
            "  \"max_drawdown_eur\": {:.6},\n",
            "  \"order_rtt_ns\": {}\n",
            "}}"
        ),
        json_escape(fixture_label),
        json_escape(&report.config_version),
        report.seed,
        report.feed_records_ingested,
        report.total_events_processed,
        report.wall_time_ns,
        report.events_per_sec,
        report.sequence_gaps_detected,
        report.snapshot_recoveries,
        report.stale_quote_rejections,
        report.invalid_book_rejections,
        report.positive_headline_negative_net_count,
        report.opportunities_detected,
        report.attempts_submitted,
        report.attempts_hedged_complete,
        report.attempts_both_unfilled,
        report.one_leg_events,
        report.successful_recoveries,
        report.escalated_recoveries,
        report.risk_limit_blocks,
        report.reconciliation_blocks,
        report.kill_switch_triggered,
        report.ending_abs_inventory_shares,
        report.expected_gross_pnl_eur.to_f64(),
        report.expected_net_pnl_eur.to_f64(),
        report.realized_net_pnl_eur.to_f64(),
        report.total_fees_eur.to_f64(),
        report.total_fx_cost_eur.to_f64(),
        report.total_unwind_cost_eur.to_f64(),
        report.max_drawdown_eur.to_f64(),
        latency_stats_json(&report.order_rtt_stats)
    )
}

pub fn latency_stats_json(s: &LatencyStats) -> String {
    format!(
        "{{\"samples\":{},\"min_ns\":{},\"p50_ns\":{},\"p90_ns\":{},\"p95_ns\":{},\"p99_ns\":{},\"max_ns\":{},\"mean_ns\":{:.2}}}",
        s.samples, s.min_ns, s.p50_ns, s.p90_ns, s.p95_ns, s.p99_ns, s.max_ns, s.mean_ns
    )
}

pub fn sweep_to_json(points: &[SweepPoint], fixture_label: &str) -> String {
    let items: Vec<String> = points
        .iter()
        .map(|p| {
            format!(
                "  {{\"one_way_latency_us\": {}, \"report\": {}}}",
                p.one_way_latency_us,
                report_to_json(&p.report, fixture_label).replace('\n', "\n  ")
            )
        })
        .collect();
    format!(
        "{{\n  \"fixture\": {},\n  \"points\": [\n{}\n  ]\n}}\n",
        json_escape(fixture_label),
        items.join(",\n")
    )
}

pub fn write_text_file(path: &Path, content: &str) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|e| format!("Failed creating dir: {e}"))?;
    }
    fs::write(path, content).map_err(|e| format!("Failed writing '{}': {e}", path.display()))
}
