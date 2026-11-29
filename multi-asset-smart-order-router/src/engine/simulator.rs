use std::collections::BTreeMap;

use crate::domain::book::OrderBook;
use crate::domain::events::{EventPayload, EventQueue, ScheduledEvent};
use crate::domain::instrument::{InstrumentId, InstrumentRegistry};
use crate::domain::money::{Fixed6, FxBook};
use crate::domain::order::{
    ChildOrder, ChildOrderState, ExecType, ExecutionReport, ReconciliationReport,
};
use crate::domain::venue::{OrderType, VenueId, VenueRegistry};
use crate::engine::cost::{CostConfig, CostModel};
use crate::engine::metrics::{BaselineComparison, ParentExecutionSummary, SimulationOutput};
use crate::engine::risk::{RiskConfig, RiskEngine};
use crate::engine::router::{RoutingDecision, RoutingMode, SmartOrderRouter};

/// Deterministic SplitMix64 PRNG for reproducible latency jitter.
#[derive(Debug, Clone)]
pub struct DeterministicRng {
    state: u64,
}

impl DeterministicRng {
    pub fn new(seed: u64) -> Self {
        Self {
            state: seed.wrapping_add(0x9E37_79B9_7F4A_7C15),
        }
    }

    pub fn next_u64(&mut self) -> u64 {
        let mut z = self.state;
        self.state = self.state.wrapping_add(0x9E37_79B9_7F4A_7C15);
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        z ^ (z >> 31)
    }

    pub fn range_u64(&mut self, max_inclusive: u64) -> u64 {
        if max_inclusive == 0 {
            return 0;
        }
        self.next_u64() % (max_inclusive + 1)
    }
}

/// Optional deterministic fault injection for testing & demonstrating reliability controls.
#[derive(Debug, Clone, Default)]
pub struct FaultInjection {
    /// Drop venue ack for a specific `(venue, wave)` to trigger ack timeout -> `Uncertain` state.
    pub drop_ack_venue: Option<VenueId>,
    pub drop_ack_wave: u32,
    /// Delay (us) after timeout before out-of-band authoritative reconciliation arrives.
    pub reconciliation_delay_us: u64,
    /// Fraction of child qty (0..=100) that reconciliation reports as filled before cancel.
    pub reconciled_fill_pct: u64,
    /// Optional venue to reject orders on a specific wave.
    pub force_reject_venue: Option<VenueId>,
    pub force_reject_wave: u32,
}

#[derive(Debug, Clone)]
pub struct SimConfig {
    pub config_version: String,
    pub seed: u64,
    pub cost_config: CostConfig,
    pub risk_config: RiskConfig,
    pub fault_injection: FaultInjection,
}

impl Default for SimConfig {
    fn default() -> Self {
        Self {
            config_version: "1.0.0-offline-sim".to_string(),
            seed: 42,
            cost_config: CostConfig::default(),
            risk_config: RiskConfig::default(),
            fault_injection: FaultInjection::default(),
        }
    }
}

pub struct SimulationEngine {
    pub config: SimConfig,
    pub instruments: InstrumentRegistry,
    pub venues: VenueRegistry,
    /// Authoritative matching-engine L2 books at each venue.
    pub venue_books: BTreeMap<(VenueId, InstrumentId), OrderBook>,
    /// Router's local reconstructed L2 books (subject to sequence gaps & snapshots).
    pub router_books: BTreeMap<(VenueId, InstrumentId), OrderBook>,
    pub fx_book: FxBook,
    pub router: SmartOrderRouter,
    pub queue: EventQueue,
    rng: DeterministicRng,
    exec_seq: u64,
    pub events_processed: u64,
    pub now_ns: u64,
}

