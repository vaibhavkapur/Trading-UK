//! Venue matching engine and two-leg execution simulator modeling:
//! - Asymmetric per-venue network latency (market data, order entry, execution ack) + jitter
//! - FIFO queue competition and liquidity depletion during order flight
//! - Independent leg fills, partial fills, cancellations, and adverse selection

use crate::domain::book::{OrderBook, Side};
use crate::domain::clock::DeterministicRng;
use crate::domain::events::{
    ExecutionReport, OrderRequest, OrderSide, OrderStatus, TimeInForce,
};
use crate::domain::instrument::Mic;
use crate::domain::money::{Bps, Fixed6, Qty, RoundingMode};
use std::collections::HashMap;

#[derive(Debug, Clone)]
pub struct VenueLatencyProfile {
    pub mic: Mic,
    /// One-way market data propagation latency from venue matching engine to strategy host (ns).
    pub md_one_way_ns: u64,
    /// One-way order entry latency from strategy host to venue matching engine (ns).
    pub order_one_way_ns: u64,
    /// One-way execution report latency back to strategy host (ns).
    pub ack_one_way_ns: u64,
    /// Uniform jitter half-range added deterministically via PRNG (ns).
    pub jitter_ns: u64,
    /// Matching engine internal processing latency (ns).
    pub matching_engine_ns: u64,
}

impl VenueLatencyProfile {
    pub fn sample_md_latency(&self, rng: &mut DeterministicRng) -> u64 {
        self.md_one_way_ns + rng.next_bounded(self.jitter_ns.saturating_add(1))
    }

    pub fn sample_order_latency(&self, rng: &mut DeterministicRng) -> u64 {
        self.order_one_way_ns
            + self.matching_engine_ns
            + rng.next_bounded(self.jitter_ns.saturating_add(1))
    }

    pub fn sample_ack_latency(&self, rng: &mut DeterministicRng) -> u64 {
        self.ack_one_way_ns + rng.next_bounded(self.jitter_ns.saturating_add(1))
    }
}

#[derive(Debug, Clone)]
pub struct ExecutionModelConfig {
    /// Per-venue network & matching latencies.
    pub latencies: HashMap<Mic, VenueLatencyProfile>,
    /// Default fallback latency if a MIC has no explicit override.
    pub default_latency: VenueLatencyProfile,
    /// Fraction of touch liquidity lost to faster competing arbitrageurs per millisecond of total reaction latency
    /// (in hundredths of a percent; e.g., 1500 = 15% per ms, capped at 95%).
    /// Models queue-position erosion and racing conditions on fragmented European books.
    pub queue_erosion_pct_per_ms: f64,
    /// Adverse selection drift (bps per ms of reaction latency) applied when a fast price move
    /// is underway and an order arrives late, or probability weight of competing sweep.
    pub adverse_selection_bps_per_ms: f64,
    /// Probability [0.0, 1.0] of random venue cancel/throttle rejection under burst load (0.0 in baseline).
    pub venue_reject_probability: f64,
}

impl ExecutionModelConfig {
    pub fn profile_for(&self, mic: &Mic) -> &VenueLatencyProfile {
        self.latencies.get(mic).unwrap_or(&self.default_latency)
    }

    /// Return a copy with all network one-way latencies scaled by a fixed additive/multiplicative latency (ns)
    /// for latency sensitivity sweeps.
    pub fn with_uniform_one_way_latency_ns(&self, one_way_ns: u64) -> Self {
        let mut cloned = self.clone();
        for prof in cloned.latencies.values_mut() {
            prof.md_one_way_ns = one_way_ns;
            prof.order_one_way_ns = one_way_ns;
            prof.ack_one_way_ns = one_way_ns;
        }
        cloned.default_latency.md_one_way_ns = one_way_ns;
        cloned.default_latency.order_one_way_ns = one_way_ns;
        cloned.default_latency.ack_one_way_ns = one_way_ns;
        cloned
    }
}

