//! Deterministic discrete-event arbitrage simulator coordinating:
//! - Authoritative venue books (at exchange timestamps)
//! - Delayed strategy books (after one-way market-data latency)
//! - Cross-venue opportunity detection
//! - Two-leg independent order execution with latency & queue erosion
//! - Bounded one-leg inventory recovery & reconciliation
//! - Structured audit trail with correlation IDs and latency histograms

use crate::domain::book::{BookApplyOutcome, OrderBook};
use crate::domain::clock::{CorrelationId, DeterministicClock, DeterministicRng};
use crate::domain::events::{
    EventQueue, LegRole, MarketDataPayload, OrderRequest, OrderSide, RawFeedRecord, SimEvent,
    SimEventKind, TimeInForce,
};
use crate::domain::instrument::{BookKey, InstrumentRegistry, Isin, Mic};
use crate::domain::money::{Currency, Fixed6, FxQuote, Qty};
use crate::engine::detector::{DetectionRejection, DetectorConfig, OpportunityDetector};
use crate::engine::execution::{match_order_at_venue, ExecutionModelConfig};
use crate::engine::risk::{ArbAttempt, AttemptPhase, RiskCheckResult, RiskConfig, RiskManager};
use std::collections::HashMap;
use std::time::Instant;

#[derive(Debug, Clone)]
pub struct AuditRecord {
    pub sim_ts_ns: u64,
    pub correlation_id: Option<CorrelationId>,
    pub category: String,
    pub message: String,
}

#[derive(Debug, Clone, Default)]
pub struct LatencyStats {
    pub samples: usize,
    pub min_ns: u64,
    pub p50_ns: u64,
    pub p90_ns: u64,
    pub p95_ns: u64,
    pub p99_ns: u64,
    pub max_ns: u64,
    pub mean_ns: f64,
}

impl LatencyStats {
    pub fn from_samples(mut data: Vec<u64>) -> Self {
        if data.is_empty() {
            return Self::default();
        }
        data.sort_unstable();
        let n = data.len();
        let sum: u128 = data.iter().map(|&x| x as u128).sum();
        let pct = |p: f64| -> u64 {
            let idx = ((n - 1) as f64 * p).round() as usize;
            data[idx.min(n - 1)]
        };
        Self {
            samples: n,
            min_ns: data[0],
            p50_ns: pct(0.50),
            p90_ns: pct(0.90),
            p95_ns: pct(0.95),
            p99_ns: pct(0.99),
            max_ns: data[n - 1],
            mean_ns: (sum as f64) / (n as f64),
        }
    }
}

#[derive(Debug, Clone)]
pub struct SimulationReport {
    pub config_version: String,
    pub seed: u64,
    pub feed_records_ingested: u64,
    pub total_events_processed: u64,
    pub wall_time_ns: u64,
    pub events_per_sec: f64,
    pub sequence_gaps_detected: u64,
    pub snapshot_recoveries: u64,
    pub stale_quote_rejections: u64,
    pub invalid_book_rejections: u64,
    pub positive_headline_negative_net_count: u64,
    pub opportunities_detected: u64,
    pub attempts_submitted: u64,
    pub attempts_hedged_complete: u64,
    pub attempts_both_unfilled: u64,
    pub one_leg_events: u64,
    pub successful_recoveries: u64,
    pub escalated_recoveries: u64,
    pub risk_limit_blocks: u64,
    pub reconciliation_blocks: u64,
    pub kill_switch_triggered: bool,
    pub kill_switch_reason: Option<String>,
    pub ending_abs_inventory_shares: Qty,
    /// Accounting breakdown in reporting currency (EUR).
    pub expected_gross_pnl_eur: Fixed6,
    pub expected_net_pnl_eur: Fixed6,
    pub realized_net_pnl_eur: Fixed6,
    pub total_fees_eur: Fixed6,
    pub total_fx_cost_eur: Fixed6,
    pub total_unwind_cost_eur: Fixed6,
    pub max_drawdown_eur: Fixed6,
    /// Latency metrics.
    pub order_rtt_stats: LatencyStats,
    pub event_processing_ns_stats: LatencyStats,
    /// Raw per-event processing latency samples (populated only when `measure_per_event_latency = true`).
    pub event_processing_samples_ns: Vec<u64>,
    /// Sample of structured audit trail entries.
    pub audit_log: Vec<AuditRecord>,
}

