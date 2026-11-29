//! Instrument identity (ISIN), European venue MICs (ISO 10383), fee schedules,
//! and cross-venue settlement / transfer assumptions.

use crate::domain::money::{Bps, Currency, Fixed6, RoundingMode};
use std::collections::HashMap;
use std::fmt;

/// ISO 10383 Market Identifier Code for fragmented European equities venues.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct Mic(pub String);

impl Mic {
    pub fn new(code: impl Into<String>) -> Result<Self, String> {
        let code = code.into().trim().to_uppercase();
        if code.len() != 4 || !code.chars().all(|c| c.is_ascii_alphanumeric()) {
            return Err(format!("Invalid ISO 10383 MIC '{code}': must be 4 alphanumeric chars"));
        }
        Ok(Mic(code))
    }

    pub fn as_str(&self) -> &str {
        &self.0
    }
}

impl fmt::Display for Mic {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

/// ISO 6166 International Securities Identification Number (economic identity).
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct Isin(pub String);

impl Isin {
    pub fn new(code: impl Into<String>) -> Result<Self, String> {
        let code = code.into().trim().to_uppercase();
        if code.len() != 12 || !code.chars().all(|c| c.is_ascii_alphanumeric()) {
            return Err(format!("Invalid ISO 6166 ISIN '{code}': must be 12 alphanumeric chars"));
        }
        Ok(Isin(code))
    }

    pub fn as_str(&self) -> &str {
        &self.0
    }
}

impl fmt::Display for Isin {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

/// Unique key identifying an order book on a specific venue for an economic instrument.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct BookKey {
    pub isin: Isin,
    pub mic: Mic,
}

impl BookKey {
    pub fn new(isin: Isin, mic: Mic) -> Self {
        Self { isin, mic }
    }
}

impl fmt::Display for BookKey {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}@{}", self.isin, self.mic)
    }
}

/// Venue-specific execution fee and settlement cost schedule.
#[derive(Debug, Clone)]
pub struct VenueFeeSchedule {
    pub mic: Mic,
    /// Taker fee in basis points (positive = cost).
    pub taker_fee_bps: Bps,
    /// Maker fee in basis points (can be negative for rebate).
    pub maker_fee_bps: Bps,
    /// Transaction tax / stamp duty in bps on buy legs (e.g., 50 bps UK SDRT unless market-maker exempt = 0).
    pub buy_tax_bps: Bps,
    /// Fixed per-execution clearing & CCP fee in the reporting currency (EUR).
    pub fixed_clearing_fee_eur: Fixed6,
    /// Cross-venue CSD realignment / settlement carry cost in bps (e.g., Euroclear UK <-> Euroclear NL).
    pub settlement_transfer_bps: Bps,
}

impl VenueFeeSchedule {
    /// Calculate total execution cost in reporting currency (EUR) for a fill of `notional_eur`.
    pub fn execution_cost_eur(&self, notional_eur: Fixed6, is_buy: bool, is_taker: bool) -> Fixed6 {
        let trade_bps = if is_taker {
            self.taker_fee_bps
        } else {
            self.maker_fee_bps
        };
        let tax_bps = if is_buy { self.buy_tax_bps } else { Bps::ZERO };
        let total_bps = trade_bps.add(tax_bps).add(self.settlement_transfer_bps);
        let var_fee = notional_eur.apply_bps(total_bps, RoundingMode::Ceil);
        var_fee.add(self.fixed_clearing_fee_eur)
    }
}

/// Mapping of an economic security (ISIN) on a specific trading venue (MIC).
#[derive(Debug, Clone)]
pub struct VenueListing {
    pub isin: Isin,
    pub mic: Mic,
    pub local_symbol: String,
    pub quote_currency: Currency,
    pub tick_size: Fixed6,
    pub lot_size: i64,
    pub csd: String,
}

/// Registry mapping economic ISINs across multiple European venues.
#[derive(Debug, Clone, Default)]
pub struct InstrumentRegistry {
    listings: HashMap<BookKey, VenueListing>,
    by_isin: HashMap<Isin, Vec<Mic>>,
    fees: HashMap<Mic, VenueFeeSchedule>,
}

impl InstrumentRegistry {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn register_listing(&mut self, listing: VenueListing) {
        let key = BookKey::new(listing.isin.clone(), listing.mic.clone());
        let mics = self.by_isin.entry(listing.isin.clone()).or_default();
        if !mics.contains(&listing.mic) {
            mics.push(listing.mic.clone());
            mics.sort();
        }
        self.listings.insert(key, listing);
    }

    pub fn register_fee_schedule(&mut self, schedule: VenueFeeSchedule) {
        self.fees.insert(schedule.mic.clone(), schedule);
    }

    pub fn listing(&self, key: &BookKey) -> Option<&VenueListing> {
        self.listings.get(key)
    }

    pub fn fee_schedule(&self, mic: &Mic) -> Option<&VenueFeeSchedule> {
        self.fees.get(mic)
    }

    pub fn venues_for_isin(&self, isin: &Isin) -> &[Mic] {
        self.by_isin.get(isin).map(|v| v.as_slice()).unwrap_or(&[])
    }

    pub fn all_isins(&self) -> Vec<Isin> {
        let mut isins: Vec<_> = self.by_isin.keys().cloned().collect();
        isins.sort();
        isins
    }

    pub fn all_book_keys(&self) -> Vec<BookKey> {
        let mut keys: Vec<_> = self.listings.keys().cloned().collect();
        keys.sort();
        keys
    }
}