/// Match an arriving `OrderRequest` against the venue's authoritative live `OrderBook`
/// at `venue_ts_ns`, incorporating FIFO queue erosion and adverse selection.
pub fn match_order_at_venue(
    req: &OrderRequest,
    venue_book: &mut OrderBook,
    venue_ts_ns: u64,
    config: &ExecutionModelConfig,
    rng: &mut DeterministicRng,
) -> ExecutionReport {
    if !venue_book.is_valid() {
        return ExecutionReport {
            order_id: req.order_id,
            correlation_id: req.correlation_id,
            isin: req.isin.clone(),
            mic: req.mic.clone(),
            side: req.side,
            role: req.role,
            requested_qty: req.qty,
            filled_qty: 0,
            avg_fill_price: Fixed6::ZERO,
            total_notional_local: Fixed6::ZERO,
            status: OrderStatus::Rejected,
            venue_ts_ns,
            recv_ts_ns: venue_ts_ns,
            reason: "Venue book halted/invalid".into(),
        };
    }

    if config.venue_reject_probability > 0.0 && rng.next_unit_f64() < config.venue_reject_probability
    {
        return ExecutionReport {
            order_id: req.order_id,
            correlation_id: req.correlation_id,
            isin: req.isin.clone(),
            mic: req.mic.clone(),
            side: req.side,
            role: req.role,
            requested_qty: req.qty,
            filled_qty: 0,
            avg_fill_price: Fixed6::ZERO,
            total_notional_local: Fixed6::ZERO,
            status: OrderStatus::Rejected,
            venue_ts_ns,
            recv_ts_ns: venue_ts_ns,
            reason: "Venue throttle/cancel rejection".into(),
        };
    }

    // Compute in-flight latency from strategy submission to venue matching.
    let flight_ns = venue_ts_ns.saturating_sub(req.sent_ts_ns);
    let flight_ms = (flight_ns as f64) / 1_000_000.0;

    let book_side = req.side.book_side_consumed();

    // Queue position & competing-flow erosion: faster participants ahead in the queue
    // may have swept part of the touch before our order hits the matching engine.
    if config.queue_erosion_pct_per_ms > 0.0 && flight_ms > 0.0 {
        let erosion_frac = (config.queue_erosion_pct_per_ms * flight_ms).min(0.95);
        let touch_lvl = match book_side {
            Side::Ask => venue_book.best_ask(),
            Side::Bid => venue_book.best_bid(),
        };
        if let Some(lvl) = touch_lvl {
            // Only erode if the level price is within our limit (competing arbitrageurs target the mispriced touch).
            let within_limit = match req.side {
                OrderSide::Buy => lvl.price <= req.limit_price,
                OrderSide::Sell => lvl.price >= req.limit_price,
            };
            if within_limit && lvl.qty > 0 {
                // Deterministic probabilistic/fractional competing sweep at the mispriced level.
                let eroded_qty = ((lvl.qty as f64) * erosion_frac).floor() as Qty;
                if eroded_qty > 0 {
                    let _ = venue_book.consume_liquidity(book_side, Some(lvl.price), eroded_qty);
                }
            }
        }
    }

    // Check FOK feasibility before mutating the book.
    if req.tif == TimeInForce::Fok {
        let feasible = available_within_limit(venue_book, req.side, req.limit_price);
        if feasible < req.qty {
            return ExecutionReport {
                order_id: req.order_id,
                correlation_id: req.correlation_id,
                isin: req.isin.clone(),
                mic: req.mic.clone(),
                side: req.side,
                role: req.role,
                requested_qty: req.qty,
                filled_qty: 0,
                avg_fill_price: Fixed6::ZERO,
                total_notional_local: Fixed6::ZERO,
                status: OrderStatus::Cancelled,
                venue_ts_ns,
                recv_ts_ns: venue_ts_ns,
                reason: format!("FOK unfilled: available {feasible} < requested {}", req.qty),
            };
        }
    }

    let fills = venue_book.consume_liquidity(book_side, Some(req.limit_price), req.qty);
    if fills.is_empty() {
        return ExecutionReport {
            order_id: req.order_id,
            correlation_id: req.correlation_id,
            isin: req.isin.clone(),
            mic: req.mic.clone(),
            side: req.side,
            role: req.role,
            requested_qty: req.qty,
            filled_qty: 0,
            avg_fill_price: Fixed6::ZERO,
            total_notional_local: Fixed6::ZERO,
            status: OrderStatus::Cancelled,
            venue_ts_ns,
            recv_ts_ns: venue_ts_ns,
            reason: "IOC no liquidity within limit (price moved or swept in flight)".into(),
        };
    }

    let mut filled_qty: Qty = 0;
    let mut total_notional: i128 = 0;
    for (px, q) in &fills {
        filled_qty += *q;
        total_notional += (px.micros() as i128) * (*q as i128);
    }

    // Model adverse selection slippage for delayed arrivals (capped so fill stays realistic).
    let adverse_bps_hundredths =
        (config.adverse_selection_bps_per_ms * flight_ms * 100.0).round() as i64;
    if adverse_bps_hundredths > 0 {
        let bps = Bps::from_hundredths(adverse_bps_hundredths);
        let penalty = Fixed6(total_notional as i64).apply_bps(bps, RoundingMode::Ceil);
        match req.side {
            OrderSide::Buy => total_notional += penalty.micros() as i128,
            OrderSide::Sell => total_notional -= penalty.micros() as i128,
        }
    }

    let avg_px_raw = match req.side {
        OrderSide::Buy => (total_notional + (filled_qty as i128) - 1) / (filled_qty as i128),
        OrderSide::Sell => total_notional / (filled_qty as i128),
    };

    let status = if filled_qty == req.qty {
        OrderStatus::Filled
    } else {
        OrderStatus::PartiallyFilled
    };

    ExecutionReport {
        order_id: req.order_id,
        correlation_id: req.correlation_id,
        isin: req.isin.clone(),
        mic: req.mic.clone(),
        side: req.side,
        role: req.role,
        requested_qty: req.qty,
        filled_qty,
        avg_fill_price: Fixed6(avg_px_raw as i64),
        total_notional_local: Fixed6(total_notional as i64),
        status,
        venue_ts_ns,
        recv_ts_ns: venue_ts_ns,
        reason: if status == OrderStatus::Filled {
            "Filled".into()
        } else {
            format!("Partial fill {filled_qty}/{}", req.qty)
        },
    }
}

fn available_within_limit(book: &OrderBook, side: OrderSide, limit: Fixed6) -> Qty {
    match side {
        OrderSide::Buy => book
            .top_asks(64)
            .into_iter()
            .filter(|l| l.price <= limit)
            .map(|l| l.qty)
            .sum(),
        OrderSide::Sell => book
            .top_bids(64)
            .into_iter()
            .filter(|l| l.price >= limit)
            .map(|l| l.qty)
            .sum(),
    }
}
