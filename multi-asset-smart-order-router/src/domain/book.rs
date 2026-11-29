use std::cmp::Reverse;
use std::collections::BTreeMap;
use std::fmt;

use crate::domain::instrument::InstrumentId;
use crate::domain::money::{Currency, Fixed6};
use crate::domain::venue::VenueId;

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub enum Side {
    Buy,
    Sell,
}

impl Side {
    pub fn as_str(self) -> &'static str {
        match self {
            Side::Buy => "BUY",
            Side::Sell => "SELL",
        }
    }

    pub fn parse(s: &str) -> Result<Self, String> {
        match s.trim().to_ascii_uppercase().as_str() {
            "BUY" | "BID" => Ok(Side::Buy),
            "SELL" | "ASK" | "OFFER" => Ok(Side::Sell),
            other => Err(format!("unsupported side: {other}")),
        }
    }
}

impl fmt::Display for Side {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PriceLevel {
    pub price: Fixed6,
    pub qty: u64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BookSyncState {
    Uninitialized,
    Synced,
    Desynced { expected_seq: u64, received_seq: u64 },
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum BookRejectReason {
    Uninitialized,
    Desynced { expected_seq: u64, received_seq: u64 },
    Stale { age_us: u64, max_staleness_us: u64 },
    Crossed { best_bid: Fixed6, best_ask: Fixed6 },
    EmptySide,
}

impl fmt::Display for BookRejectReason {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            BookRejectReason::Uninitialized => write!(f, "book uninitialized"),
            BookRejectReason::Desynced {
                expected_seq,
                received_seq,
            } => write!(
                f,
                "book sequence gap (expected {expected_seq}, got {received_seq})"
            ),
            BookRejectReason::Stale {
                age_us,
                max_staleness_us,
            } => write!(
                f,
                "book stale (age {age_us} us > limit {max_staleness_us} us)"
            ),
            BookRejectReason::Crossed { best_bid, best_ask } => {
                write!(f, "crossed book (bid {best_bid} >= ask {best_ask})")
            }
            BookRejectReason::EmptySide => write!(f, "no liquidity on opposing side"),
        }
    }
}

#[derive(Debug, Clone)]
pub struct OrderBook {
    pub venue: VenueId,
    pub instrument: InstrumentId,
    pub quote_ccy: Currency,
    bids: BTreeMap<Reverse<Fixed6>, u64>,
    asks: BTreeMap<Fixed6, u64>,
    pub last_seq: u64,
    pub sync_state: BookSyncState,
    pub last_update_ns: u64,
    pub gap_count: u64,
    pub snapshot_count: u64,
}

impl OrderBook {
    pub fn new(venue: VenueId, instrument: InstrumentId, quote_ccy: Currency) -> Self {
        Self {
            venue,
            instrument,
            quote_ccy,
            bids: BTreeMap::new(),
            asks: BTreeMap::new(),
            last_seq: 0,
            sync_state: BookSyncState::Uninitialized,
            last_update_ns: 0,
            gap_count: 0,
            snapshot_count: 0,
        }
    }

    /// Replace full L2 state with an authoritative snapshot, recovering any prior sequence gap.
    pub fn apply_snapshot(
        &mut self,
        seq: u64,
        ts_ns: u64,
        bids: &[PriceLevel],
        asks: &[PriceLevel],
    ) {
        self.bids.clear();
        self.asks.clear();
        for lvl in bids {
            if lvl.qty > 0 && lvl.price.0 > 0 {
                self.bids.insert(Reverse(lvl.price), lvl.qty);
            }
        }
        for lvl in asks {
            if lvl.qty > 0 && lvl.price.0 > 0 {
                self.asks.insert(lvl.price, lvl.qty);
            }
        }
        self.last_seq = seq;
        self.last_update_ns = ts_ns;
        self.sync_state = BookSyncState::Synced;
        self.snapshot_count += 1;
    }

