//! Configuration loading from safe offline JSON files (zero secrets, explicit versioning).

use crate::domain::clock::NS_PER_US;
use crate::domain::instrument::{InstrumentRegistry, Isin, Mic, VenueFeeSchedule, VenueListing};
use crate::domain::money::{Bps, Currency, Fixed6};
use crate::engine::detector::DetectorConfig;
use crate::engine::execution::{ExecutionModelConfig, VenueLatencyProfile};
use crate::engine::risk::RiskConfig;
use crate::engine::simulator::SimulatorConfig;
use crate::io::json::parse_json;
use std::collections::HashMap;
use std::fs;
use std::path::Path;

pub fn load_config_from_file(path: &Path) -> Result<(SimulatorConfig, InstrumentRegistry), String> {
    let raw = fs::read_to_string(path)
        .map_err(|e| format!("Failed to read config '{}': {e}", path.display()))?;
    parse_config_json(&raw)
}

pub fn parse_config_json(raw: &str) -> Result<(SimulatorConfig, InstrumentRegistry), String> {
    let root = parse_json(raw)?;
    let config_version = root.get("config_version")?.as_str()?.to_string();
    let seed = root.get("seed")?.as_u64()?;
    let reporting_ccy = Currency::from_str_code(root.get("reporting_currency")?.as_str()?)?;

    // Registry: venue fee schedules & listings
    let mut registry = InstrumentRegistry::new();
    for sched in root.get("venue_fees")?.as_array()? {
        let mic = Mic::new(sched.get("mic")?.as_str()?)?;
        registry.register_fee_schedule(VenueFeeSchedule {
            mic,
            taker_fee_bps: parse_bps_decimal(sched.get("taker_fee_bps")?.as_num_str()?)?,
            maker_fee_bps: parse_bps_decimal(sched.get("maker_fee_bps")?.as_num_str()?)?,
            buy_tax_bps: parse_bps_decimal(sched.get("buy_tax_bps")?.as_num_str()?)?,
            fixed_clearing_fee_eur: Fixed6::parse_decimal(
                sched.get("fixed_clearing_fee_eur")?.as_num_str()?,
            )?,
            settlement_transfer_bps: parse_bps_decimal(
                sched.get("settlement_transfer_bps")?.as_num_str()?,
            )?,
        });
    }

    for inst in root.get("listings")?.as_array()? {
        registry.register_listing(VenueListing {
            isin: Isin::new(inst.get("isin")?.as_str()?)?,
            mic: Mic::new(inst.get("mic")?.as_str()?)?,
            local_symbol: inst.get("local_symbol")?.as_str()?.to_string(),
            quote_currency: Currency::from_str_code(inst.get("quote_currency")?.as_str()?)?,
            tick_size: Fixed6::parse_decimal(inst.get("tick_size")?.as_num_str()?)?,
            lot_size: inst.get("lot_size")?.as_i64()?,
            csd: inst.get("csd")?.as_str()?.to_string(),
        });
    }

    // Detector
    let det = root.get("detector")?;
    let detector = DetectorConfig {
        target_qty: det.get("target_qty")?.as_i64()?,
        min_qty: det.get("min_qty")?.as_i64()?,
        min_net_spread_bps: parse_bps_decimal(det.get("min_net_spread_bps")?.as_num_str()?)?,
        min_net_profit_eur: Fixed6::parse_decimal(det.get("min_net_profit_eur")?.as_num_str()?)?,
        max_quote_age_ns: det.get("max_quote_age_ms")?.as_u64()? * 1_000_000,
        max_fx_age_ns: det.get("max_fx_age_ms")?.as_u64()? * 1_000_000,
        reporting_currency: reporting_ccy,
    };

    // Execution & latency profiles
    let exe = root.get("execution")?;
    let mut latencies = HashMap::new();
    for lp in exe.get("venue_latencies")?.as_array()? {
        let mic = Mic::new(lp.get("mic")?.as_str()?)?;
        latencies.insert(
            mic.clone(),
            VenueLatencyProfile {
                mic,
                md_one_way_ns: lp.get("md_one_way_us")?.as_u64()? * NS_PER_US,
                order_one_way_ns: lp.get("order_one_way_us")?.as_u64()? * NS_PER_US,
                ack_one_way_ns: lp.get("ack_one_way_us")?.as_u64()? * NS_PER_US,
                jitter_ns: lp.get("jitter_us")?.as_u64()? * NS_PER_US,
                matching_engine_ns: lp.get("matching_engine_us")?.as_u64()? * NS_PER_US,
            },
        );
    }
    let default_latency = latencies
        .values()
        .next()
        .cloned()
        .unwrap_or_else(|| VenueLatencyProfile {
            mic: Mic("XLON".into()),
            md_one_way_ns: 250 * NS_PER_US,
            order_one_way_ns: 250 * NS_PER_US,
            ack_one_way_ns: 250 * NS_PER_US,
            jitter_ns: 30 * NS_PER_US,
            matching_engine_ns: 40 * NS_PER_US,
        });

    let execution = ExecutionModelConfig {
        latencies,
        default_latency,
        queue_erosion_pct_per_ms: exe.get("queue_erosion_pct_per_ms")?.as_f64()?,
        adverse_selection_bps_per_ms: exe.get("adverse_selection_bps_per_ms")?.as_f64()?,
        venue_reject_probability: exe.get("venue_reject_probability")?.as_f64()?,
    };

    // Risk controls
    let rsk = root.get("risk")?;
    let risk = RiskConfig {
        max_abs_inventory_shares: rsk.get("max_abs_inventory_shares")?.as_i64()?,
        max_gross_notional_eur: Fixed6::parse_decimal(
            rsk.get("max_gross_notional_eur")?.as_num_str()?,
        )?,
        max_drawdown_eur: Fixed6::parse_decimal(rsk.get("max_drawdown_eur")?.as_num_str()?)?,
        max_unwind_slippage_bps: parse_bps_decimal(
            rsk.get("max_unwind_slippage_bps")?.as_num_str()?,
        )?,
        max_unwind_retries: rsk.get("max_unwind_retries")?.as_u64()? as u32,
        unwind_retry_delay_ns: rsk.get("unwind_retry_delay_ms")?.as_u64()? * 1_000_000,
        entry_cooldown_ns: rsk.get("entry_cooldown_ms")?.as_u64()? * 1_000_000,
        reporting_currency: reporting_ccy,
        max_fx_age_ns: detector.max_fx_age_ns,
    };

    let sim_cfg = SimulatorConfig {
        config_version,
        seed,
        detector,
        execution,
        risk,
        capture_audit_log: true,
        measure_per_event_latency: false,
    };

    Ok((sim_cfg, registry))
}

/// Parse decimal basis points (e.g. "0.45" -> 45 hundredths of a bp, "2.5" -> 250).
pub fn parse_bps_decimal(s: &str) -> Result<Bps, String> {
    let f = Fixed6::parse_decimal(s)?;
    // Fixed6 is 10^-6; 1 bp = 100 hundredths. Dividing Fixed6 by 10_000 converts whole bps to hundredths.
    Ok(Bps::from_hundredths(f.micros() / 10_000))
}
