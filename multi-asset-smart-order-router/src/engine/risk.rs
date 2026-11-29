use std::collections::BTreeMap;

use crate::domain::book::{OrderBook, Side};
use crate::domain::instrument::Instrument;
use crate::domain::money::{Bps, Fixed6, RoundingMode};
use crate::domain::order::ParentOrder;
use crate::domain::venue::{VenueCapability, VenueHealth, VenueId, VenueStatus};

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RiskConfig {
    pub max_book_staleness_us: u64,
    pub max_fx_staleness_us: u64,
    pub max_parent_notional_rep: Fixed6,
    pub max_child_notional_rep: Fixed6,
    /// Maximum allowed deviation of parent limit price from consolidated mid (in bps).
    pub price_collar_bps: Bps,
    /// Consecutive venue rejects required to open venue circuit breaker.
    pub max_consecutive_rejects: u32,
    /// Consecutive ack timeouts required to open venue circuit breaker.
    pub max_consecutive_timeouts: u32,
    /// Bounded number of failover/re-route waves per parent order.
    pub max_re_route_waves: u32,
    /// Ack timeout in microseconds before a pending child order becomes Uncertain.
    pub ack_timeout_us: u64,
}

impl Default for RiskConfig {
    fn default() -> Self {
        Self {
            max_book_staleness_us: 2_000_000,            // 2 s
            max_fx_staleness_us: 5_000_000,              // 5 s
            max_parent_notional_rep: Fixed6::from_int(25_000_000),
            max_child_notional_rep: Fixed6::from_int(10_000_000),
            price_collar_bps: Bps::from_bps(500),        // 5%
            max_consecutive_rejects: 3,
            max_consecutive_timeouts: 1,
            max_re_route_waves: 4,
            ack_timeout_us: 50_000,                      // 50 ms
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct VenueHealthStats {
    pub health: VenueHealth,
    pub consecutive_rejects: u32,
    pub consecutive_timeouts: u32,
    pub total_fills: u64,
    pub total_rejects: u64,
    pub total_timeouts: u64,
    pub last_reason: Option<String>,
}

impl Default for VenueHealthStats {
    fn default() -> Self {
        Self {
            health: VenueHealth::Healthy,
            consecutive_rejects: 0,
            consecutive_timeouts: 0,
            total_fills: 0,
            total_rejects: 0,
            total_timeouts: 0,
            last_reason: None,
        }
    }
}

#[derive(Debug, Clone)]
pub struct RiskEngine {
    pub config: RiskConfig,
    pub kill_switch_active: bool,
    pub kill_switch_reason: Option<String>,
    venue_health: BTreeMap<VenueId, VenueHealthStats>,
}

impl RiskEngine {
    pub fn new(config: RiskConfig) -> Self {
        Self {
            config,
            kill_switch_active: false,
            kill_switch_reason: None,
            venue_health: BTreeMap::new(),
        }
    }

    pub fn set_kill_switch(&mut self, active: bool, reason: impl Into<String>) {
        self.kill_switch_active = active;
        self.kill_switch_reason = if active { Some(reason.into()) } else { None };
    }

    pub fn venue_health(&self, venue: &VenueId) -> VenueHealth {
        self.venue_health
            .get(venue)
            .map(|s| s.health)
            .unwrap_or(VenueHealth::Healthy)
    }

    pub fn venue_stats(&self, venue: &VenueId) -> VenueHealthStats {
        self.venue_health.get(venue).cloned().unwrap_or_default()
    }

    pub fn all_venue_stats(&self) -> &BTreeMap<VenueId, VenueHealthStats> {
        &self.venue_health
    }

    pub fn record_venue_fill(&mut self, venue: &VenueId) {
        let entry = self.venue_health.entry(venue.clone()).or_default();
        entry.consecutive_rejects = 0;
        entry.consecutive_timeouts = 0;
        entry.total_fills += 1;
        if entry.health == VenueHealth::Degraded {
            entry.health = VenueHealth::Healthy;
            entry.last_reason = None;
        }
    }

    pub fn record_venue_reject(&mut self, venue: &VenueId, reason: &str) {
        let entry = self.venue_health.entry(venue.clone()).or_default();
        entry.consecutive_rejects += 1;
        entry.total_rejects += 1;
        entry.last_reason = Some(reason.to_string());
        if entry.consecutive_rejects >= self.config.max_consecutive_rejects {
            entry.health = VenueHealth::CircuitOpen;
        } else {
            entry.health = VenueHealth::Degraded;
        }
    }

    pub fn record_venue_timeout(&mut self, venue: &VenueId, reason: &str) {
        let entry = self.venue_health.entry(venue.clone()).or_default();
        entry.consecutive_timeouts += 1;
        entry.total_timeouts += 1;
        entry.last_reason = Some(reason.to_string());
        if entry.consecutive_timeouts >= self.config.max_consecutive_timeouts {
            entry.health = VenueHealth::CircuitOpen;
        } else {
            entry.health = VenueHealth::Degraded;
        }
    }

    pub fn reset_venue_health(&mut self, venue: &VenueId) {
        let entry = self.venue_health.entry(venue.clone()).or_default();
        entry.health = VenueHealth::Healthy;
        entry.consecutive_rejects = 0;
        entry.consecutive_timeouts = 0;
        entry.last_reason = None;
    }

    pub fn validate_parent_order(
        &self,
        order: &ParentOrder,
        instrument: &Instrument,
        ref_mid_rep: Option<Fixed6>,
    ) -> Result<(), String> {
        if self.kill_switch_active {
            return Err(format!(
                "kill switch active: {}",
                self.kill_switch_reason
                    .as_deref()
                    .unwrap_or("unspecified")
            ));
        }

        if order.target_qty == 0 {
            return Err("parent target_qty must be > 0".to_string());
        }

        if !instrument.is_valid_lot(order.target_qty) {
            return Err(format!(
                "parent qty {} violates min_qty {} / lot_size {} for {}",
                order.target_qty, instrument.min_order_qty, instrument.lot_size, instrument.id
            ));
        }

        if let Some(mid) = ref_mid_rep {
            if mid.0 <= 0 {
                return Err("invalid non-positive reference mid price".to_string());
            }
            let est_notional = mid.mul_qty(order.target_qty);
            if est_notional > self.config.max_parent_notional_rep {
                return Err(format!(
                    "parent notional {} exceeds max limit {}",
                    est_notional, self.config.max_parent_notional_rep
                ));
            }
            if let Some(limit) = order.limit_price {
                let collar = mid.mul_bps(self.config.price_collar_bps, RoundingMode::Ceil);
                match order.side {
                    Side::Buy => {
                        if limit > mid.saturating_add(collar) {
                            return Err(format!(
                                "buy limit {} breaches upper collar {} (mid {}, collar {})",
                                limit,
                                mid.saturating_add(collar),
                                mid,
                                self.config.price_collar_bps
                            ));
                        }
                    }
                    Side::Sell => {
                        if limit < mid.saturating_sub(collar) {
                            return Err(format!(
                                "sell limit {} breaches lower collar {} (mid {}, collar {})",
                                limit,
                                mid.saturating_sub(collar),
                                mid,
                                self.config.price_collar_bps
                            ));
                        }
                    }
                }
            }
        }

        Ok(())
    }

    pub fn validate_venue_eligibility(
        &self,
        parent: &ParentOrder,
        instrument: &Instrument,
        venue: &VenueCapability,
        status: VenueStatus,
        book: Option<&OrderBook>,
        now_ns: u64,
    ) -> Result<(), String> {
        if self.kill_switch_active {
            return Err("kill switch active".to_string());
        }
        if !instrument.is_venue_eligible(&venue.venue_id) {
            return Err(format!("venue {} not eligible for {}", venue.venue_id, instrument.id));
        }
        if !venue.supports_asset(instrument.asset_class) {
            return Err(format!(
                "venue {} does not support asset class {}",
                venue.venue_id, instrument.asset_class
            ));
        }
        if !venue.supports_order_type(parent.order_type) {
            return Err(format!(
                "venue {} does not support order type {}",
                venue.venue_id,
                parent.order_type.as_str()
            ));
        }
        if parent.is_short_sell && !venue.allows_short_sell {
            return Err(format!("venue {} prohibits short selling", venue.venue_id));
        }
        if !status.is_routable() {
            return Err(format!("venue {} status is {}", venue.venue_id, status));
        }
        let health = self.venue_health(&venue.venue_id);
        if !health.is_routable() {
            return Err(format!(
                "venue {} circuit breaker is {}",
                venue.venue_id,
                health.as_str()
            ));
        }
        let Some(ob) = book else {
            return Err(format!("no L2 book for {}", venue.venue_id));
        };
        ob.validate_routable(parent.side, now_ns, self.config.max_book_staleness_us)
            .map_err(|r| format!("venue {} book unusable: {r}", venue.venue_id))?;

        Ok(())
    }
}