    /// Apply an incremental L2 delta.
    /// Returns `Ok(true)` if applied, `Ok(false)` if stale/duplicate `seq <= last_seq`,
    /// or `Err(BookRejectReason)` if a sequence gap is detected (invalidating the book until snapshot recovery).
    pub fn apply_delta(
        &mut self,
        seq: u64,
        ts_ns: u64,
        side: Side,
        price: Fixed6,
        new_qty: u64,
    ) -> Result<bool, BookRejectReason> {
        match self.sync_state {
            BookSyncState::Uninitialized => return Err(BookRejectReason::Uninitialized),
            BookSyncState::Desynced {
                expected_seq,
                received_seq,
            } => {
                return Err(BookRejectReason::Desynced {
                    expected_seq,
                    received_seq,
                });
            }
            BookSyncState::Synced => {}
        }

        if seq <= self.last_seq {
            // Idempotent ignore of already-applied or older sequence number.
            return Ok(false);
        }

        let expected = self.last_seq + 1;
        if seq != expected {
            self.sync_state = BookSyncState::Desynced {
                expected_seq: expected,
                received_seq: seq,
            };
            self.gap_count += 1;
            return Err(BookRejectReason::Desynced {
                expected_seq: expected,
                received_seq: seq,
            });
        }

        match side {
            Side::Buy => {
                if new_qty == 0 {
                    self.bids.remove(&Reverse(price));
                } else {
                    self.bids.insert(Reverse(price), new_qty);
                }
            }
            Side::Sell => {
                if new_qty == 0 {
                    self.asks.remove(&price);
                } else {
                    self.asks.insert(price, new_qty);
                }
            }
        }

        self.last_seq = seq;
        self.last_update_ns = ts_ns;
        Ok(true)
    }

    pub fn best_bid(&self) -> Option<PriceLevel> {
        self.bids
            .iter()
            .next()
            .map(|(Reverse(p), &q)| PriceLevel { price: *p, qty: q })
    }

    pub fn best_ask(&self) -> Option<PriceLevel> {
        self.asks
            .iter()
            .next()
            .map(|(&p, &q)| PriceLevel { price: p, qty: q })
    }

    pub fn mid_price(&self) -> Option<Fixed6> {
        let b = self.best_bid()?.price;
        let a = self.best_ask()?.price;
        Some(Fixed6(((b.0 as i128 + a.0 as i128) / 2) as i64))
    }

    /// Return liquidity levels that an incoming aggressive `order_side` would take:
    /// - `Side::Buy` consumes asks from lowest price upward.
    /// - `Side::Sell` consumes bids from highest price downward.
    pub fn liquidity_for(&self, order_side: Side) -> Vec<PriceLevel> {
        match order_side {
            Side::Buy => self
                .asks
                .iter()
                .map(|(&price, &qty)| PriceLevel { price, qty })
                .collect(),
            Side::Sell => self
                .bids
                .iter()
                .map(|(Reverse(price), &qty)| PriceLevel { price: *price, qty })
                .collect(),
        }
    }

    /// Consume liquidity directly from the authoritative venue book during matching simulation.
    /// Returns list of `(fill_price, fill_qty)` slices up to `max_qty` and within `limit_price`.
    pub fn match_aggressive(
        &mut self,
        order_side: Side,
        max_qty: u64,
        limit_price: Fixed6,
    ) -> Vec<(Fixed6, u64)> {
        let mut remaining = max_qty;
        let mut fills = Vec::new();
        if remaining == 0 {
            return fills;
        }

        match order_side {
            Side::Buy => {
                let mut depleted = Vec::new();
                for (&price, qty) in self.asks.iter_mut() {
                    if price > limit_price || remaining == 0 {
                        break;
                    }
                    let take = remaining.min(*qty);
                    if take > 0 {
                        fills.push((price, take));
                        *qty -= take;
                        remaining -= take;
                        if *qty == 0 {
                            depleted.push(price);
                        }
                    }
                }
                for p in depleted {
                    self.asks.remove(&p);
                }
            }
            Side::Sell => {
                let mut depleted = Vec::new();
                for (Reverse(price), qty) in self.bids.iter_mut() {
                    if *price < limit_price || remaining == 0 {
                        break;
                    }
                    let take = remaining.min(*qty);
                    if take > 0 {
                        fills.push((*price, take));
                        *qty -= take;
                        remaining -= take;
                        if *qty == 0 {
                            depleted.push(Reverse(*price));
                        }
                    }
                }
                for p in depleted {
                    self.bids.remove(&p);
                }
            }
        }
        fills
    }

