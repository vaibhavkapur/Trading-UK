//! Bounded inventory controls, one-leg exposure detection, bounded unwind recovery,
//! circuit breakers, and pre-retry order reconciliation.

use crate::domain::book::{OrderBook, Side};
use crate::domain::clock::CorrelationId;
use crate::domain::events::{
    ExecutionReport, LegRole, OrderRequest, OrderSide, TimeInForce,
};
use crate::domain::instrument::{BookKey, InstrumentRegistry, Isin, Mic};
use crate::domain::money::{Bps, Currency, Fixed6, FxQuote, Qty, RoundingMode};
use crate::engine::detector::convert_with_staleness;
use std::collections::HashMap;

#[derive(Debug, Clone)]
pub struct RiskConfig {
    /// Maximum absolute net share inventory per ISIN before blocking new risk-increasing entries.
    pub max_abs_inventory_shares: Qty,
    /// Maximum total gross notional exposure across all open/in-flight legs (EUR).
    pub max_gross_notional_eur: Fixed6,
    /// Maximum tolerated realized drawdown (positive EUR threshold) before halting trading (kill switch).
    pub max_drawdown_eur: Fixed6,
    /// Maximum slippage in Bps tolerated when unwinding a one-legged fill passively/aggressively.
    pub max_unwind_slippage_bps: Bps,
    /// Maximum bounded recovery attempts per correlation ID before escalating to kill switch.
    pub max_unwind_retries: u32,
    /// Timeout (ns) before retrying a deferred/unfilled unwind after reconciliation.
    pub unwind_retry_delay_ns: u64,
    /// Minimum cooldown (ns) between new arbitrage entries on the same ISIN to prevent duplicate bursts.
    pub entry_cooldown_ns: u64,
    pub reporting_currency: Currency,
    pub max_fx_age_ns: u64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum AttemptPhase {
    /// Both primary legs submitted; awaiting execution reports before any retry (reconciliation gate).
    PrimaryInFlight,
    /// Both legs matched in quantity — cleanly hedged.
    HedgedComplete,
    /// Neither leg filled — flat, no residual inventory.
    BothUnfilled,
    /// One leg filled more than the other; recovery unwind order in flight.
    RecoveringUnwind {
        residual_qty: Qty,
        retries_used: u32,
    },
    /// One-legged exposure successfully flattened within bounded slippage.
    RecoveredFlat {
        unwind_pnl_eur: Fixed6,
        retries_used: u32,
    },
    /// Recovery exhausted retries or breached slippage cap — bounded risk halt triggered.
    RecoveryEscalated {
        residual_qty: Qty,
    },
}

#[derive(Debug, Clone)]
pub struct ArbAttempt {
    pub correlation_id: CorrelationId,
    pub isin: Isin,
    pub buy_mic: Mic,
    pub sell_mic: Mic,
    pub target_qty: Qty,
    pub expected_net_pnl_eur: Fixed6,
    pub buy_order_id: u64,
    pub sell_order_id: u64,
    pub buy_done: bool,
    pub sell_done: bool,
    pub buy_filled_qty: Qty,
    pub sell_filled_qty: Qty,
    pub buy_fill_price_local: Fixed6,
    pub sell_fill_price_local: Fixed6,
    pub buy_notional_eur: Fixed6,
    pub sell_notional_eur: Fixed6,
    pub fees_eur: Fixed6,
    pub fx_cost_eur: Fixed6,
    pub unwind_order_id: Option<u64>,
    pub unwind_in_flight: bool,
    pub unwind_retries: u32,
    pub unwind_pnl_eur: Fixed6,
    pub phase: AttemptPhase,
    pub started_ts_ns: u64,
    pub completed_ts_ns: Option<u64>,
}

impl ArbAttempt {
    /// Signed residual share inventory from this attempt (`> 0` = long residual, `< 0` = short residual).
    pub fn net_residual_qty(&self) -> Qty {
        self.buy_filled_qty - self.sell_filled_qty
    }