impl SimulationEngine {
    pub fn new(
        config: SimConfig,
        routing_mode: RoutingMode,
        instruments: InstrumentRegistry,
        venues: VenueRegistry,
    ) -> Self {
        let cost_model = CostModel::new(config.cost_config);
        let risk = RiskEngine::new(config.risk_config.clone());
        let router = SmartOrderRouter::new(
            config.config_version.clone(),
            routing_mode,
            cost_model,
            risk,
        );
        let rng = DeterministicRng::new(config.seed);

        Self {
            config,
            instruments,
            venues,
            venue_books: BTreeMap::new(),
            router_books: BTreeMap::new(),
            fx_book: FxBook::new(),
            router,
            queue: EventQueue::new(),
            rng,
            exec_seq: 0,
            events_processed: 0,
            now_ns: 0,
        }
    }

    pub fn load_events(&mut self, events: &[ScheduledEvent]) {
        for ev in events {
            self.queue.push(ev.timestamp_ns, ev.payload.clone());
        }
    }

    fn resolve_quote_ccy(&self, venue: &VenueId, inst_id: &InstrumentId) -> crate::domain::money::Currency {
        if let Some(cap) = self.venues.get(venue) {
            if let Some(ccy) = cap.quote_ccy_override {
                return ccy;
            }
        }
        self.instruments
            .get(inst_id)
            .map(|i| i.default_quote_ccy)
            .unwrap_or(crate::domain::money::Currency::GBP)
    }

    fn schedule_children(&mut self, decision: RoutingDecision, now_ns: u64) {
        for child in decision.children_to_send {
            let (lat_us, jitter_us) = self
                .venues
                .get(&child.venue)
                .map(|c| (c.one_way_latency_us, c.jitter_us))
                .unwrap_or((500, 50));
            let jitter = self.rng.range_u64(jitter_us);
            let arrival_ns = now_ns + (lat_us + jitter) * 1_000;

            // Schedule ack timeout check at router
            let timeout_ns = now_ns + self.config.risk_config.ack_timeout_us * 1_000;
            self.queue.push(
                timeout_ns,
                EventPayload::ChildAckTimeoutCheck {
                    cl_ord_id: child.cl_ord_id.clone(),
                    parent_id: child.parent_id.clone(),
                },
            );

            self.queue
                .push(arrival_ns, EventPayload::ChildOrderArrival { child });
        }
    }

    pub fn run(&mut self) -> SimulationOutput {
        while let Some(ev) = self.queue.pop() {
            self.now_ns = ev.timestamp_ns;
            self.events_processed += 1;

            match ev.payload {
                EventPayload::BookSnapshot {
                    venue,
                    instrument,
                    seq,
                    bids,
                    asks,
                } => {
                    let quote_ccy = self.resolve_quote_ccy(&venue, &instrument);
                    let key = (venue.clone(), instrument.clone());
                    self.venue_books
                        .entry(key.clone())
                        .or_insert_with(|| OrderBook::new(venue.clone(), instrument.clone(), quote_ccy))
                        .apply_snapshot(seq, self.now_ns, &bids, &asks);
                    self.router_books
                        .entry(key)
                        .or_insert_with(|| OrderBook::new(venue, instrument, quote_ccy))
                        .apply_snapshot(seq, self.now_ns, &bids, &asks);
                }
                EventPayload::BookDelta {
                    venue,
                    instrument,
                    seq,
                    side,
                    price,
                    qty,
                } => {
                    let quote_ccy = self.resolve_quote_ccy(&venue, &instrument);
                    let key = (venue.clone(), instrument.clone());
                    let _ = self
                        .venue_books
                        .entry(key.clone())
                        .or_insert_with(|| OrderBook::new(venue.clone(), instrument.clone(), quote_ccy))
                        .apply_delta(seq, self.now_ns, side, price, qty);
                    let _ = self
                        .router_books
                        .entry(key)
                        .or_insert_with(|| OrderBook::new(venue, instrument, quote_ccy))
                        .apply_delta(seq, self.now_ns, side, price, qty);
                }
                EventPayload::FxUpdate { quote } => {
                    self.fx_book.upsert(quote);
                }
                EventPayload::VenueStatusChange {
                    venue,
                    status,
                    reason: _,
                } => {
                    self.venues.set_status(&venue, status);
                }
                EventPayload::KillSwitchToggle { active, reason } => {
                    self.router.risk.set_kill_switch(active, reason);
                }
                EventPayload::ParentOrderSubmit { order } => {
                    let decision = self.router.submit_parent_order(
                        order,
                        &self.instruments,
                        &self.venues,
                        &self.router_books,
                        &self.fx_book,
                        self.now_ns,
                    );
                    self.schedule_children(decision, self.now_ns);
                }
                EventPayload::ChildOrderArrival { child } => {
                    self.handle_venue_child_arrival(child);
                }
                EventPayload::ExecutionReportArrival { report } => {
                    if let Some(decision) = self.router.on_execution_report(
                        report,
                        &self.instruments,
                        &self.venues,
                        &self.router_books,
                        &self.fx_book,
                        self.now_ns,
                    ) {
                        self.schedule_children(decision, self.now_ns);
                    }
                }
                EventPayload::ChildAckTimeoutCheck {
                    cl_ord_id,
                    parent_id,
                } => {
                    self.router.on_ack_timeout(&parent_id, &cl_ord_id, self.now_ns);
                }
                EventPayload::ReconciliationArrival { report } => {
                    if let Some(decision) = self.router.on_reconciliation(
                        report,
                        &self.instruments,
                        &self.venues,
                        &self.router_books,
                        &self.fx_book,
                        self.now_ns,
                    ) {
                        self.schedule_children(decision, self.now_ns);
                    }
                }
            }
        }

        self.build_output()
    }

