use std::collections::BTreeMap;

use crate::domain::book::Side;
use crate::domain::money::{Currency, Fixed6};
use crate::domain::order::ParentOrderState;
use crate::domain::venue::VenueId;
use crate::engine::router::{AuditRecord, ParentOrderLedger, RoutingMode};

#[derive(Debug, Clone)]
pub struct VenueFillBreakdown {
    pub venue: VenueId,
    pub filled_qty: u64,
    pub child_count: usize,
    pub gross_rep: Fixed6,
    pub fees_rep: Fixed6,
}

#[derive(Debug, Clone)]
pub struct ParentExecutionSummary {
    pub parent_id: String,
    pub correlation_id: String,
    pub instrument: String,
    pub side: Side,
    pub reporting_ccy: Currency,
    pub state: ParentOrderState,
    pub target_qty: u64,
    pub filled_qty: u64,
    pub reserved_qty: u64,
    pub fill_rate_pct: f64,
    pub waves: u32,
    pub child_count: usize,
    pub arrival_mid_rep: Option<Fixed6>,
    pub avg_gross_price_rep: Option<Fixed6>,
    pub avg_net_price_rep: Option<Fixed6>,
    pub total_gross_rep: Fixed6,
    pub total_fees_rep: Fixed6,
    pub total_net_notional_rep: Fixed6,
    /// Implementation shortfall in basis points relative to arrival mid (positive = cost, negative = price improvement).
    pub impl_shortfall_bps: Option<f64>,
    pub venue_splits: Vec<VenueFillBreakdown>,
    pub reject_reason: Option<String>,
}

impl ParentExecutionSummary {
    pub fn from_ledger(ledger: &ParentOrderLedger) -> Self {
        ledger.assert_invariants();
        let filled_qty = ledger.filled_qty();
        let reserved_qty = ledger.reserved_qty();
        let fill_rate_pct = if ledger.parent.target_qty == 0 {
            0.0
        } else {
            (filled_qty as f64) * 100.0 / (ledger.parent.target_qty as f64)
        };

        let avg_gross = ledger.avg_gross_price_rep();
        let avg_net = ledger.avg_net_price_rep();

        let impl_shortfall_bps = match (ledger.arrival_mid_rep, avg_net) {
            (Some(mid), Some(net)) if mid.0 > 0 => {
                let diff = match ledger.parent.side {
                    Side::Buy => (net.0 - mid.0) as f64,
                    Side::Sell => (mid.0 - net.0) as f64,
                };
                Some((diff / mid.0 as f64) * 10_000.0)
            }
            _ => None,
        };

        let mut by_venue: BTreeMap<VenueId, VenueFillBreakdown> = BTreeMap::new();
        for ch in &ledger.children {
            let entry = by_venue
                .entry(ch.venue.clone())
                .or_insert_with(|| VenueFillBreakdown {
                    venue: ch.venue.clone(),
                    filled_qty: 0,
                    child_count: 0,
                    gross_rep: Fixed6::ZERO,
                    fees_rep: Fixed6::ZERO,
                });
            entry.filled_qty += ch.filled_qty;
            entry.child_count += 1;
            entry.gross_rep = entry.gross_rep.saturating_add(ch.cum_gross_rep);
            entry.fees_rep = entry.fees_rep.saturating_add(ch.cum_fees_rep);
        }

        Self {
            parent_id: ledger.parent.parent_id.clone(),
            correlation_id: ledger.parent.correlation_id.clone(),
            instrument: ledger.parent.instrument.0.clone(),
            side: ledger.parent.side,
            reporting_ccy: ledger.parent.reporting_ccy,
            state: ledger.state,
            target_qty: ledger.parent.target_qty,
            filled_qty,
            reserved_qty,
            fill_rate_pct,
            waves: ledger.wave,
            child_count: ledger.children.len(),
            arrival_mid_rep: ledger.arrival_mid_rep,
            avg_gross_price_rep: avg_gross,
            avg_net_price_rep: avg_net,
            total_gross_rep: ledger.total_gross_rep(),
            total_fees_rep: ledger.total_fees_rep(),
            total_net_notional_rep: ledger.net_notional_rep(),
            impl_shortfall_bps,
            venue_splits: by_venue.into_values().collect(),
            reject_reason: ledger.reject_reason.clone(),
        }
    }
}

#[derive(Debug, Clone)]
pub struct SimulationOutput {
    pub config_version: String,
    pub mode: RoutingMode,
    pub events_processed: u64,
    pub parent_summaries: Vec<ParentExecutionSummary>,
    pub audit_log: Vec<AuditRecord>,
    pub total_target_qty: u64,
    pub total_filled_qty: u64,
    pub overall_fill_rate_pct: f64,
    pub total_fees_rep: Fixed6,
    pub avg_impl_shortfall_bps: f64,
}

#[derive(Debug, Clone)]
pub struct BaselineComparison {
    pub smart_router: SimulationOutput,
    pub naive_best_price: SimulationOutput,
    pub single_primary_venue: SimulationOutput,
}

#[derive(Debug, Clone)]
pub struct LatencyStats {
    pub samples: usize,
    pub min_ns: u64,
    pub p50_ns: u64,
    pub p95_ns: u64,
    pub p99_ns: u64,
    pub p999_ns: u64,
    pub max_ns: u64,
    pub mean_ns: f64,
}

impl LatencyStats {
    pub fn from_samples(mut samples: Vec<u64>) -> Self {
        if samples.is_empty() {
            return Self {
                samples: 0,
                min_ns: 0,
                p50_ns: 0,
                p95_ns: 0,
                p99_ns: 0,
                p999_ns: 0,
                max_ns: 0,
                mean_ns: 0.0,
            };
        }
        samples.sort_unstable();
        let n = samples.len();
        let pct = |p: f64| -> u64 {
            let idx = ((p / 100.0) * (n.saturating_sub(1) as f64)).round() as usize;
            samples[idx.min(n - 1)]
        };
        let sum: u128 = samples.iter().map(|&x| x as u128).sum();
        Self {
            samples: n,
            min_ns: samples[0],
            p50_ns: pct(50.0),
            p95_ns: pct(95.0),
            p99_ns: pct(99.0),
            p999_ns: pct(99.9),
            max_ns: samples[n - 1],
            mean_ns: (sum as f64) / (n as f64),
        }
    }
}