    pub fn has_inflight_order(&self) -> bool {
        (!self.buy_done) || (!self.sell_done) || self.unwind_in_flight
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum RiskCheckResult {
    Allowed,
    Blocked(String),
}

/// Risk manager & portfolio ledger with strict pre-trade limits, reconciliation gates,
/// and bounded one-leg inventory recovery.
#[derive(Debug, Clone)]
pub struct RiskManager {
    pub config: RiskConfig,
    /// Signed net share inventory by ISIN.
    pub net_inventory: HashMap<Isin, Qty>,
    /// Signed share position by `(ISIN, MIC)` to track cross-venue settlement balances.
    pub venue_positions: HashMap<BookKey, Qty>,
    /// Active and historical arbitrage attempts keyed by `CorrelationId`.
    pub attempts: HashMap<CorrelationId, ArbAttempt>,
    /// Last entry timestamp per ISIN.
    pub last_entry_ts: HashMap<Isin, u64>,
    /// Accounting accumulators (reporting currency EUR).
    pub realized_pnl_eur: Fixed6,
    pub peak_pnl_eur: Fixed6,
    pub max_observed_drawdown_eur: Fixed6,
    pub total_fees_eur: Fixed6,
    pub total_fx_cost_eur: Fixed6,
    pub total_unwind_cost_eur: Fixed6,
    /// Circuit breaker state.
    pub kill_switch_triggered: bool,
    pub kill_switch_reason: Option<String>,
    /// Telemetry counters.
    pub one_leg_events: u64,
    pub successful_recoveries: u64,
    pub escalated_recoveries: u64,
    pub reconciliation_blocks: u64,
    pub limit_blocks: u64,
}

impl RiskManager {
    pub fn new(config: RiskConfig) -> Self {
        Self {
            config,
            net_inventory: HashMap::new(),
            venue_positions: HashMap::new(),
            attempts: HashMap::new(),
            last_entry_ts: HashMap::new(),
            realized_pnl_eur: Fixed6::ZERO,
            peak_pnl_eur: Fixed6::ZERO,
            max_observed_drawdown_eur: Fixed6::ZERO,
            total_fees_eur: Fixed6::ZERO,
            total_fx_cost_eur: Fixed6::ZERO,
            total_unwind_cost_eur: Fixed6::ZERO,
            kill_switch_triggered: false,
            kill_switch_reason: None,
            one_leg_events: 0,
            successful_recoveries: 0,
            escalated_recoveries: 0,
            reconciliation_blocks: 0,
            limit_blocks: 0,
        }
    }

    pub fn active_inflight_for_isin(&self, isin: &Isin) -> bool {
        self.attempts
            .values()
            .any(|a| &a.isin == isin && a.has_inflight_order())
    }

    pub fn current_gross_inflight_eur(&self) -> Fixed6 {
        let mut total: i64 = 0;
        for a in self.attempts.values() {
            if a.has_inflight_order() {
                total += a.buy_notional_eur.micros() + a.sell_notional_eur.micros();
            }
        }
        Fixed6(total)
    }

    /// Enforce pre-trade limits and reconciliation gate before submitting a two-leg arbitrage attempt.
    pub fn check_new_entry(
        &mut self,
        now_ns: u64,
        isin: &Isin,
        qty: Qty,
        proposed_notional_eur: Fixed6,
    ) -> RiskCheckResult {
        if self.kill_switch_triggered {
            self.limit_blocks += 1;
            return RiskCheckResult::Blocked(format!(
                "Kill switch active: {}",
                self.kill_switch_reason.as_deref().unwrap_or("unspecified")
            ));
        }

        // Reconciliation gate: never open a new ambiguous pair while an earlier order for this ISIN is in-flight.
        if self.active_inflight_for_isin(isin) {
            self.reconciliation_blocks += 1;
            return RiskCheckResult::Blocked(
                "Reconciliation gate: previous order still in-flight for ISIN".into(),
            );
        }

        if let Some(&last_ts) = self.last_entry_ts.get(isin) {
            if now_ns.saturating_sub(last_ts) < self.config.entry_cooldown_ns {
                return RiskCheckResult::Blocked("Entry cooldown active".into());
            }
        }

        let current_inv = self.net_inventory.get(isin).copied().unwrap_or(0);
        if current_inv.abs() + qty > self.config.max_abs_inventory_shares {
            self.limit_blocks += 1;
            return RiskCheckResult::Blocked(format!(
                "Inventory limit breached: |{current_inv}| + {qty} > {}",
                self.config.max_abs_inventory_shares
            ));
        }

        let proposed_gross = self
            .current_gross_inflight_eur()
            .add(proposed_notional_eur.mul_qty(2));
        if proposed_gross > self.config.max_gross_notional_eur {
            self.limit_blocks += 1;
            return RiskCheckResult::Blocked(format!(
                "Gross notional limit breached: {proposed_gross} > {}",
                self.config.max_gross_notional_eur
            ));
        }

        RiskCheckResult::Allowed
    }

    pub fn register_attempt(&mut self, attempt: ArbAttempt) {
        self.last_entry_ts
            .insert(attempt.isin.clone(), attempt.started_ts_ns);
        self.attempts.insert(attempt.correlation_id, attempt);
    }

    /// Process an incoming execution report, updating positions, realized PnL, fees,
    /// and deciding whether bounded one-leg inventory recovery must be triggered.
    ///
    /// Returns `Some(residual_qty)` if both primary legs have reconciled and an unhedged
    /// residual remains requiring recovery.
    pub fn on_execution_report(
        &mut self,
        report: &ExecutionReport,
        now_ns: u64,
        registry: &InstrumentRegistry,
        fx_quotes: &HashMap<(Currency, Currency), FxQuote>,
    ) -> Option<(CorrelationId, Isin, Qty)> {
        let key = BookKey::new(report.isin.clone(), report.mic.clone());
        let listing = registry.listing(&key);
        let fee_sched = registry.fee_schedule(&report.mic);

        let (notional_mid_eur, notional_adj_eur, leg_fee_eur, leg_fx_cost_eur) =
            if report.filled_qty > 0 {
                let ccy = listing
                    .map(|l| l.quote_currency)
                    .unwrap_or(self.config.reporting_currency);
                let is_buy = report.side == OrderSide::Buy;
                let (mid, adj) = convert_with_staleness(
                    report.total_notional_local,
                    ccy,
                    self.config.reporting_currency,
                    is_buy,
                    now_ns,
                    // For execution accounting, allow fallback to latest FX even if aged
                    u64::MAX,
                    fx_quotes,
                )
                .unwrap_or((report.total_notional_local, report.total_notional_local));
                let fx_cost = if is_buy {
                    adj.sub(mid)
                } else {
                    mid.sub(adj)
                };
                let fee = fee_sched
                    .map(|s| s.execution_cost_eur(adj, is_buy, true))
                    .unwrap_or(Fixed6::ZERO);
                (mid, adj, fee, fx_cost)
            } else {
                (Fixed6::ZERO, Fixed6::ZERO, Fixed6::ZERO, Fixed6::ZERO)
            };

        // Update inventory & venue position immediately on any fill.
        if report.filled_qty > 0 {
            let signed_delta = match report.side {
                OrderSide::Buy => report.filled_qty,
                OrderSide::Sell => -report.filled_qty,
            };
            *self.net_inventory.entry(report.isin.clone()).or_insert(0) += signed_delta;
            *self.venue_positions.entry(key).or_insert(0) += signed_delta;
            self.total_fees_eur = self.total_fees_eur.add(leg_fee_eur);
            self.total_fx_cost_eur = self.total_fx_cost_eur.add(leg_fx_cost_eur);
        }

        let Some(attempt) = self.attempts.get_mut(&report.correlation_id) else {
            return None;
        };

        let _ = notional_mid_eur;
        attempt.fees_eur = attempt.fees_eur.add(leg_fee_eur);
        attempt.fx_cost_eur = attempt.fx_cost_eur.add(leg_fx_cost_eur);

        match report.role {
            LegRole::PrimaryBuy => {
                attempt.buy_done = true;
                attempt.buy_filled_qty += report.filled_qty;
                if report.filled_qty > 0 {
                    attempt.buy_fill_price_local = report.avg_fill_price;
                    attempt.buy_notional_eur = attempt.buy_notional_eur.add(notional_adj_eur);
                }
            }
            LegRole::PrimarySell => {
                attempt.sell_done = true;
                attempt.sell_filled_qty += report.filled_qty;
                if report.filled_qty > 0 {
                    attempt.sell_fill_price_local = report.avg_fill_price;
                    attempt.sell_notional_eur = attempt.sell_notional_eur.add(notional_adj_eur);
                }
            }
            LegRole::UnwindRecovery => {
                attempt.unwind_in_flight = false;
                if report.filled_qty > 0 {
                    match report.side {
                        OrderSide::Buy => {
                            attempt.buy_filled_qty += report.filled_qty;
                            attempt.buy_notional_eur =
                                attempt.buy_notional_eur.add(notional_adj_eur);
                        }
                        OrderSide::Sell => {
                            attempt.sell_filled_qty += report.filled_qty;
                            attempt.sell_notional_eur =
                                attempt.sell_notional_eur.add(notional_adj_eur);
                        }
                    }
                }
                let residual = attempt.net_residual_qty();
                if residual == 0 {
                    // Flattened! Account total PnL for this correlation ID.
                    let net_attempt_pnl = attempt
                        .sell_notional_eur
                        .sub(attempt.buy_notional_eur)
                        .sub(attempt.fees_eur);
                    attempt.unwind_pnl_eur = net_attempt_pnl;
                    attempt.phase = AttemptPhase::RecoveredFlat {
                        unwind_pnl_eur: net_attempt_pnl,
                        retries_used: attempt.unwind_retries,
                    };
                    attempt.completed_ts_ns = Some(now_ns);
                    let pnl_delta = net_attempt_pnl;
                    self.successful_recoveries += 1;
                    if pnl_delta.micros() < 0 {
                        self.total_unwind_cost_eur =
                            self.total_unwind_cost_eur.add(pnl_delta.abs());
                    }
                    self.record_realized_pnl(pnl_delta);
                    return None;
                } else {
                    // Still residual after unwind fill/cancel.
                    let cid = attempt.correlation_id;
                    let isin = attempt.isin.clone();
                    attempt.phase = AttemptPhase::RecoveringUnwind {
                        residual_qty: residual,
                        retries_used: attempt.unwind_retries,
                    };
                    return Some((cid, isin, residual));
                }
            }
        }

        // Only reconcile primary outcome once BOTH primary legs have returned execution reports.
        if attempt.buy_done && attempt.sell_done {
            let residual = attempt.net_residual_qty();
            if residual == 0 {
                if attempt.buy_filled_qty == 0 {
                    attempt.phase = AttemptPhase::BothUnfilled;
                    attempt.completed_ts_ns = Some(now_ns);
                } else {
                    let net_attempt_pnl = attempt
                        .sell_notional_eur
                        .sub(attempt.buy_notional_eur)
                        .sub(attempt.fees_eur);
                    attempt.phase = AttemptPhase::HedgedComplete;
                    attempt.completed_ts_ns = Some(now_ns);
                    self.record_realized_pnl(net_attempt_pnl);
                }
                None
            } else {
                // One-legged fill (or imbalanced partial fill) detected!
                self.one_leg_events += 1;
                attempt.phase = AttemptPhase::RecoveringUnwind {
                    residual_qty: residual,
                    retries_used: 0,
                };
                Some((attempt.correlation_id, attempt.isin.clone(), residual))
            }
        } else {
            None
        }
    }

    /// Build a bounded `UnwindRecovery` order to flatten a one-legged residual position.
    /// Enforces:
    /// - Reconciliation check: no unwind order already in flight for this correlation ID.
    /// - Retry budget: `unwind_retries < max_unwind_retries`.
    /// - Slippage cap: limit price bounded by `max_unwind_slippage_bps` from current touch.
    pub fn plan_bounded_unwind(
        &mut self,
        correlation_id: CorrelationId,
        next_order_id: u64,
        now_ns: u64,
        books: &HashMap<BookKey, OrderBook>,
        registry: &InstrumentRegistry,
    ) -> Result<Option<OrderRequest>, String> {
        let Some(attempt) = self.attempts.get_mut(&correlation_id) else {
            return Ok(None);
        };
        if attempt.has_inflight_order() {
            self.reconciliation_blocks += 1;
            return Ok(None);
        }
        let residual = attempt.net_residual_qty();
        if residual == 0 {
            return Ok(None);
        }

        if attempt.unwind_retries >= self.config.max_unwind_retries {
            attempt.phase = AttemptPhase::RecoveryEscalated {
                residual_qty: residual,
            };
            let isin_str = attempt.isin.to_string();
            let _ = attempt;
            self.escalated_recoveries += 1;
            self.trigger_kill_switch(format!(
                "{correlation_id}: unwind retries exhausted with residual {residual} shares in {isin_str}"
            ));
            return Err("Unwind retry budget exhausted; kill switch triggered".into());
        }

        // If residual > 0 (long), we must SELL to flatten. If residual < 0 (short), we must BUY to flatten.
        let unwind_side = if residual > 0 {
            OrderSide::Sell
        } else {
            OrderSide::Buy
        };
        let qty = residual.abs();

        // Pick best valid venue for unwinding (preferring the venue where the filled leg executed, else any valid venue).
        let preferred_mic = if residual > 0 {
            attempt.buy_mic.clone()
        } else {
            attempt.sell_mic.clone()
        };
        let mut candidate_mics = vec![preferred_mic];
        for m in registry.venues_for_isin(&attempt.isin) {
            if !candidate_mics.contains(m) {
                candidate_mics.push(m.clone());
            }
        }

        let mut chosen: Option<(Mic, Fixed6, Qty)> = None;
        for mic in candidate_mics {
            let key = BookKey::new(attempt.isin.clone(), mic.clone());
            if let Some(book) = books.get(&key) {
                if !book.is_valid() {
                    continue;
                }
                let lvl = match unwind_side {
                    OrderSide::Sell => book.best_bid(),
                    OrderSide::Buy => book.best_ask(),
                };
                if let Some(top) = lvl {
                    chosen = Some((mic, top.price, top.qty));
                    break;
                }
            }
        }

        let Some((mic, ref_px, touch_qty)) = chosen else {
            // Book currently invalid/empty; retry after delay without consuming full kill switch yet.
            attempt.unwind_retries += 1;
            return Ok(None);
        };

        // Bound the unwind price by `max_unwind_slippage_bps` from current touch.
        let slip_delta = ref_px.apply_bps(self.config.max_unwind_slippage_bps, RoundingMode::Ceil);
        let limit_price = match unwind_side {
            OrderSide::Sell => ref_px.sub(slip_delta),
            OrderSide::Buy => ref_px.add(slip_delta),
        };

        attempt.unwind_retries += 1;
        attempt.unwind_in_flight = true;
        attempt.unwind_order_id = Some(next_order_id);
        attempt.phase = AttemptPhase::RecoveringUnwind {
            residual_qty: residual,
            retries_used: attempt.unwind_retries,
        };

        Ok(Some(OrderRequest {
            order_id: next_order_id,
            correlation_id,
            isin: attempt.isin.clone(),
            mic,
            side: unwind_side,
            limit_price,
            qty,
            tif: TimeInForce::Ioc,
            role: LegRole::UnwindRecovery,
            observed_queue_ahead: touch_qty,
            sent_ts_ns: now_ns,
        }))
    }

    fn record_realized_pnl(&mut self, delta: Fixed6) {
        self.realized_pnl_eur = self.realized_pnl_eur.add(delta);
        if self.realized_pnl_eur > self.peak_pnl_eur {
            self.peak_pnl_eur = self.realized_pnl_eur;
        }
        let dd = self.peak_pnl_eur.sub(self.realized_pnl_eur);
        if dd > self.max_observed_drawdown_eur {
            self.max_observed_drawdown_eur = dd;
        }
        if dd > self.config.max_drawdown_eur {
            self.trigger_kill_switch(format!(
                "Drawdown limit breached: {dd} EUR > {} EUR",
                self.config.max_drawdown_eur
            ));
        }
    }

    pub fn trigger_kill_switch(&mut self, reason: String) {
        if !self.kill_switch_triggered {
            self.kill_switch_triggered = true;
            self.kill_switch_reason = Some(reason);
        }
    }

    pub fn total_abs_open_inventory(&self) -> Qty {
        self.net_inventory.values().map(|v| v.abs()).sum()
    }
}

#[allow(dead_code)]
fn _side_marker(_s: Side) {}
