use std::collections::BTreeMap;
use std::fmt;

use crate::domain::instrument::AssetClass;
use crate::domain::money::{Bps, Currency, Fixed6};

#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct VenueId(pub String);

impl VenueId {
    pub fn new(code: impl Into<String>) -> Self {
        Self(code.into())
    }

    pub fn as_str(&self) -> &str {
        &self.0
    }
}

impl fmt::Display for VenueId {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum VenueStatus {
    Open,
    Halted,
    Auction,
    Closed,
    Disconnected,
}

impl VenueStatus {
    pub fn as_str(self) -> &'static str {
        match self {
            VenueStatus::Open => "OPEN",
            VenueStatus::Halted => "HALTED",
            VenueStatus::Auction => "AUCTION",
            VenueStatus::Closed => "CLOSED",
            VenueStatus::Disconnected => "DISCONNECTED",
        }
    }

    pub fn parse(s: &str) -> Result<Self, String> {
        match s.trim().to_ascii_uppercase().as_str() {
            "OPEN" => Ok(VenueStatus::Open),
            "HALTED" => Ok(VenueStatus::Halted),
            "AUCTION" => Ok(VenueStatus::Auction),
            "CLOSED" => Ok(VenueStatus::Closed),
            "DISCONNECTED" => Ok(VenueStatus::Disconnected),
            other => Err(format!("unsupported venue status: {other}")),
        }
    }

    pub fn is_routable(self) -> bool {
        matches!(self, VenueStatus::Open)
    }
}

impl fmt::Display for VenueStatus {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum VenueHealth {
    Healthy,
    Degraded,
    CircuitOpen,
}

impl VenueHealth {
    pub fn as_str(self) -> &'static str {
        match self {
            VenueHealth::Healthy => "HEALTHY",
            VenueHealth::Degraded => "DEGRADED",
            VenueHealth::CircuitOpen => "CIRCUIT_OPEN",
        }
    }

    pub fn is_routable(self) -> bool {
        !matches!(self, VenueHealth::CircuitOpen)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum OrderType {
    Limit,
    Ioc,
    Fok,
}

impl OrderType {
    pub fn as_str(self) -> &'static str {
        match self {
            OrderType::Limit => "LIMIT",
            OrderType::Ioc => "IOC",
            OrderType::Fok => "FOK",
        }
    }

    pub fn parse(s: &str) -> Result<Self, String> {
        match s.trim().to_ascii_uppercase().as_str() {
            "LIMIT" => Ok(OrderType::Limit),
            "IOC" => Ok(OrderType::Ioc),
            "FOK" => Ok(OrderType::Fok),
            other => Err(format!("unsupported order type: {other}")),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct VenueFeeSchedule {
    pub taker_fee_bps: Bps,
    pub maker_fee_bps: Bps,
    pub clearing_fee_bps: Bps,
    pub fixed_ticket_fee: Fixed6,
    pub fee_ccy: Currency,
}

impl VenueFeeSchedule {
    pub fn total_variable_taker_bps(&self) -> Bps {
        Bps(self.taker_fee_bps.0 + self.clearing_fee_bps.0)
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct VenueCapability {
    pub venue_id: VenueId,
    pub name: String,
    pub supported_assets: Vec<AssetClass>,
    pub supported_order_types: Vec<OrderType>,
    /// Nominal one-way network + gateway latency in microseconds.
    pub one_way_latency_us: u64,
    /// Deterministic jitter bound in microseconds.
    pub jitter_us: u64,
    /// Maximum fraction of visible depth at a level allowed to take (e.g., 10000 bps = 100%).
    pub max_participation_bps: Bps,
    pub allows_short_sell: bool,
    pub min_child_notional: Fixed6,
    pub fee_schedule: VenueFeeSchedule,
    /// Optional per-venue quoting currency override (e.g. a venue quoting a UK equity in GBP vs GBX or EUR).
    pub quote_ccy_override: Option<Currency>,
    /// Whether UK stamp duty exemption applies (e.g., intermediary relief vs non-exempt).
    pub stamp_duty_exempt: bool,
}

impl VenueCapability {
    pub fn supports_asset(&self, asset: AssetClass) -> bool {
        self.supported_assets.contains(&asset)
    }

    pub fn supports_order_type(&self, ot: OrderType) -> bool {
        self.supported_order_types.contains(&ot)
    }
}

#[derive(Debug, Clone, Default)]
pub struct VenueRegistry {
    capabilities: BTreeMap<VenueId, VenueCapability>,
    statuses: BTreeMap<VenueId, VenueStatus>,
}

impl VenueRegistry {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn register(&mut self, cap: VenueCapability, initial_status: VenueStatus) {
        let id = cap.venue_id.clone();
        self.capabilities.insert(id.clone(), cap);
        self.statuses.insert(id, initial_status);
    }

    pub fn get(&self, venue: &VenueId) -> Option<&VenueCapability> {
        self.capabilities.get(venue)
    }

    pub fn status(&self, venue: &VenueId) -> VenueStatus {
        self.statuses
            .get(venue)
            .copied()
            .unwrap_or(VenueStatus::Disconnected)
    }

    pub fn set_status(&mut self, venue: &VenueId, status: VenueStatus) {
        self.statuses.insert(venue.clone(), status);
    }

    pub fn all_venues(&self) -> impl Iterator<Item = (&VenueId, &VenueCapability)> {
        self.capabilities.iter()
    }
}