#[derive(Debug, Clone)]
pub struct SimulatorConfig {
    pub config_version: String,
    pub seed: u64,
    pub detector: DetectorConfig,
    pub execution: ExecutionModelConfig,
    pub risk: RiskConfig,
    pub capture_audit_log: bool,
    pub measure_per_event_latency: bool,
}

pub struct ArbitrageSimulator {
    config: SimulatorConfig,
    registry: InstrumentRegistry,
}

impl ArbitrageSimulator {
    pub fn new(config: SimulatorConfig, registry: InstrumentRegistry) -> Self {
        Self { config, registry }
    }

    /// Execute a full deterministic replay of `feed` and return a complete `SimulationReport`.
    pub fn run(&self, feed: &[RawFeedRecord]) -> SimulationReport {
        let wall_start = Instant::now();
        let mut rng = DeterministicRng::new(self.config.seed);
        let mut queue = EventQueue::new();

        // Initialize independent authoritative venue books and strategy-perceived books.
        let mut venue_books: HashMap<BookKey, OrderBook> = HashMap::new();
        let mut strategy_books: HashMap<BookKey, OrderBook> = HashMap::new();
        for key in self.registry.all_book_keys() {
            venue_books.insert(key.clone(), OrderBook::new(key.clone()));
            strategy_books.insert(key.clone(), OrderBook::new(key));
        }

        // Schedule both authoritative venue updates and delayed strategy market-data deliveries.
        for rec in feed {
            let md_lat = match &rec.payload {
                MarketDataPayload::Snapshot { key, .. }
                | MarketDataPayload::Delta { key, .. }
                | MarketDataPayload::PublicTrade { key, .. } => self
                    .config
                    .execution
                    .profile_for(&key.mic)
                    .sample_md_latency(&mut rng),
                MarketDataPayload::FxUpdate(_) => self
                    .config
                    .execution
                    .default_latency
                    .sample_md_latency(&mut rng),
            };
            queue.push(
                rec.exchange_ts_ns,
                SimEvent::PRIO_VENUE_BOOK,
                SimEventKind::VenueBookUpdate {
                    exchange_ts_ns: rec.exchange_ts_ns,
                    payload: rec.payload.clone(),
                },
            );
            queue.push(
                rec.exchange_ts_ns.saturating_add(md_lat),
                SimEvent::PRIO_STRATEGY_MD,
                SimEventKind::StrategyMarketData {
                    exchange_ts_ns: rec.exchange_ts_ns,
                    payload: rec.payload.clone(),
                },
            );
        }

        let start_ns = feed.first().map(|r| r.exchange_ts_ns).unwrap_or(0);
        let mut clock = DeterministicClock::new(start_ns);
        let detector = OpportunityDetector::new(self.config.detector.clone());
        let mut risk = RiskManager::new(self.config.risk.clone());
        let mut fx_quotes: HashMap<(Currency, Currency), FxQuote> = HashMap::new();

        let mut next_corr_id: u64 = 1;
        let mut next_order_id: u64 = 1;
        let mut total_events: u64 = 0;
        let mut stale_quote_rejections: u64 = 0;
        let mut invalid_book_rejections: u64 = 0;
        let mut positive_headline_negative_net_count: u64 = 0;
        let mut opportunities_detected: u64 = 0;
        let mut attempts_submitted: u64 = 0;
        let mut expected_gross_pnl_eur = Fixed6::ZERO;
        let mut expected_net_pnl_eur = Fixed6::ZERO;

        let mut order_rtt_samples: Vec<u64> = Vec::new();
        let mut event_proc_samples: Vec<u64> = Vec::new();
        let mut audit_log: Vec<AuditRecord> = Vec::new();

        let mut log_audit = |ts: u64, cid: Option<CorrelationId>, cat: &str, msg: String| {
            if self.config.capture_audit_log {
                audit_log.push(AuditRecord {
                    sim_ts_ns: ts,
                    correlation_id: cid,
                    category: cat.to_string(),
                    message: msg,
                });
            }
        };

        while let Some(ev) = queue.pop() {
            let ev_wall = if self.config.measure_per_event_latency {
                Some(Instant::now())
            } else {
                None
            };
            total_events += 1;
            let _ = clock.advance_to(ev.sim_ts_ns);
            let now_ns = clock.now_ns();

            match ev.kind {
                SimEventKind::VenueBookUpdate {
                    exchange_ts_ns,
                    payload,
                } => {
                    apply_payload_to_book(&mut venue_books, exchange_ts_ns, now_ns, &payload);
                }
                SimEventKind::StrategyMarketData {
                    exchange_ts_ns,
                    payload,
                } => {
                    let mut touched_isin: Option<Isin> = None;
                    match &payload {
                        MarketDataPayload::FxUpdate(q) => {
                            fx_quotes.insert((q.base, q.quote), *q);
                        }
                        MarketDataPayload::Snapshot { key, .. }
                        | MarketDataPayload::Delta { key, .. }
                        | MarketDataPayload::PublicTrade { key, .. } => {
                            touched_isin = Some(key.isin.clone());
                            if let Some(outcome) = apply_payload_to_book(
                                &mut strategy_books,
                                exchange_ts_ns,
                                now_ns,
                                &payload,
                            ) {
                                match outcome {
                                    BookApplyOutcome::SequenceGapInvalidated {
                                        expected_seq,
                                        received_seq,
                                    } => {
                                        log_audit(
                                            now_ns,
                                            None,
                                            "BOOK_GAP",
                                            format!(
                                                "{key} invalidated: expected seq {expected_seq}, got {received_seq}"
                                            ),
                                        );
                                    }
                                    BookApplyOutcome::RecoveredFromSnapshot { seq } => {
                                        log_audit(
                                            now_ns,
                                            None,
                                            "BOOK_RECOVERY",
                                            format!("{key} recovered from snapshot at seq {seq}"),
                                        );
                                    }
                                    _ => {}
                                }
                            }
                        }
                    }

                    // Run opportunity detection for touched ISIN (or all ISINs on FX update).
                    let isins_to_scan: Vec<Isin> = match touched_isin {
                        Some(isin) => vec![isin],
                        None => self.registry.all_isins(),
                    };

                    for isin in isins_to_scan {
                        let (maybe_opp, rejections) = detector.scan_isin(
                            now_ns,
                            &isin,
                            &strategy_books,
                            &self.registry,
                            &fx_quotes,
                        );
                        for rej in rejections {
                            match rej {
                                DetectionRejection::QuoteStale { .. } => {
                                    stale_quote_rejections += 1
                                }
                                DetectionRejection::BookInvalid { .. } => {
                                    invalid_book_rejections += 1
                                }
                                DetectionRejection::PositiveHeadlineNegativeNet { .. } => {
                                    positive_headline_negative_net_count += 1
                                }
                                _ => {}
                            }
                        }

                        if let Some(opp) = maybe_opp {
                            opportunities_detected += 1;
                            match risk.check_new_entry(
                                now_ns,
                                &opp.isin,
                                opp.qty,
                                opp.buy_notional_eur,
                            ) {
                                RiskCheckResult::Allowed => {
                                    let cid = CorrelationId(next_corr_id);
                                    next_corr_id += 1;
                                    let buy_oid = next_order_id;
                                    next_order_id += 1;
                                    let sell_oid = next_order_id;
                                    next_order_id += 1;

                                    attempts_submitted += 1;
                                    expected_gross_pnl_eur =
                                        expected_gross_pnl_eur.add(opp.gross_pnl_eur);
                                    expected_net_pnl_eur =
                                        expected_net_pnl_eur.add(opp.net_pnl_eur);

                                    risk.register_attempt(ArbAttempt {
                                        correlation_id: cid,
                                        isin: opp.isin.clone(),
                                        buy_mic: opp.buy_mic.clone(),
                                        sell_mic: opp.sell_mic.clone(),
                                        target_qty: opp.qty,
                                        expected_net_pnl_eur: opp.net_pnl_eur,
                                        buy_order_id: buy_oid,
                                        sell_order_id: sell_oid,
                                        buy_done: false,
                                        sell_done: false,
                                        buy_filled_qty: 0,
                                        sell_filled_qty: 0,
                                        buy_fill_price_local: Fixed6::ZERO,
                                        sell_fill_price_local: Fixed6::ZERO,
                                        buy_notional_eur: Fixed6::ZERO,
                                        sell_notional_eur: Fixed6::ZERO,
                                        fees_eur: Fixed6::ZERO,
                                        fx_cost_eur: Fixed6::ZERO,
                                        unwind_order_id: None,
                                        unwind_in_flight: false,
                                        unwind_retries: 0,
                                        unwind_pnl_eur: Fixed6::ZERO,
                                        phase: AttemptPhase::PrimaryInFlight,
                                        started_ts_ns: now_ns,
                                        completed_ts_ns: None,
                                    });

                                    log_audit(
                                        now_ns,
                                        Some(cid),
                                        "ARB_SUBMIT",
                                        format!(
                                            "BUY {}@{} <= {} / SELL {}@{} >= {} qty={} gross={} net={} ({})",
                                            opp.isin,
                                            opp.buy_mic,
                                            opp.buy_limit_local,
                                            opp.isin,
                                            opp.sell_mic,
                                            opp.sell_limit_local,
                                            opp.qty,
                                            opp.gross_pnl_eur,
                                            opp.net_pnl_eur,
                                            opp.net_spread_bps
                                        ),
                                    );

                                    let buy_req = OrderRequest {
                                        order_id: buy_oid,
                                        correlation_id: cid,
                                        isin: opp.isin.clone(),
                                        mic: opp.buy_mic.clone(),
                                        side: OrderSide::Buy,
                                        limit_price: opp.buy_limit_local,
                                        qty: opp.qty,
                                        tif: TimeInForce::Ioc,
                                        role: LegRole::PrimaryBuy,
                                        observed_queue_ahead: opp.buy_touch_qty,
                                        sent_ts_ns: now_ns,
                                    };
                                    let sell_req = OrderRequest {
                                        order_id: sell_oid,
                                        correlation_id: cid,
                                        isin: opp.isin.clone(),
                                        mic: opp.sell_mic.clone(),
                                        side: OrderSide::Sell,
                                        limit_price: opp.sell_limit_local,
                                        qty: opp.qty,
                                        tif: TimeInForce::Ioc,
                                        role: LegRole::PrimarySell,
                                        observed_queue_ahead: opp.sell_touch_qty,
                                        sent_ts_ns: now_ns,
                                    };

                                    let buy_lat = self
                                        .config
                                        .execution
                                        .profile_for(&opp.buy_mic)
                                        .sample_order_latency(&mut rng);
                                    let sell_lat = self
                                        .config
                                        .execution
                                        .profile_for(&opp.sell_mic)
                                        .sample_order_latency(&mut rng);

                                    queue.push(
                                        now_ns.saturating_add(buy_lat),
                                        SimEvent::PRIO_VENUE_ORDER,
                                        SimEventKind::VenueOrderArrival(buy_req),
                                    );
                                    queue.push(
                                        now_ns.saturating_add(sell_lat),
                                        SimEvent::PRIO_VENUE_ORDER,
                                        SimEventKind::VenueOrderArrival(sell_req),
                                    );
                                }
                                RiskCheckResult::Blocked(reason) => {
                                    log_audit(now_ns, None, "RISK_BLOCK", reason);
                                }
                            }
                        }
                    }
                }
                SimEventKind::VenueOrderArrival(req) => {
                    let key = BookKey::new(req.isin.clone(), req.mic.clone());
                    let mut report = match venue_books.get_mut(&key) {
                        Some(vbook) => match_order_at_venue(
                            &req,
                            vbook,
                            now_ns,
                            &self.config.execution,
                            &mut rng,
                        ),
                        None => continue,
                    };
                    let ack_lat = self
                        .config
                        .execution
                        .profile_for(&req.mic)
                        .sample_ack_latency(&mut rng);
                    report.recv_ts_ns = now_ns.saturating_add(ack_lat);
                    let rtt_ns = report.recv_ts_ns.saturating_sub(req.sent_ts_ns);
                    order_rtt_samples.push(rtt_ns);
                    queue.push(
                        report.recv_ts_ns,
                        SimEvent::PRIO_STRATEGY_EXEC,
                        SimEventKind::StrategyExecReport(report),
                    );
                }
                SimEventKind::StrategyExecReport(report) => {
                    log_audit(
                        now_ns,
                        Some(report.correlation_id),
                        "EXEC_REPORT",
                        format!(
                            "oid={} {:?} {:?} {}@{} filled={}/{} avg_px={} status={:?} ({})",
                            report.order_id,
                            report.role,
                            report.side,
                            report.isin,
                            report.mic,
                            report.filled_qty,
                            report.requested_qty,
                            report.avg_fill_price,
                            report.status,
                            report.reason
                        ),
                    );

                    if let Some((cid, isin, residual)) =
                        risk.on_execution_report(&report, now_ns, &self.registry, &fx_quotes)
                    {
                        log_audit(
                            now_ns,
                            Some(cid),
                            "ONE_LEG_RISK",
                            format!(
                                "Unhedged residual {residual} shares in {isin}; initiating bounded unwind"
                            ),
                        );
                        let oid = next_order_id;
                        next_order_id += 1;
                        match risk.plan_bounded_unwind(
                            cid,
                            oid,
                            now_ns,
                            &strategy_books,
                            &self.registry,
                        ) {
                            Ok(Some(unwind_req)) => {
                                let lat = self
                                    .config
                                    .execution
                                    .profile_for(&unwind_req.mic)
                                    .sample_order_latency(&mut rng);
                                log_audit(
                                    now_ns,
                                    Some(cid),
                                    "UNWIND_SUBMIT",
                                    format!(
                                        "oid={} {:?} {}@{} qty={} limit={}",
                                        unwind_req.order_id,
                                        unwind_req.side,
                                        unwind_req.isin,
                                        unwind_req.mic,
                                        unwind_req.qty,
                                        unwind_req.limit_price
                                    ),
                                );
                                queue.push(
                                    now_ns.saturating_add(lat),
                                    SimEvent::PRIO_VENUE_ORDER,
                                    SimEventKind::VenueOrderArrival(unwind_req),
                                );
                            }
                            Ok(None) => {
                                queue.push(
                                    now_ns.saturating_add(self.config.risk.unwind_retry_delay_ns),
                                    SimEvent::PRIO_TIMER,
                                    SimEventKind::RecoveryTimer {
                                        correlation_id: cid,
                                        isin,
                                    },
                                );
                            }
                            Err(e) => {
                                log_audit(now_ns, Some(cid), "RECOVERY_ESCALATED", e);
                            }
                        }
                    }
                }
                SimEventKind::RecoveryTimer {
                    correlation_id,
                    isin,
                } => {
                    let oid = next_order_id;
                    next_order_id += 1;
                    match risk.plan_bounded_unwind(
                        correlation_id,
                        oid,
                        now_ns,
                        &strategy_books,
                        &self.registry,
                    ) {
                        Ok(Some(unwind_req)) => {
                            let lat = self
                                .config
                                .execution
                                .profile_for(&unwind_req.mic)
                                .sample_order_latency(&mut rng);
                            log_audit(
                                now_ns,
                                Some(correlation_id),
                                "UNWIND_RETRY",
                                format!(
                                    "oid={} {:?} {}@{} qty={} limit={}",
                                    unwind_req.order_id,
                                    unwind_req.side,
                                    unwind_req.isin,
                                    unwind_req.mic,
                                    unwind_req.qty,
                                    unwind_req.limit_price
                                ),
                            );
                            queue.push(
                                now_ns.saturating_add(lat),
                                SimEvent::PRIO_VENUE_ORDER,
                                SimEventKind::VenueOrderArrival(unwind_req),
                            );
                        }
                        Ok(None) => {
                            // Check if still needing recovery
                            if let Some(a) = risk.attempts.get(&correlation_id) {
                                if a.net_residual_qty() != 0 && !a.has_inflight_order() {
                                    queue.push(
                                        now_ns.saturating_add(self.config.risk.unwind_retry_delay_ns),
                                        SimEvent::PRIO_TIMER,
                                        SimEventKind::RecoveryTimer {
                                            correlation_id,
                                            isin,
                                        },
                                    );
                                }
                            }
                        }
                        Err(e) => {
                            log_audit(now_ns, Some(correlation_id), "RECOVERY_ESCALATED", e);
                        }
                    }
                }
            }

            if let Some(t0) = ev_wall {
                event_proc_samples.push(t0.elapsed().as_nanos() as u64);
            }
        }

        let wall_time_ns = wall_start.elapsed().as_nanos() as u64;
        let events_per_sec = if wall_time_ns > 0 {
            (total_events as f64) / ((wall_time_ns as f64) / 1_000_000_000.0)
        } else {
            0.0
        };

        let sequence_gaps_detected: u64 = strategy_books.values().map(|b| b.gap_count()).sum();
        let snapshot_recoveries: u64 = strategy_books.values().map(|b| b.recovery_count()).sum();

        let mut attempts_hedged_complete = 0u64;
        let mut attempts_both_unfilled = 0u64;
        for a in risk.attempts.values() {
            match a.phase {
                AttemptPhase::HedgedComplete => attempts_hedged_complete += 1,
                AttemptPhase::BothUnfilled => attempts_both_unfilled += 1,
                _ => {}
            }
        }

        SimulationReport {
            config_version: self.config.config_version.clone(),
            seed: self.config.seed,
            feed_records_ingested: feed.len() as u64,
            total_events_processed: total_events,
            wall_time_ns,
            events_per_sec,
            sequence_gaps_detected,
            snapshot_recoveries,
            stale_quote_rejections,
            invalid_book_rejections,
            positive_headline_negative_net_count,
            opportunities_detected,
            attempts_submitted,
            attempts_hedged_complete,
            attempts_both_unfilled,
            one_leg_events: risk.one_leg_events,
            successful_recoveries: risk.successful_recoveries,
            escalated_recoveries: risk.escalated_recoveries,
            risk_limit_blocks: risk.limit_blocks,
            reconciliation_blocks: risk.reconciliation_blocks,
            kill_switch_triggered: risk.kill_switch_triggered,
            kill_switch_reason: risk.kill_switch_reason.clone(),
            ending_abs_inventory_shares: risk.total_abs_open_inventory(),
            expected_gross_pnl_eur,
            expected_net_pnl_eur,
            realized_net_pnl_eur: risk.realized_pnl_eur,
            total_fees_eur: risk.total_fees_eur,
            total_fx_cost_eur: risk.total_fx_cost_eur,
            total_unwind_cost_eur: risk.total_unwind_cost_eur,
            max_drawdown_eur: risk.max_observed_drawdown_eur,
            order_rtt_stats: LatencyStats::from_samples(order_rtt_samples),
            event_processing_ns_stats: LatencyStats::from_samples(event_proc_samples.clone()),
            event_processing_samples_ns: event_proc_samples,
            audit_log,
        }
    }
}

