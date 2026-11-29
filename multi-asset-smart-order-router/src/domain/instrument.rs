use std::collections::BTreeMap;
use std::fmt;

use crate::domain::money::{Bps, Currency, Fixed6, RoundingMode, div_round_i128};
use crate::domain::venue::VenueId;

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub enum AssetClass {
    UkEquity,
    EuEquity,
    FxSpot,
    GovtBond,
}

impl AssetClass {
    pub fn as_str(self) -> &'static str {
        match self {
            AssetClass::UkEquity => "UK_EQUITY",
            AssetClass::EuEquity => "EU_EQUITY",
            AssetClass::FxSpot => "FX_SPOT",
            AssetClass::GovtBond => "GOVT_BOND",
        }
    }

    pub fn parse(s: &str) -> Result<Self, String> {
        match s.trim().to_ascii_uppercase().as_str() {
            "UK_EQUITY" => Ok(AssetClass::UkEquity),
            "EU_EQUITY" => Ok(AssetClass::EuEquity),
            "FX_SPOT" => Ok(AssetClass::FxSpot),
            "GOVT_BOND" => Ok(AssetClass::GovtBond),
            other => Err(format!("unsupported asset class: {other}")),
        }
    }
}

impl fmt::Display for AssetClass {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct InstrumentId(pub String);

impl InstrumentId {
    pub fn new(id: impl Into<String>) -> Self {
        Self(id.into())
    }

    pub fn as_str(&self) -> &str {
        &self.0
    }
}

impl fmt::Display for InstrumentId {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Instrument {
    pub id: InstrumentId,
    pub isin: String,
    pub asset_class: AssetClass,
    pub default_quote_ccy: Currency,
    pub settlement_ccy: Currency,
    /// Minimum price increment in local quote currency.
    pub tick_size: Fixed6,
    /// Lot size in discrete order units (e.g., 1 share for equities, 1_000 units for FX/bonds).
    pub lot_size: u64,
    /// Minimum order quantity in discrete units.
    pub min_order_qty: u64,
    /// Minimum order notional in settlement currency.
    pub min_notional: Fixed6,
    /// Buy-side transaction tax / stamp duty (e.g., UK SDRT if non-exempt).
    pub buy_tax_bps: Bps,
    /// Primary listing / reference venue (used for single-venue baseline comparison).
    pub primary_venue: VenueId,
    /// Eligible venues authorized for this instrument.
    pub eligible_venues: Vec<VenueId>,
}

impl Instrument {
    /// Floor `qty` to a valid multiple of `lot_size`.
    pub fn floor_to_lot(&self, qty: u64) -> u64 {
        if self.lot_size == 0 {
            return qty;
        }
        (qty / self.lot_size) * self.lot_size
    }

    pub fn is_valid_lot(&self, qty: u64) -> bool {
        qty >= self.min_order_qty && (self.lot_size == 0 || qty % self.lot_size == 0)
    }

    pub fn is_valid_tick(&self, price: Fixed6) -> bool {
        if self.tick_size.0 <= 0 {
            return price.0 > 0;
        }
        price.0 > 0 && (price.0 % self.tick_size.0 == 0)
    }

    /// Align price to valid tick size using explicit rounding mode.
    pub fn align_to_tick(&self, price: Fixed6, mode: RoundingMode) -> Fixed6 {
        if self.tick_size.0 <= 0 {
            return price;
        }
        let ticks = div_round_i128(price.0 as i128, self.tick_size.0 as i128, mode);
        Fixed6((ticks * self.tick_size.0 as i128) as i64)
    }

    pub fn is_venue_eligible(&self, venue: &VenueId) -> bool {
        self.eligible_venues.iter().any(|v| v == venue)
    }
}

#[derive(Debug, Clone, Default)]
pub struct InstrumentRegistry {
    instruments: BTreeMap<InstrumentId, Instrument>,
}

impl InstrumentRegistry {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn register(&mut self, instrument: Instrument) {
        self.instruments.insert(instrument.id.clone(), instrument);
    }

    pub fn get(&self, id: &InstrumentId) -> Option<&Instrument> {
        self.instruments.get(id)
    }

    pub fn iter(&self) -> impl Iterator<Item = (&InstrumentId, &Instrument)> {
        self.instruments.iter()
    }
}
