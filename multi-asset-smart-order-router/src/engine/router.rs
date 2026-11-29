use std::cmp::Ordering;
use std::collections::{BTreeMap, BTreeSet};

use crate::domain::book::{OrderBook, Side};
use crate::domain::instrument::{Instrument, InstrumentId, InstrumentRegistry};
use crate::domain::money::{Bps, Fixed6, FxBook, FxSide, RoundingMode};
use crate::domain::order::{
    ChildOrder, ChildOrderState, ExecType, ExecutionReport, ParentOrder, ParentOrderState,
    ReconciliationReport,
};
use crate::domain::venue::{VenueId, VenueRegistry};
use crate::engine::cost::{CostModel, NetLevelQuote};
use crate::engine::risk::RiskEngine;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RoutingMode {
    /// Multi-venue depth-aware net-price router with fees, FX, tax, latency penalty, and failover.
    SmartNetPrice,
    /// Baseline: selects single venue with best displayed top-of-book headline price (ignoring fees, FX spread, latency, and cross-venue depth).
    NaiveBestPrice,
    /// Baseline: sends 100% of parent order to the instrument's primary listing venue.
    SinglePrimaryVenue,
}

impl RoutingMode {
    pub fn as_str(self) -> &'static str {
        match self {
            RoutingMode::SmartNetPrice => "SMART_NET_PRICE",
            RoutingMode::NaiveBestPrice => "NAIVE_BEST_PRICE",
            RoutingMode::SinglePrimaryVenue => "SINGLE_PRIMARY_VENUE",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AuditRecord {
    pub timestamp_ns: u64,
    pub correlation_id: String,
    pub config_version: String,
    pub parent_id: String,
    pub event_type: String,
    pub detail: String,
}

#[derive(Debug, Clone)]
pub struct ParentOrderLedger {
    pub parent: ParentOrder,
    pub state: ParentOrderState,
    pub children: Vec<ChildOrder>,
    pub wave: u32,
    pub reconciliation_blocked: bool,
    pub blocked_reason: Option<String>,
    pub arrival_mid_rep: Option<Fixed6>,
    pub reject_reason: Option<String>,
}

impl ParentOrderLedger {
    pub fn filled_qty(&self) -> u64 {
        self.children.iter().map(|c| c.filled_qty).sum()
    }

    pub fn reserved_qty(&self) -> u64 {
        self.children.iter().map(|c| c.leaves_qty()).sum()
    }

    pub fn available_to_route_qty(&self) -> u64 {
        let committed = self.filled_qty().saturating_add(self.reserved_qty());
        self.parent.target_qty.saturating_sub(committed)
    }

    pub fn has_uncertain_children(&self) -> bool {
        self.children.iter().any(|c| c.is_uncertain())
    }

    pub fn has_active_children(&self) -> bool {
        self.children.iter().any(|c| !c.state.is_terminal())
    }

    /// Runtime invariant check: filled + outstanding/uncertain child quantities NEVER exceed parent target_qty.
    pub fn assert_invariants(&self) {
        let filled = self.filled_qty();
        let reserved = self.reserved_qty();
        assert!(
            filled.saturating_add(reserved) <= self.parent.target_qty,
            "INVARIANT VIOLATION for parent {}: filled ({}) + reserved ({}) > target ({})",
            self.parent.parent_id,
            filled,
            reserved,
            self.parent.target_qty
        );
    }

    pub fn total_gross_rep(&self) -> Fixed6 {
        let sum: i128 = self.children.iter().map(|c| c.cum_gross_rep.0 as i128).sum();
        Fixed6(sum as i64)
    }

    pub fn total_fees_rep(&self) -> Fixed6 {
        let sum: i128 = self.children.iter().map(|c| c.cum_fees_rep.0 as i128).sum();
        Fixed6(sum as i64)
    }

    pub fn net_notional_rep(&self) -> Fixed6 {
        let gross = self.total_gross_rep();
        let fees = self.total_fees_rep();
        match self.parent.side {
            Side::Buy => gross.saturating_add(fees),
            Side::Sell => gross.saturating_sub(fees),
        }
    }

    pub fn avg_net_price_rep(&self) -> Option<Fixed6> {
        let qty = self.filled_qty();
        if qty == 0 {
            return None;
        }
        self.net_notional_rep()
            .div_qty(qty, RoundingMode::HalfUp)
            .ok()
    }

    pub fn avg_gross_price_rep(&self) -> Option<Fixed6> {
        let qty = self.filled_qty();
        if qty == 0 {
            return None;
        }
        self.total_gross_rep()
            .div_qty(qty, RoundingMode::HalfUp)
            .ok()
    }
}

#[derive(Debug, Clone)]
pub struct RoutingDecision {
    pub parent_id: String,
    pub correlation_id: String,
    pub children_to_send: Vec<ChildOrder>,
    pub skipped_venues: Vec<(VenueId, String)>,
    pub note: String,
}

pub struct SmartOrderRouter {
    pub config_version: String,
    pub routing_mode: RoutingMode,
    pub cost_model: CostModel,
    pub risk: RiskEngine,
    pub ledgers: BTreeMap<String, ParentOrderLedger>,
    seen_parent_ids: BTreeSet<String>,
    seen_exec_ids: BTreeSet<String>,
    pub audit_log: Vec<AuditRecord>,
    child_seq: u64,
}

impl SmartOrderRouter {
    pub fn new(
        config_version: impl Into<String>,
        routing_mode: RoutingMode,
        cost_model: CostModel,
        risk: RiskEngine,
    ) -> Self {
        Self {
            config_version: config_version.into(),
            routing_mode,
            cost_model,
            risk,
            ledgers: BTreeMap::new(),
            seen_parent_ids: BTreeSet::new(),
            seen_exec_ids: BTreeSet::new(),
            audit_log: Vec::new(),
            child_seq: 0,
        }
    }

    fn log(&mut self, ts_ns: u64, corr_id: &str, parent_id: &str, event_type: &str, detail: String) {
        self.audit_log.push(AuditRecord {
            timestamp_ns: ts_ns,
            correlation_id: corr_id.to_string(),
            config_version: self.config_version.clone(),
            parent_id: parent_id.to_string(),
            event_type: event_type.to_string(),
            detail,
        });
    }

    /// Compute consolidated mid price in `parent.reporting_ccy` across all routable synced books.
    pub fn consolidated_mid_rep(
        &self,
        parent: &ParentOrder,
        instrument: &Instrument,
        venues: &VenueRegistry,
        books: &BTreeMap<(VenueId, InstrumentId), OrderBook>,
        fx_book: &FxBook,
        now_ns: u64,
    ) -> Option<Fixed6> {
        let mut best_bid_rep: Option<Fixed6> = None;
        let mut best_ask_rep: Option<Fixed6> = None;

        for vid in &instrument.eligible_venues {
            let Some(cap) = venues.get(vid) else {
                continue;
            };
            let status = venues.status(vid);
            let book = books.get(&(vid.clone(), instrument.id.clone()));
            if self
                .risk
                .validate_venue_eligibility(parent, instrument, cap, status, book, now_ns)
                .is_err()
            {
                continue;
            }
            let ob = book.unwrap();
            if let Some(b) = ob.best_bid() {
                if let Ok((b_rep, _)) = fx_book.convert(
                    b.price,
                    ob.quote_ccy,
                    parent.reporting_ccy,
                    FxSide::Mid,
                    now_ns,
                    self.cost_model.config.max_fx_staleness_us,
                ) {
                    best_bid_rep = Some(match best_bid_rep {
                        Some(cur) => cur.max(b_rep),
                        None => b_rep,
                    });
                }
            }
            if let Some(a) = ob.best_ask() {
                if let Ok((a_rep, _)) = fx_book.convert(
                    a.price,
                    ob.quote_ccy,
                    parent.reporting_ccy,
                    FxSide::Mid,
                    now_ns,
                    self.cost_model.config.max_fx_staleness_us,
                ) {
                    best_ask_rep = Some(match best_ask_rep {
                        Some(cur) => cur.min(a_rep),
                        None => a_rep,
                    });
                }
            }
        }

        match (best_bid_rep, best_ask_rep) {
            (Some(b), Some(a)) => Some(Fixed6(((b.0 as i128 + a.0 as i128) / 2) as i64)),
            (Some(b), None) => Some(b),
            (None, Some(a)) => Some(a),
            (None, None) => None,
        }
    }

    pub fn submit_parent_order(
        &mut self,
        parent: ParentOrder,
        instruments: &InstrumentRegistry,
        venues: &VenueRegistry,
        books: &BTreeMap<(VenueId, InstrumentId), OrderBook>,
        fx_book: &FxBook,
        now_ns: u64,
    ) -> RoutingDecision {
        // Idempotency guard: replaying the same ParentOrderSubmit must never emit duplicate children.
        if !self.seen_parent_ids.insert(parent.parent_id.clone()) {
            self.log(
                now_ns,
                &parent.correlation_id,
                &parent.parent_id,
                "DUPLICATE_PARENT_IGNORED",
                "duplicate parent_id suppressed for replay idempotency".to_string(),
            );
            return RoutingDecision {
                parent_id: parent.parent_id,
                correlation_id: parent.correlation_id,
                children_to_send: Vec::new(),
                skipped_venues: Vec::new(),
                note: "duplicate parent ignored".to_string(),
            };
        }

        let Some(instrument) = instruments.get(&parent.instrument) else {
            let reason = format!("unknown instrument {}", parent.instrument);
            self.log(
                now_ns,
                &parent.correlation_id,
                &parent.parent_id,
                "PARENT_REJECTED",
                reason.clone(),
            );
            self.ledgers.insert(
                parent.parent_id.clone(),
                ParentOrderLedger {
                    parent: parent.clone(),
                    state: ParentOrderState::Rejected,
                    children: Vec::new(),
                    wave: 0,
                    reconciliation_blocked: false,
                    blocked_reason: None,
                    arrival_mid_rep: None,
                    reject_reason: Some(reason.clone()),
                },
            );
            return RoutingDecision {
                parent_id: parent.parent_id,
                correlation_id: parent.correlation_id,
                children_to_send: Vec::new(),
                skipped_venues: Vec::new(),
                note: reason,
            };
        };

        let arrival_mid =
            self.consolidated_mid_rep(&parent, instrument, venues, books, fx_book, now_ns);

        if let Err(reason) = self
            .risk
            .validate_parent_order(&parent, instrument, arrival_mid)
        {
            self.log(
                now_ns,
                &parent.correlation_id,
                &parent.parent_id,
                "PARENT_REJECTED",
                reason.clone(),
            );
            self.ledgers.insert(
                parent.parent_id.clone(),
                ParentOrderLedger {
                    parent: parent.clone(),
                    state: ParentOrderState::Rejected,
                    children: Vec::new(),
                    wave: 0,
                    reconciliation_blocked: false,
                    blocked_reason: None,
                    arrival_mid_rep: arrival_mid,
                    reject_reason: Some(reason.clone()),
                },
            );
            return RoutingDecision {
                parent_id: parent.parent_id,
                correlation_id: parent.correlation_id,
                children_to_send: Vec::new(),
                skipped_venues: Vec::new(),
                note: reason,
            };
        }

        self.ledgers.insert(
            parent.parent_id.clone(),
            ParentOrderLedger {
                parent: parent.clone(),
                state: ParentOrderState::Routing,
                children: Vec::new(),
                wave: 0,
                reconciliation_blocked: false,
                blocked_reason: None,
                arrival_mid_rep: arrival_mid,
                reject_reason: None,
            },
        );

        self.log(
            now_ns,
            &parent.correlation_id,
            &parent.parent_id,
            "PARENT_ACCEPTED",
            format!(
                "mode={} inst={} side={} qty={} limit={:?} arrival_mid={:?}",
                self.routing_mode.as_str(),
                parent.instrument,
                parent.side,
                parent.target_qty,
                parent.limit_price.map(|p| p.to_string()),
                arrival_mid.map(|m| m.to_string()),
            ),
        );

        self.route_next_wave(&parent.parent_id, instruments, venues, books, fx_book, now_ns)
    }

    pub fn route_next_wave(
        &mut self,
        parent_id: &str,
        instruments: &InstrumentRegistry,
        venues: &VenueRegistry,
        books: &BTreeMap<(VenueId, InstrumentId), OrderBook>,
        fx_book: &FxBook,
        now_ns: u64,
    ) -> RoutingDecision {
        let (parent, remaining_qty, wave, blocked, blocked_reason, corr_id) = {
            let Some(ledger) = self.ledgers.get(parent_id) else {
                return RoutingDecision {
                    parent_id: parent_id.to_string(),
                    correlation_id: String::new(),
                    children_to_send: Vec::new(),
                    skipped_venues: Vec::new(),
                    note: "unknown parent".to_string(),
                };
            };
            ledger.assert_invariants();
            (
                ledger.parent.clone(),
                ledger.available_to_route_qty(),
                ledger.wave,
                ledger.reconciliation_blocked || ledger.has_uncertain_children(),
                ledger.blocked_reason.clone(),
                ledger.parent.correlation_id.clone(),
            )
        };

        if blocked {
            let note = format!(
                "failover blocked pending reconciliation: {}",
                blocked_reason.unwrap_or_else(|| "uncertain child order".to_string())
            );
            self.log(now_ns, &corr_id, parent_id, "FAILOVER_BLOCKED", note.clone());
            return RoutingDecision {
                parent_id: parent_id.to_string(),
                correlation_id: corr_id,
                children_to_send: Vec::new(),
                skipped_venues: Vec::new(),
                note,
            };
        }

        if remaining_qty == 0 {
            return RoutingDecision {
                parent_id: parent_id.to_string(),
                correlation_id: corr_id,
                children_to_send: Vec::new(),
                skipped_venues: Vec::new(),
                note: "no unreserved quantity remaining".to_string(),
            };
        }

        if wave >= self.risk.config.max_re_route_waves {
            if let Some(ledger) = self.ledgers.get_mut(parent_id) {
                if !ledger.has_active_children() {
                    ledger.state = if ledger.filled_qty() > 0 {
                        ParentOrderState::CompletedPartial
                    } else {
                        ParentOrderState::Canceled
                    };
                }
            }
            let note = format!("max routing waves ({}) reached", self.risk.config.max_re_route_waves);
            self.log(now_ns, &corr_id, parent_id, "ROUTING_STOPPED", note.clone());
            return RoutingDecision {
                parent_id: parent_id.to_string(),
                correlation_id: corr_id,
                children_to_send: Vec::new(),
                skipped_venues: Vec::new(),
                note,
            };
        }

        let Some(instrument) = instruments.get(&parent.instrument) else {
            return RoutingDecision {
                parent_id: parent_id.to_string(),
                correlation_id: corr_id,
                children_to_send: Vec::new(),
                skipped_venues: Vec::new(),
                note: "instrument missing".to_string(),
            };
        };

        let next_wave = wave + 1;
        let mut skipped_venues = Vec::new();
        let candidate_venues: Vec<VenueId> = match self.routing_mode {
            RoutingMode::SinglePrimaryVenue => vec![instrument.primary_venue.clone()],
            RoutingMode::SmartNetPrice | RoutingMode::NaiveBestPrice => {
                instrument.eligible_venues.clone()
            }
        };

        let mut eligible_caps = Vec::new();
        for vid in candidate_venues {
            let Some(cap) = venues.get(&vid) else {
                skipped_venues.push((vid.clone(), "unregistered venue".to_string()));
                continue;
            };
            let status = venues.status(&vid);
            let book = books.get(&(vid.clone(), instrument.id.clone()));
            match self
                .risk
                .validate_venue_eligibility(&parent, instrument, cap, status, book, now_ns)
            {
                Ok(()) => eligible_caps.push((cap, book.unwrap())),
                Err(reason) => skipped_venues.push((vid.clone(), reason)),
            }
        }

        if eligible_caps.is_empty() {
            if let Some(ledger) = self.ledgers.get_mut(parent_id) {
                if !ledger.has_active_children() {
                    ledger.state = if ledger.filled_qty() > 0 {
                        ParentOrderState::CompletedPartial
                    } else {
                        ParentOrderState::Rejected
                    };
                    ledger.reject_reason = Some("no eligible routable venues".to_string());
                }
            }
            let note = format!(
                "no eligible venues available (skipped: {})",
                skipped_venues.len()
            );
            self.log(now_ns, &corr_id, parent_id, "NO_ELIGIBLE_VENUES", note.clone());
            return RoutingDecision {
                parent_id: parent_id.to_string(),
                correlation_id: corr_id,
                children_to_send: Vec::new(),
                skipped_venues,
                note,
            };
        }

        let planned = match self.routing_mode {
            RoutingMode::SmartNetPrice => self.plan_smart_net_price(
                &parent,
                instrument,
                remaining_qty,
                next_wave,
                &eligible_caps,
                fx_book,
                now_ns,
                &mut skipped_venues,
            ),
            RoutingMode::NaiveBestPrice => self.plan_naive_best_price(
                &parent,
                instrument,
                remaining_qty,
                next_wave,
                &eligible_caps,
                fx_book,
                now_ns,
                &mut skipped_venues,
            ),
            RoutingMode::SinglePrimaryVenue => self.plan_single_primary(
                &parent,
                instrument,
                remaining_qty,
                next_wave,
                &eligible_caps,
                fx_book,
                now_ns,
                &mut skipped_venues,
            ),
        };

        if let Some(ledger) = self.ledgers.get_mut(parent_id) {
            ledger.wave = next_wave;
            for ch in &planned {
                ledger.children.push(ch.clone());
            }
            if planned.is_empty() && !ledger.has_active_children() {
                ledger.state = if ledger.filled_qty() > 0 {
                    ParentOrderState::CompletedPartial
                } else {
                    ParentOrderState::Canceled
                };
            } else if !planned.is_empty() {
                ledger.state = if ledger.filled_qty() > 0 {
                    ParentOrderState::PartiallyFilled
                } else {
                    ParentOrderState::Routing
                };
            }
            ledger.assert_invariants();
        }

        let total_routed: u64 = planned.iter().map(|c| c.qty).sum();
        let summary = format!(
            "wave={} mode={} children={} total_qty={} skipped_venues={}",
            next_wave,
            self.routing_mode.as_str(),
            planned.len(),
            total_routed,
            skipped_venues.len()
        );
        self.log(now_ns, &corr_id, parent_id, "WAVE_ROUTED", summary.clone());

        RoutingDecision {
            parent_id: parent_id.to_string(),
            correlation_id: corr_id,
            children_to_send: planned,
            skipped_venues,
            note: summary,
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn plan_smart_net_price(
        &mut self,
        parent: &ParentOrder,
        instrument: &Instrument,
        remaining_qty: u64,
        wave: u32,
        eligible: &[(&crate::domain::venue::VenueCapability, &OrderBook)],
        fx_book: &FxBook,
        now_ns: u64,
        skipped_venues: &mut Vec<(VenueId, String)>,
    ) -> Vec<ChildOrder> {
        let mut all_levels: Vec<NetLevelQuote> = Vec::new();
        let mut cap_map = BTreeMap::new();

        for (cap, ob) in eligible {
            cap_map.insert(cap.venue_id.clone(), *cap);
            let levels = ob.liquidity_for(parent.side);
            let max_part = parent
                .max_participation_bps
                .map(|p| Bps(p.0.min(cap.max_participation_bps.0)))
                .unwrap_or(cap.max_participation_bps);

            for (idx, lvl) in levels.iter().enumerate() {
                // Apply venue/parent participation cap to visible level quantity
                let capped_qty = ((lvl.qty as u128 * max_part.ppm() as u128) / 1_000_000) as u64;
                let usable_qty = instrument.floor_to_lot(capped_qty);
                if usable_qty == 0 {
                    continue;
                }
                let eval_qty = usable_qty.min(remaining_qty);
                match self.cost_model.evaluate_level(
                    instrument,
                    cap,
                    ob.quote_ccy,
                    parent.reporting_ccy,
                    parent.side,
                    idx,
                    lvl.price,
                    usable_qty,
                    eval_qty,
                    fx_book,
                    now_ns,
                ) {
                    Ok(nlq) => {
                        // Enforce parent limit price against all-in net price
                        if let Some(limit) = parent.limit_price {
                            let within = match parent.side {
                                Side::Buy => nlq.all_in_net_price_rep <= limit,
                                Side::Sell => nlq.all_in_net_price_rep >= limit,
                            };
                            if !within {
                                continue;
                            }
                        }
                        all_levels.push(nlq);
                    }
                    Err(err) => {
                        skipped_venues.push((cap.venue_id.clone(), err));
                        break;
                    }
                }
            }
        }

        // Deterministic total ordering:
        // 1. Best all-in net price (ascending for Buy, descending for Sell)
        // 2. Lower one-way latency
        // 3. Lexicographic VenueId
        // 4. Level index
        all_levels.sort_by(|a, b| {
            let price_cmp = match parent.side {
                Side::Buy => a.all_in_net_price_rep.cmp(&b.all_in_net_price_rep),
                Side::Sell => b.all_in_net_price_rep.cmp(&a.all_in_net_price_rep),
            };
            price_cmp
                .then_with(|| a.one_way_latency_us.cmp(&b.one_way_latency_us))
                .then_with(|| a.venue.cmp(&b.venue))
                .then_with(|| a.level_idx.cmp(&b.level_idx))
        });

        // Aggregate per-venue allocation while respecting remaining_qty and max_child_notional_rep
        #[derive(Clone)]
        struct VenueAlloc {
            qty: u64,
            worst_local_price: Fixed6,
            quote_ccy: crate::domain::money::Currency,
            weighted_net_sum: i128,
        }

        let mut allocs: BTreeMap<VenueId, VenueAlloc> = BTreeMap::new();
        let mut rem = remaining_qty;

        for lvl in &all_levels {
            if rem == 0 {
                break;
            }
            let cap = cap_map[&lvl.venue];
            let existing_qty = allocs.get(&lvl.venue).map(|a| a.qty).unwrap_or(0);
            // Enforce max_child_notional_rep per child order
            let max_qty_by_notional = if lvl.gross_price_rep.0 > 0 {
                let raw = (self.risk.config.max_child_notional_rep.0 as i128)
                    / (lvl.gross_price_rep.0 as i128);
                (raw.max(0) as u64).saturating_sub(existing_qty)
            } else {
                0
            };
            let take = instrument.floor_to_lot(rem.min(lvl.available_qty).min(max_qty_by_notional));
            if take == 0 {
                continue;
            }
            // Check min_order_qty if this is the first slice on the venue and cannot reach min_order_qty
            if existing_qty == 0 && take < instrument.min_order_qty {
                // Still allow accumulation across levels on same venue? We'll filter below after loop!
            }
            let entry = allocs.entry(lvl.venue.clone()).or_insert(VenueAlloc {
                qty: 0,
                worst_local_price: lvl.local_price,
                quote_ccy: lvl.quote_ccy,
                weighted_net_sum: 0,
            });
            entry.qty += take;
            entry.worst_local_price = match parent.side {
                Side::Buy => entry.worst_local_price.max(lvl.local_price),
                Side::Sell => entry.worst_local_price.min(lvl.local_price),
            };
            entry.weighted_net_sum += (lvl.all_in_net_price_rep.0 as i128) * (take as i128);
            rem -= take;
            let _ = cap;
        }

        // Convert valid per-venue allocations into deterministic ChildOrders (sorted by VenueId via BTreeMap)
        let mut children = Vec::new();
        for (vid, alloc) in allocs {
            if alloc.qty < instrument.min_order_qty {
                skipped_venues.push((
                    vid,
                    format!(
                        "allocated qty {} below min_order_qty {}",
                        alloc.qty, instrument.min_order_qty
                    ),
                ));
                continue;
            }
            let cap = cap_map[&vid];
            let avg_net_rep = Fixed6((alloc.weighted_net_sum / alloc.qty as i128) as i64);
            let est_notional = avg_net_rep.mul_qty(alloc.qty);
            if est_notional < cap.min_child_notional {
                skipped_venues.push((
                    vid,
                    format!(
                        "child notional {} below venue min {}",
                        est_notional, cap.min_child_notional
                    ),
                ));
                continue;
            }
            let limit_tick_aligned = match parent.side {
                Side::Buy => instrument.align_to_tick(alloc.worst_local_price, RoundingMode::Ceil),
                Side::Sell => {
                    instrument.align_to_tick(alloc.worst_local_price, RoundingMode::Floor)
                }
            };
            children.push(self.build_child(
                parent,
                vid,
                alloc.qty,
                limit_tick_aligned,
                alloc.quote_ccy,
                avg_net_rep,
                wave,
                now_ns,
            ));
        }

        children
    }

    /// Baseline 1: Naive best-displayed-price router.
    /// Picks the single venue with the best headline top-of-book price (converted at FX mid),
    /// ignoring venue fees, FX bid-ask spread, latency, and cross-venue liquidity depth.
    #[allow(clippy::too_many_arguments)]
    fn plan_naive_best_price(
        &mut self,
        parent: &ParentOrder,
        instrument: &Instrument,
        remaining_qty: u64,
        wave: u32,
        eligible: &[(&crate::domain::venue::VenueCapability, &OrderBook)],
        fx_book: &FxBook,
        now_ns: u64,
        skipped_venues: &mut Vec<(VenueId, String)>,
    ) -> Vec<ChildOrder> {
        let mut best: Option<(Fixed6, &crate::domain::venue::VenueCapability, &OrderBook, Fixed6)> =
            None;

        for (cap, ob) in eligible {
            let top = match parent.side {
                Side::Buy => ob.best_ask(),
                Side::Sell => ob.best_bid(),
            };
            let Some(top_lvl) = top else {
                continue;
            };
            let Ok((headline_rep, _)) = fx_book.convert(
                top_lvl.price,
                ob.quote_ccy,
                parent.reporting_ccy,
                FxSide::Mid,
                now_ns,
                self.cost_model.config.max_fx_staleness_us,
            ) else {
                skipped_venues.push((cap.venue_id.clone(), "FX conversion failed".to_string()));
                continue;
            };

            let better = match &best {
                None => true,
                Some((cur_best, cur_cap, _, _)) => {
                    let ord = match parent.side {
                        Side::Buy => headline_rep.cmp(cur_best),
                        Side::Sell => cur_best.cmp(&headline_rep),
                    };
                    match ord {
                        Ordering::Less => true,
                        Ordering::Greater => false,
                        Ordering::Equal => cap.venue_id < cur_cap.venue_id,
                    }
                }
            };
            if better {
                best = Some((headline_rep, *cap, *ob, top_lvl.price));
            }
        }

        let Some((headline_rep, cap, ob, top_local)) = best else {
            return Vec::new();
        };

        // Determine local limit price from parent limit or deepest book level on chosen venue
        let local_limit = self.compute_single_venue_limit(
            parent,
            instrument,
            ob,
            fx_book,
            now_ns,
            top_local,
        );
        let max_qty_by_notional = if headline_rep.0 > 0 {
            ((self.risk.config.max_child_notional_rep.0 as i128) / (headline_rep.0 as i128))
                .max(0) as u64
        } else {
            remaining_qty
        };
        let qty = instrument.floor_to_lot(remaining_qty.min(max_qty_by_notional));
        if qty < instrument.min_order_qty {
            return Vec::new();
        }
        vec![self.build_child(
            parent,
            cap.venue_id.clone(),
            qty,
            local_limit,
            ob.quote_ccy,
            headline_rep,
            wave,
            now_ns,
        )]
    }

    /// Baseline 2: Single primary venue router.
    #[allow(clippy::too_many_arguments)]
    fn plan_single_primary(
        &mut self,
        parent: &ParentOrder,
        instrument: &Instrument,
        remaining_qty: u64,
        wave: u32,
        eligible: &[(&crate::domain::venue::VenueCapability, &OrderBook)],
        fx_book: &FxBook,
        now_ns: u64,
        _skipped_venues: &mut Vec<(VenueId, String)>,
    ) -> Vec<ChildOrder> {
        let Some((cap, ob)) = eligible
            .iter()
            .find(|(c, _)| c.venue_id == instrument.primary_venue)
        else {
            return Vec::new();
        };
        let top = match parent.side {
            Side::Buy => ob.best_ask(),
            Side::Sell => ob.best_bid(),
        };
        let Some(top_lvl) = top else {
            return Vec::new();
        };
        let Ok((headline_rep, _)) = fx_book.convert(
            top_lvl.price,
            ob.quote_ccy,
            parent.reporting_ccy,
            FxSide::Mid,
            now_ns,
            self.cost_model.config.max_fx_staleness_us,
        ) else {
            return Vec::new();
        };
        let local_limit =
            self.compute_single_venue_limit(parent, instrument, ob, fx_book, now_ns, top_lvl.price);
        let max_qty_by_notional = if headline_rep.0 > 0 {
            ((self.risk.config.max_child_notional_rep.0 as i128) / (headline_rep.0 as i128))
                .max(0) as u64
        } else {
            remaining_qty
        };
        let qty = instrument.floor_to_lot(remaining_qty.min(max_qty_by_notional));
        if qty < instrument.min_order_qty {
            return Vec::new();
        }
        vec![self.build_child(
            parent,
            cap.venue_id.clone(),
            qty,
            local_limit,
            ob.quote_ccy,
            headline_rep,
            wave,
            now_ns,
        )]
    }

    fn compute_single_venue_limit(
        &self,
        parent: &ParentOrder,
        instrument: &Instrument,
        ob: &OrderBook,
        fx_book: &FxBook,
        now_ns: u64,
        fallback_local: Fixed6,
    ) -> Fixed6 {
        if let Some(parent_limit_rep) = parent.limit_price {
            if let Ok((local, _)) = fx_book.convert(
                parent_limit_rep,
                parent.reporting_ccy,
                ob.quote_ccy,
                FxSide::Mid,
                now_ns,
                self.cost_model.config.max_fx_staleness_us,
            ) {
                let mode = match parent.side {
                    Side::Buy => RoundingMode::Floor,
                    Side::Sell => RoundingMode::Ceil,
                };
                return instrument.align_to_tick(local, mode);
            }
        }
        // Without a parent limit, allow walking the full visible book on that venue
        let lvls = ob.liquidity_for(parent.side);
        lvls.last().map(|l| l.price).unwrap_or(fallback_local)
    }

    #[allow(clippy::too_many_arguments)]
    fn build_child(
        &mut self,
        parent: &ParentOrder,
        venue: VenueId,
        qty: u64,
        limit_price_local: Fixed6,
        quote_ccy: crate::domain::money::Currency,
        expected_net_price_rep: Fixed6,
        wave: u32,
        now_ns: u64,
    ) -> ChildOrder {
        self.child_seq += 1;
        let cl_ord_id = format!("CL-{}-W{:02}-{:04}", parent.parent_id, wave, self.child_seq);
        ChildOrder {
            cl_ord_id,
            parent_id: parent.parent_id.clone(),
            correlation_id: parent.correlation_id.clone(),
            venue,
            instrument: parent.instrument.clone(),
            side: parent.side,
            order_type: parent.order_type,
            qty,
            filled_qty: 0,
            limit_price_local,
            quote_ccy,
            expected_net_price_rep,
            cum_gross_local: Fixed6::ZERO,
            cum_gross_rep: Fixed6::ZERO,
            cum_fees_rep: Fixed6::ZERO,
            state: ChildOrderState::PendingNew,
            created_ns: now_ns,
            last_update_ns: now_ns,
            wave,
            reason: None,
        }
    }

    /// Process an inbound venue execution report, updating child/parent state, venue health,
    /// and triggering failover waves only when safe (no uncertain children / reconciliation block).
    pub fn on_execution_report(
        &mut self,
        report: ExecutionReport,
        instruments: &InstrumentRegistry,
        venues: &VenueRegistry,
        books: &BTreeMap<(VenueId, InstrumentId), OrderBook>,
        fx_book: &FxBook,
        now_ns: u64,
    ) -> Option<RoutingDecision> {
        // Deduplicate execution reports for replay safety
        if !self.seen_exec_ids.insert(report.exec_id.clone()) {
            return None;
        }

        let corr_id;
        let mut should_reroute = false;

        {
            let ledger = self.ledgers.get_mut(&report.parent_id)?;
            corr_id = ledger.parent.correlation_id.clone();

            let child = ledger
                .children
                .iter_mut()
                .find(|c| c.cl_ord_id == report.cl_ord_id)?;

            // If child was already reconciled to a terminal state, ignore late stale report.
            if child.state.is_terminal() {
                return None;
            }

            child.last_update_ns = report.timestamp_ns;
            match report.exec_type {
                ExecType::Accepted => {
                    if child.state == ChildOrderState::PendingNew {
                        child.state = ChildOrderState::Accepted;
                    }
                }
                ExecType::PartialFill => {
                    child.filled_qty = child.filled_qty.saturating_add(report.last_qty).min(child.qty);
                    child.cum_gross_local = child
                        .cum_gross_local
                        .saturating_add(report.last_price_local.mul_qty(report.last_qty));
                    child.cum_gross_rep = child.cum_gross_rep.saturating_add(report.gross_rep);
                    child.cum_fees_rep = child.cum_fees_rep.saturating_add(report.fee_rep);
                    child.state = if child.filled_qty >= child.qty {
                        ChildOrderState::Filled
                    } else {
                        ChildOrderState::PartiallyFilled
                    };
                    self.risk.record_venue_fill(&report.venue);
                }
                ExecType::Fill => {
                    child.filled_qty = child.filled_qty.saturating_add(report.last_qty).min(child.qty);
                    child.cum_gross_local = child
                        .cum_gross_local
                        .saturating_add(report.last_price_local.mul_qty(report.last_qty));
                    child.cum_gross_rep = child.cum_gross_rep.saturating_add(report.gross_rep);
                    child.cum_fees_rep = child.cum_fees_rep.saturating_add(report.fee_rep);
                    child.state = ChildOrderState::Filled;
                    self.risk.record_venue_fill(&report.venue);
                }
                ExecType::Canceled => {
                    child.state = ChildOrderState::Canceled;
                    child.reason = report.text.clone();
                }
                ExecType::Expired => {
                    child.state = ChildOrderState::Expired;
                    child.reason = report.text.clone();
                }
                ExecType::Rejected => {
                    child.state = ChildOrderState::Rejected;
                    child.reason = report.text.clone();
                    self.risk.record_venue_reject(
                        &report.venue,
                        report.text.as_deref().unwrap_or("venue reject"),
                    );
                }
            }

            // Recompute parent state & verify strict quantity invariant
            ledger.assert_invariants();
            let filled = ledger.filled_qty();
            let target = ledger.parent.target_qty;

            if filled >= target {
                ledger.state = ParentOrderState::Filled;
            } else if ledger.reconciliation_blocked || ledger.has_uncertain_children() {
                ledger.state = ParentOrderState::PendingReconciliation;
            } else if !ledger.has_active_children() {
                if self.routing_mode == RoutingMode::SmartNetPrice
                    && ledger.available_to_route_qty() > 0
                    && ledger.wave < self.risk.config.max_re_route_waves
                {
                    should_reroute = true;
                } else {
                    ledger.state = if filled > 0 {
                        ParentOrderState::CompletedPartial
                    } else {
                        ParentOrderState::Canceled
                    };
                }
            } else if filled > 0 {
                ledger.state = ParentOrderState::PartiallyFilled;
            }
        }

        self.log(
            now_ns,
            &corr_id,
            &report.parent_id,
            "EXEC_REPORT",
            format!(
                "cl={} venue={} type={:?} last_qty={} last_px={} fee_rep={} leaves={}",
                report.cl_ord_id,
                report.venue,
                report.exec_type,
                report.last_qty,
                report.last_price_local,
                report.fee_rep,
                report.leaves_qty
            ),
        );

        if should_reroute {
            Some(self.route_next_wave(&report.parent_id, instruments, venues, books, fx_book, now_ns))
        } else {
            None
        }
    }

    /// Triggered when an in-flight child order fails to receive timely venue ack/response.
    /// Marks child `Uncertain`, opens reconciliation gate (disabling failover), and penalizes venue health.
    pub fn on_ack_timeout(&mut self, parent_id: &str, cl_ord_id: &str, now_ns: u64) -> bool {
        let (corr_id, venue) = {
            let Some(ledger) = self.ledgers.get_mut(parent_id) else {
                return false;
            };
            let Some(child) = ledger.children.iter_mut().find(|c| c.cl_ord_id == cl_ord_id) else {
                return false;
            };
            if child.state != ChildOrderState::PendingNew
                && child.state != ChildOrderState::PendingCancel
            {
                return false;
            }
            child.state = ChildOrderState::Uncertain;
            child.last_update_ns = now_ns;
            child.reason = Some("ack timeout - state uncertain".to_string());
            let v = child.venue.clone();

            ledger.reconciliation_blocked = true;
            ledger.blocked_reason = Some(format!(
                "child {} on {} is UNCERTAIN after ack timeout",
                cl_ord_id, v
            ));
            ledger.state = ParentOrderState::PendingReconciliation;
            ledger.assert_invariants();
            (ledger.parent.correlation_id.clone(), v)
        };

        self.risk
            .record_venue_timeout(&venue, &format!("ack timeout on {cl_ord_id}"));
        self.log(
            now_ns,
            &corr_id,
            parent_id,
            "CHILD_UNCERTAIN_FAILOVER_DISABLED",
            format!(
                "cl={} venue={} entered UNCERTAIN; failover disabled until reconciliation",
                cl_ord_id, venue
            ),
        );
        true
    }

    /// Resolve an `Uncertain` child order via authoritative venue drop-copy / reconciliation report.
    /// Unblocks failover once all uncertain children on the parent are reconciled.
    pub fn on_reconciliation(
        &mut self,
        report: ReconciliationReport,
        instruments: &InstrumentRegistry,
        venues: &VenueRegistry,
        books: &BTreeMap<(VenueId, InstrumentId), OrderBook>,
        fx_book: &FxBook,
        now_ns: u64,
    ) -> Option<RoutingDecision> {
        let (corr_id, should_reroute) = {
            let ledger = self.ledgers.get_mut(&report.parent_id)?;
            let corr = ledger.parent.correlation_id.clone();
            let parent_side = ledger.parent.side;
            let reporting_ccy = ledger.parent.reporting_ccy;
            let inst_id = ledger.parent.instrument.clone();

            let child = ledger
                .children
                .iter_mut()
                .find(|c| c.cl_ord_id == report.cl_ord_id)?;

            if !child.is_uncertain() {
                return None;
            }

            let confirmed_qty = report.confirmed_cum_qty.min(child.qty);
            let delta_qty = confirmed_qty.saturating_sub(child.filled_qty);
            if delta_qty > 0 {
                let first_fill = child.filled_qty == 0;
                if let (Some(inst), Some(cap)) = (instruments.get(&inst_id), venues.get(&child.venue))
                {
                    if let Ok((gross_rep, fee_rep)) = self.cost_model.compute_fill_economics(
                        inst,
                        cap,
                        report.quote_ccy,
                        reporting_ccy,
                        parent_side,
                        report.confirmed_avg_price_local,
                        delta_qty,
                        first_fill,
                        fx_book,
                        now_ns,
                    ) {
                        child.cum_gross_local = child.cum_gross_local.saturating_add(
                            report.confirmed_avg_price_local.mul_qty(delta_qty),
                        );
                        child.cum_gross_rep = child.cum_gross_rep.saturating_add(gross_rep);
                        child.cum_fees_rep = child.cum_fees_rep.saturating_add(fee_rep);
                    }
                }
                child.filled_qty = confirmed_qty;
            }

            child.state = if child.filled_qty >= child.qty {
                ChildOrderState::Filled
            } else {
                report.confirmed_terminal_state
            };
            child.last_update_ns = report.timestamp_ns;
            child.reason = Some(format!("reconciled: {}", report.note));

            ledger.reconciliation_blocked = ledger.has_uncertain_children();
            if !ledger.reconciliation_blocked {
                ledger.blocked_reason = None;
            }
            ledger.assert_invariants();

            let filled = ledger.filled_qty();
            let target = ledger.parent.target_qty;
            let reroute = if filled >= target {
                ledger.state = ParentOrderState::Filled;
                false
            } else if !ledger.reconciliation_blocked && !ledger.has_active_children() {
                ledger.available_to_route_qty() > 0
                    && ledger.wave < self.risk.config.max_re_route_waves
            } else {
                false
            };

            (corr, reroute)
        };

        self.log(
            now_ns,
            &corr_id,
            &report.parent_id,
            "RECONCILIATION_RESOLVED",
            format!(
                "cl={} venue={} confirmed_qty={} terminal={} note={}",
                report.cl_ord_id,
                report.venue,
                report.confirmed_cum_qty,
                report.confirmed_terminal_state,
                report.note
            ),
        );

        if should_reroute {
            Some(self.route_next_wave(&report.parent_id, instruments, venues, books, fx_book, now_ns))
        } else {
            None
        }
    }
}