    pub fn validate_routable(
        &self,
        order_side: Side,
        now_ns: u64,
        max_staleness_us: u64,
    ) -> Result<(), BookRejectReason> {
        match self.sync_state {
            BookSyncState::Uninitialized => return Err(BookRejectReason::Uninitialized),
            BookSyncState::Desynced {
                expected_seq,
                received_seq,
            } => {
                return Err(BookRejectReason::Desynced {
                    expected_seq,
                    received_seq,
                });
            }
            BookSyncState::Synced => {}
        }

        if now_ns > self.last_update_ns {
            let age_us = (now_ns - self.last_update_ns) / 1_000;
            if age_us > max_staleness_us {
                return Err(BookRejectReason::Stale {
                    age_us,
                    max_staleness_us,
                });
            }
        }

        if let (Some(bid), Some(ask)) = (self.best_bid(), self.best_ask()) {
            if bid.price >= ask.price {
                return Err(BookRejectReason::Crossed {
                    best_bid: bid.price,
                    best_ask: ask.price,
                });
            }
        }

        let has_liq = match order_side {
            Side::Buy => !self.asks.is_empty(),
            Side::Sell => !self.bids.is_empty(),
        };
        if !has_liq {
            return Err(BookRejectReason::EmptySide);
        }

        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sequence_gap_invalidates_until_snapshot_recovery() {
        let mut book = OrderBook::new(
            VenueId::new("XLON"),
            InstrumentId::new("AZN.L"),
            Currency::GBX,
        );
        book.apply_snapshot(
            10,
            1_000_000,
            &[PriceLevel {
                price: Fixed6::from_int(11500),
                qty: 500,
            }],
            &[PriceLevel {
                price: Fixed6::from_int(11505),
                qty: 400,
            }],
        );
        assert!(book.validate_routable(Side::Buy, 1_500_000, 5_000).is_ok());

        // Normal seq 11 works
        assert_eq!(
            book.apply_delta(11, 1_100_000, Side::Sell, Fixed6::from_int(11505), 350),
            Ok(true)
        );
        // Duplicate seq 11 ignored
        assert_eq!(
            book.apply_delta(11, 1_150_000, Side::Sell, Fixed6::from_int(11505), 300),
            Ok(false)
        );
        // Gap: seq 13 (missing 12) invalidates book
        let gap = book.apply_delta(13, 1_200_000, Side::Sell, Fixed6::from_int(11505), 200);
        assert!(matches!(
            gap,
            Err(BookRejectReason::Desynced {
                expected_seq: 12,
                received_seq: 13
            })
        ));
        assert!(book.validate_routable(Side::Buy, 1_250_000, 5_000).is_err());

        // Snapshot recovers book
        book.apply_snapshot(
            15,
            1_300_000,
            &[PriceLevel {
                price: Fixed6::from_int(11500),
                qty: 500,
            }],
            &[PriceLevel {
                price: Fixed6::from_int(11505),
                qty: 200,
            }],
        );
        assert!(book.validate_routable(Side::Buy, 1_350_000, 5_000).is_ok());
        assert_eq!(book.gap_count, 1);
        assert_eq!(book.snapshot_count, 2);
    }
}