fn apply_payload_to_book(
    books: &mut HashMap<BookKey, OrderBook>,
    exchange_ts_ns: u64,
    recv_ts_ns: u64,
    payload: &MarketDataPayload,
) -> Option<BookApplyOutcome> {
    match payload {
        MarketDataPayload::Snapshot {
            key,
            seq,
            bids,
            asks,
        } => books
            .get_mut(key)
            .map(|b| b.apply_snapshot(*seq, exchange_ts_ns, recv_ts_ns, bids, asks)),
        MarketDataPayload::Delta {
            key,
            seq,
            side,
            price,
            qty,
        } => books
            .get_mut(key)
            .map(|b| b.apply_delta(*seq, exchange_ts_ns, recv_ts_ns, *side, *price, *qty)),
        MarketDataPayload::PublicTrade {
            key,
            seq,
            aggressor_side,
            price,
            qty,
        } => {
            if let Some(book) = books.get_mut(key) {
                let consumed_side = aggressor_side.book_side_consumed();
                let current_qty = book.qty_at_price(consumed_side, *price);
                let new_qty = current_qty.saturating_sub(*qty);
                Some(book.apply_delta(
                    *seq,
                    exchange_ts_ns,
                    recv_ts_ns,
                    consumed_side,
                    *price,
                    new_qty,
                ))
            } else {
                None
            }
        }
        MarketDataPayload::FxUpdate(_) => None,
    }
}

#[allow(dead_code)]
fn _mic_marker(_m: &Mic) {}