    fn handle_venue_child_arrival(&mut self, child: ChildOrder) {
        let now_ns = self.now_ns;
        let (lat_us, jitter_us) = self
            .venues
            .get(&child.venue)
            .map(|c| (c.one_way_latency_us, c.jitter_us))
            .unwrap_or((500, 50));
        let return_delay_ns = (lat_us + self.rng.range_u64(jitter_us)) * 1_000;

        // Fault injection: drop ack to simulate network blackhole / uncertain order
        if self.config.fault_injection.drop_ack_venue.as_ref() == Some(&child.venue)
            && self.config.fault_injection.drop_ack_wave == child.wave
        {
            // Match partially or 0 at venue behind the scenes, drop execution report,
            // and schedule authoritative reconciliation after timeout + reconciliation_delay_us.
            let target_fill = (child.qty * self.config.fault_injection.reconciled_fill_pct) / 100;
            let mut confirmed_qty = 0u64;
            let mut weighted_px: i128 = 0;

            if target_fill > 0 {
                if let Some(vbook) = self
                    .venue_books
                    .get_mut(&(child.venue.clone(), child.instrument.clone()))
                {
                    let fills =
                        vbook.match_aggressive(child.side, target_fill, child.limit_price_local);
                    for (px, q) in &fills {
                        confirmed_qty += *q;
                        weighted_px += (px.0 as i128) * (*q as i128);
                    }
                }
                if let Some(rbook) = self
                    .router_books
                    .get_mut(&(child.venue.clone(), child.instrument.clone()))
                {
                    let _ = rbook.match_aggressive(child.side, target_fill, child.limit_price_local);
                }
            }

            let avg_px = if confirmed_qty > 0 {
                Fixed6((weighted_px / confirmed_qty as i128) as i64)
            } else {
                child.limit_price_local
            };
            let terminal = if confirmed_qty >= child.qty {
                ChildOrderState::Filled
            } else {
                ChildOrderState::Canceled
            };

            let recon_ts = child.created_ns
                + (self.config.risk_config.ack_timeout_us
                    + self.config.fault_injection.reconciliation_delay_us.max(5_000))
                    * 1_000;
            self.queue.push(
                recon_ts,
                EventPayload::ReconciliationArrival {
                    report: ReconciliationReport {
                        cl_ord_id: child.cl_ord_id.clone(),
                        parent_id: child.parent_id.clone(),
                        venue: child.venue.clone(),
                        confirmed_cum_qty: confirmed_qty,
                        confirmed_avg_price_local: avg_px,
                        quote_ccy: child.quote_ccy,
                        confirmed_terminal_state: terminal,
                        timestamp_ns: recon_ts,
                        note: format!(
                            "drop-copy confirmed {} / {} filled on {}, residual canceled",
                            confirmed_qty, child.qty, child.venue
                        ),
                    },
                },
            );
            return;
        }

        // Fault injection: forced venue reject
        if self.config.fault_injection.force_reject_venue.as_ref() == Some(&child.venue)
            && self.config.fault_injection.force_reject_wave == child.wave
        {
            self.emit_report(
                &child,
                ExecType::Rejected,
                0,
                Fixed6::ZERO,
                Fixed6::ZERO,
                Fixed6::ZERO,
                0,
                now_ns + return_delay_ns,
                Some("injected venue gateway reject".to_string()),
            );
            return;
        }

        // Check live venue status at arrival time (venue could have halted while order was in flight!)
        let status = self.venues.status(&child.venue);
        if !status.is_routable() {
            self.emit_report(
                &child,
                ExecType::Rejected,
                0,
                Fixed6::ZERO,
                Fixed6::ZERO,
                Fixed6::ZERO,
                0,
                now_ns + return_delay_ns,
                Some(format!("venue {} status is {} on arrival", child.venue, status)),
            );
            return;
        }

        let reporting_ccy = self
            .router
            .ledgers
            .get(&child.parent_id)
            .map(|l| l.parent.reporting_ccy)
            .unwrap_or(child.quote_ccy);

        let key = (child.venue.clone(), child.instrument.clone());
        let fills = if let Some(vbook) = self.venue_books.get_mut(&key) {
            // For FOK, verify full quantity is available at or better than limit before matching
            if child.order_type == OrderType::Fok {
                let avail: u64 = vbook
                    .liquidity_for(child.side)
                    .iter()
                    .filter(|l| match child.side {
                        crate::domain::book::Side::Buy => l.price <= child.limit_price_local,
                        crate::domain::book::Side::Sell => l.price >= child.limit_price_local,
                    })
                    .map(|l| l.qty)
                    .sum();
                if avail < child.qty {
                    Vec::new()
                } else {
                    vbook.match_aggressive(child.side, child.qty, child.limit_price_local)
                }
            } else {
                vbook.match_aggressive(child.side, child.qty, child.limit_price_local)
            }
        } else {
            Vec::new()
        };

        // Keep router's view of consumed own fills synchronized after matching
        if !fills.is_empty() {
            if let Some(rbook) = self.router_books.get_mut(&key) {
                let total_matched: u64 = fills.iter().map(|(_, q)| *q).sum();
                let _ = rbook.match_aggressive(child.side, total_matched, child.limit_price_local);
            }
        }

        let mut cum_filled = 0u64;
        let mut first_fill = true;
        let inst = self.instruments.get(&child.instrument).cloned();
        let cap = self.venues.get(&child.venue).cloned();

        for (i, (px, qty)) in fills.iter().enumerate() {
            cum_filled += *qty;
            let leaves = child.qty.saturating_sub(cum_filled);
            let exec_type = if leaves == 0 {
                ExecType::Fill
            } else {
                ExecType::PartialFill
            };

            let (gross_rep, fee_rep) = match (&inst, &cap) {
                (Some(inst_ref), Some(cap_ref)) => self
                    .router
                    .cost_model
                    .compute_fill_economics(
                        inst_ref,
                        cap_ref,
                        child.quote_ccy,
                        reporting_ccy,
                        child.side,
                        *px,
                        *qty,
                        first_fill,
                        &self.fx_book,
                        now_ns,
                    )
                    .unwrap_or((px.mul_qty(*qty), Fixed6::ZERO)),
                _ => (px.mul_qty(*qty), Fixed6::ZERO),
            };
            first_fill = false;

            self.emit_report(
                &child,
                exec_type,
                *qty,
                *px,
                gross_rep,
                fee_rep,
                leaves,
                now_ns + return_delay_ns + (i as u64),
                None,
            );
        }

        // IOC / FOK / unfilled Limit remainder cancels cleanly back to router so residual qty can fail over
        if cum_filled < child.qty {
            self.emit_report(
                &child,
                ExecType::Canceled,
                0,
                Fixed6::ZERO,
                Fixed6::ZERO,
                Fixed6::ZERO,
                0,
                now_ns + return_delay_ns + (fills.len() as u64) + 1,
                Some(format!(
                    "unfilled remainder ({} of {}) canceled by venue ({})",
                    child.qty - cum_filled,
                    child.qty,
                    child.order_type.as_str()
                )),
            );
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn emit_report(
        &mut self,
        child: &ChildOrder,
        exec_type: ExecType,
        last_qty: u64,
        last_price_local: Fixed6,
        gross_rep: Fixed6,
        fee_rep: Fixed6,
        leaves_qty: u64,
        delivery_ns: u64,
        text: Option<String>,
    ) {
        self.exec_seq += 1;
        let report = ExecutionReport {
            exec_id: format!("EX-{:08}", self.exec_seq),
            cl_ord_id: child.cl_ord_id.clone(),
            parent_id: child.parent_id.clone(),
            venue: child.venue.clone(),
            exec_type,
            last_qty,
            last_price_local,
            quote_ccy: child.quote_ccy,
            fee_rep,
            gross_rep,
            leaves_qty,
            timestamp_ns: delivery_ns,
            text,
        };
        self.queue
            .push(delivery_ns, EventPayload::ExecutionReportArrival { report });
    }

    fn build_output(&self) -> SimulationOutput {
        let mut summaries = Vec::new();
        let mut total_target = 0u64;
        let mut total_filled = 0u64;
        let mut total_fees_raw: i128 = 0;
        let mut weighted_is_num = 0.0_f64;
        let mut weighted_is_den = 0.0_f64;

        for ledger in self.router.ledgers.values() {
            let s = ParentExecutionSummary::from_ledger(ledger);
            total_target += s.target_qty;
            total_filled += s.filled_qty;
            total_fees_raw += s.total_fees_rep.0 as i128;
            if let Some(is_bps) = s.impl_shortfall_bps {
                let w = s.total_gross_rep.to_f64().max(1.0);
                weighted_is_num += is_bps * w;
                weighted_is_den += w;
            }
            summaries.push(s);
        }

        let overall_fill_rate_pct = if total_target == 0 {
            0.0
        } else {
            (total_filled as f64) * 100.0 / (total_target as f64)
        };
        let avg_impl_shortfall_bps = if weighted_is_den > 0.0 {
            weighted_is_num / weighted_is_den
        } else {
            0.0
        };

        SimulationOutput {
            config_version: self.config.config_version.clone(),
            mode: self.router.routing_mode,
            events_processed: self.events_processed,
            parent_summaries: summaries,
            audit_log: self.router.audit_log.clone(),
            total_target_qty: total_target,
            total_filled_qty: total_filled,
            overall_fill_rate_pct,
            total_fees_rep: Fixed6(total_fees_raw as i64),
            avg_impl_shortfall_bps,
        }
    }
}

/// Replay the exact same scenario events across SmartNetPrice, NaiveBestPrice, and SinglePrimaryVenue.
pub fn run_baseline_comparison(
    config: &SimConfig,
    instruments: &InstrumentRegistry,
    venues: &VenueRegistry,
    events: &[ScheduledEvent],
) -> BaselineComparison {
    let run_one = |mode: RoutingMode| -> SimulationOutput {
        let mut engine = SimulationEngine::new(
            config.clone(),
            mode,
            instruments.clone(),
            venues.clone(),
        );
        engine.load_events(events);
        engine.run()
    };

    BaselineComparison {
        smart_router: run_one(RoutingMode::SmartNetPrice),
        naive_best_price: run_one(RoutingMode::NaiveBestPrice),
        single_primary_venue: run_one(RoutingMode::SinglePrimaryVenue),
    }
}
