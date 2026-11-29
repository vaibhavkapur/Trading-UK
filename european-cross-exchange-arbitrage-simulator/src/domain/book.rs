//! Independent venue L2 Limit Order Book with strict sequence-number validation,
//! gap invalidation, snapshot recovery, and multi-level depth walking.

use crate::domain::instrument::BookKey;
use crate::domain::money::{Fixed6, Qty};
use std::collections::BTreeMap;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Side {
    Bid,
    Ask,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PriceLevel {
    pub price: Fixed6,
    pub qty: Qty,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BookState {
    /// No snapshot received yet.
    Uninitialized,
    /// Book is synchronized and safe for trading decisions.
    Valid,
    /// Sequence gap or crossed/corrupt state detected; book is invalidated until snapshot recovery.
    Invalidated {
        expected_seq: u64,
        received_seq: u64,
    },
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum BookApplyOutcome {
    Applied,
    /// Duplicate or already-processed sequence number safely ignored.
    IgnoredStaleSeq { seq: u64, last_seq: u64 },
    /// Sequence gap detected — book transitioned to `Invalidated`.
    SequenceGapInvalidated { expected_seq: u64, received_seq: u64 },
    /// Delta ignored because book is currently awaiting a snapshot after invalidation.
    DroppedWhileInvalidated { seq: u64 },
    /// Snapshot restored a previously uninitialized or invalidated book.
    RecoveredFromSnapshot { seq: u64 },
}

/// Depth walk result for filling up to `target_qty` shares.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DepthWalk {
    pub requested_qty: Qty,
    pub filled_qty: Qty,
    /// Exact total notional in the book's quote currency (`sum(level.price * level_fill)`).
    pub total_notional: Fixed6,
    /// Volume-weighted average price in quote currency (rounded conservatively).
    pub vwap: Fixed6,
    /// Worst (deepest) price touched.
    pub worst_price: Fixed6,
    pub levels_consumed: usize,
}

/// Independent L2 order book for one `(ISIN, MIC)` venue feed.
#[derive(Debug, Clone)]
pub struct OrderBook {
    pub key: BookKey,
    bids: BTreeMap<Fixed6, Qty>,
    asks: BTreeMap<Fixed6, Qty>,
    state: BookState,
    last_seq: u64,
    last_exchange_ts_ns: u64,
    last_recv_ts_ns: u64,
    gap_count: u64,
    recovery_count: u64,
}

impl OrderBook {
    pub fn new(key: BookKey) -> Self {
        Self {
            key,
            bids: BTreeMap::new(),
            asks: BTreeMap::new(),
            state: BookState::Uninitialized,
            last_seq: 0,
            last_exchange_ts_ns: 0,
            last_recv_ts_ns: 0,
            gap_count: 0,
            recovery_count: 0,
        }
    }

    pub fn state(&self) -> BookState {
        self.state
    }

    pub fn is_valid(&self) -> bool {
        self.state == BookState::Valid
    }

    pub fn last_seq(&self) -> u64 {
        self.last_seq
    }

    pub fn last_exchange_ts_ns(&self) -> u64 {
        self.last_exchange_ts_ns
    }

    pub fn last_recv_ts_ns(&self) -> u64 {
        self.last_recv_ts_ns
    }

    pub fn gap_count(&self) -> u64 {
        self.gap_count
    }

    pub fn recovery_count(&self) -> u64 {
        self.recovery_count
    }

    /// Apply a full L2 snapshot, recovering the book if uninitialized or invalidated.
    pub fn apply_snapshot(
        &mut self,
        seq: u64,
        exchange_ts_ns: u64,
        recv_ts_ns: u64,
        bids: &[PriceLevel],
        asks: &[PriceLevel],
    ) -> BookApplyOutcome {
        if self.state == BookState::Valid && seq <= self.last_seq {
            return BookApplyOutcome::IgnoredStaleSeq {
                seq,
                last_seq: self.last_seq,
            };
        }
        let was_invalidated = matches!(self.state, BookState::Invalidated { .. });
        self.bids.clear();
        self.asks.clear();
        for lvl in bids {
            if lvl.qty > 0 && lvl.price.micros() > 0 {
                self.bids.insert(lvl.price, lvl.qty);
            }
        }
        for lvl in asks {
            if lvl.qty > 0 && lvl.price.micros() > 0 {
                self.asks.insert(lvl.price, lvl.qty);
            }
        }
        self.last_seq = seq;
        self.last_exchange_ts_ns = exchange_ts_ns;
        self.last_recv_ts_ns = recv_ts_ns;
        self.state = BookState::Valid;

        if was_invalidated {
            self.recovery_count += 1;
            BookApplyOutcome::RecoveredFromSnapshot { seq }
        } else {
            BookApplyOutcome::Applied
        }
    }

    /// Apply an incremental L2 delta (`qty == 0` removes the level).
    /// Enforces strict contiguous sequence numbers (`seq == last_seq + 1`).
    /// Any forward gap invalidates the book until a subsequent snapshot arrives.
    pub fn apply_delta(
        &mut self,
        seq: u64,
        exchange_ts_ns: u64,
        recv_ts_ns: u64,
        side: Side,
        price: Fixed6,
        qty: Qty,
    ) -> BookApplyOutcome {
        match self.state {
            BookState::Uninitialized | BookState::Invalidated { .. } => {
                return BookApplyOutcome::DroppedWhileInvalidated { seq };
            }
            BookState::Valid => {}
        }

        if seq <= self.last_seq {
            return BookApplyOutcome::IgnoredStaleSeq {
                seq,
                last_seq: self.last_seq,
            };
        }

        let expected = self.last_seq + 1;
        if seq != expected {
            self.state = BookState::Invalidated {
                expected_seq: expected,
                received_seq: seq,
            };
            self.gap_count += 1;
            return BookApplyOutcome::SequenceGapInvalidated {
                expected_seq: expected,
                received_seq: seq,
            };
        }

        let levels = match side {
            Side::Bid => &mut self.bids,
            Side::Ask => &mut self.asks,
        };
        if qty <= 0 {
            levels.remove(&price);
        } else {
            levels.insert(price, qty);
        }
        self.last_seq = seq;
        self.last_exchange_ts_ns = exchange_ts_ns;
        self.last_recv_ts_ns = recv_ts_ns;
        BookApplyOutcome::Applied
    }

    /// Consume liquidity locally (used by the venue matching engine inside the simulator
    /// when orders execute against the venue's live book state).
    pub fn consume_liquidity(&mut self, side: Side, limit_price: Option<Fixed6>, qty: Qty) -> Vec<(Fixed6, Qty)> {
        let mut fills = Vec::new();
        let mut remaining = qty;
        if remaining <= 0 {
            return fills;
        }
        match side {
            // Buying consumes asks from lowest price upward.
            Side::Ask => {
                let mut depleted = Vec::new();
                for (&px, avail) in self.asks.iter_mut() {
                    if let Some(lim) = limit_price {
                        if px > lim {
                            break;
                        }
                    }
                    let take = remaining.min(*avail);
                    if take > 0 {
                        *avail -= take;
                        remaining -= take;
                        fills.push((px, take));
                        if *avail == 0 {
                            depleted.push(px);
                        }
                    }
                    if remaining == 0 {
                        break;
                    }
                }
                for px in depleted {
                    self.asks.remove(&px);
                }
            }
            // Selling consumes bids from highest price downward.
            Side::Bid => {
                let mut depleted = Vec::new();
                for (&px, avail) in self.bids.iter_mut().rev() {
                    if let Some(lim) = limit_price {
                        if px < lim {
                            break;
                        }
                    }
                    let take = remaining.min(*avail);
                    if take > 0 {
                        *avail -= take;
                        remaining -= take;
                        fills.push((px, take));
                        if *avail == 0 {
                            depleted.push(px);
                        }
                    }
                    if remaining == 0 {
                        break;
                    }
                }
                for px in depleted {
                    self.bids.remove(&px);
                }
            }
        }
        fills
    }

    pub fn best_bid(&self) -> Option<PriceLevel> {
        self.bids
            .iter()
            .next_back()
            .map(|(&price, &qty)| PriceLevel { price, qty })
    }

    pub fn best_ask(&self) -> Option<PriceLevel> {
        self.asks
            .iter()
            .next()
            .map(|(&price, &qty)| PriceLevel { price, qty })
    }

    pub fn top_bids(&self, depth: usize) -> Vec<PriceLevel> {
        self.bids
            .iter()
            .rev()
            .take(depth)
            .map(|(&price, &qty)| PriceLevel { price, qty })
            .collect()
    }

    pub fn top_asks(&self, depth: usize) -> Vec<PriceLevel> {
        self.asks
            .iter()
            .take(depth)
            .map(|(&price, &qty)| PriceLevel { price, qty })
            .collect()
    }

    /// Available quantity at or better than `price` on `side`.
    pub fn qty_at_price(&self, side: Side, price: Fixed6) -> Qty {
        match side {
            Side::Bid => self.bids.get(&price).copied().unwrap_or(0),
            Side::Ask => self.asks.get(&price).copied().unwrap_or(0),
        }
    }

    /// Walk depth on `side` to estimate executable notional & VWAP for `target_qty` shares.
    /// - `Side::Ask`: buying against asks (lowest ask first), VWAP rounded up (conservative cost).
    /// - `Side::Bid`: selling against bids (highest bid first), VWAP rounded down (conservative proceeds).
    pub fn walk_depth(&self, side: Side, target_qty: Qty) -> Option<DepthWalk> {
        if !self.is_valid() || target_qty <= 0 {
            return None;
        }
        let mut remaining = target_qty;
        let mut total_notional: i128 = 0;
        let mut worst_price = Fixed6::ZERO;
        let mut levels_consumed = 0usize;

        let mut visit = |px: Fixed6, avail: Qty| -> bool {
            if remaining == 0 || avail <= 0 {
                return remaining == 0;
            }
            let take = remaining.min(avail);
            total_notional += (px.micros() as i128) * (take as i128);
            worst_price = px;
            levels_consumed += 1;
            remaining -= take;
            remaining == 0
        };

        match side {
            Side::Ask => {
                for (&px, &avail) in &self.asks {
                    if visit(px, avail) {
                        break;
                    }
                }
            }
            Side::Bid => {
                for (&px, &avail) in self.bids.iter().rev() {
                    if visit(px, avail) {
                        break;
                    }
                }
            }
        }

        let filled_qty = target_qty - remaining;
        if filled_qty <= 0 {
            return None;
        }
        let vwap_raw = match side {
            // Ceil for buy cost
            Side::Ask => (total_notional + (filled_qty as i128) - 1) / (filled_qty as i128),
            // Floor for sell proceeds
            Side::Bid => total_notional / (filled_qty as i128),
        };
        Some(DepthWalk {
            requested_qty: target_qty,
            filled_qty,
            total_notional: Fixed6(total_notional as i64),
            vwap: Fixed6(vwap_raw as i64),
            worst_price,
            levels_consumed,
        })
    }

    /// Check if this book's quote is stale relative to `now_ns` and `max_age_ns`.
    pub fn is_stale(&self, now_ns: u64, max_age_ns: u64) -> bool {
        if !self.is_valid() {
            return true;
        }
        now_ns.saturating_sub(self.last_exchange_ts_ns) > max_age_ns
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::domain::instrument::{Isin, Mic};

    fn test_book() -> OrderBook {
        let key = BookKey::new(
            Isin::new("GB00BP6MXD84").unwrap(),
            Mic::new("XLON").unwrap(),
        );
        OrderBook::new(key)
    }

    #[test]
    fn sequence_gap_invalidates_until_snapshot_recovery() {
        let mut book = test_book();
        let snap_bids = vec![PriceLevel {
            price: Fixed6::parse_decimal("25.40").unwrap(),
            qty: 500,
        }];
        let snap_asks = vec![PriceLevel {
            price: Fixed6::parse_decimal("25.42").unwrap(),
            qty: 500,
        }];

        assert_eq!(
            book.apply_snapshot(10, 1_000, 1_100, &snap_bids, &snap_asks),
            BookApplyOutcome::Applied
        );
        assert!(book.is_valid());

        // Contiguous delta seq 11 succeeds
        assert_eq!(
            book.apply_delta(
                11,
                2_000,
                2_100,
                Side::Bid,
                Fixed6::parse_decimal("25.41").unwrap(),
                300
            ),
            BookApplyOutcome::Applied
        );
        assert_eq!(
            book.best_bid().unwrap().price,
            Fixed6::parse_decimal("25.41").unwrap()
        );

        // Gap: seq 13 arrives (12 missing) -> invalidated!
        assert_eq!(
            book.apply_delta(
                13,
                3_000,
                3_100,
                Side::Ask,
                Fixed6::parse_decimal("25.43").unwrap(),
                200
            ),
            BookApplyOutcome::SequenceGapInvalidated {
                expected_seq: 12,
                received_seq: 13
            }
        );
        assert!(!book.is_valid());
        assert_eq!(book.gap_count(), 1);
        assert!(book.walk_depth(Side::Ask, 100).is_none());

        // Further deltas are dropped while invalidated
        assert_eq!(
            book.apply_delta(
                14,
                4_000,
                4_100,
                Side::Ask,
                Fixed6::parse_decimal("25.44").unwrap(),
                200
            ),
            BookApplyOutcome::DroppedWhileInvalidated { seq: 14 }
        );
        assert!(!book.is_valid());

        // Snapshot recovery restores validity
        assert_eq!(
            book.apply_snapshot(15, 5_000, 5_100, &snap_bids, &snap_asks),
            BookApplyOutcome::RecoveredFromSnapshot { seq: 15 }
        );
        assert!(book.is_valid());
        assert_eq!(book.recovery_count(), 1);
        assert_eq!(book.last_seq(), 15);
    }

    #[test]
    fn depth_walk_computes_vwap_across_levels() {
        let mut book = test_book();
        let asks = vec![
            PriceLevel {
                price: Fixed6::parse_decimal("25.00").unwrap(),
                qty: 100,
            },
            PriceLevel {
                price: Fixed6::parse_decimal("25.10").unwrap(),
                qty: 200,
            },
        ];
        book.apply_snapshot(1, 100, 110, &[], &asks);
        let walk = book.walk_depth(Side::Ask, 200).unwrap();
        assert_eq!(walk.filled_qty, 200);
        assert_eq!(walk.levels_consumed, 2);
        // 100*25.00 + 100*25.10 = 5010.00 -> VWAP = 25.05
        assert_eq!(walk.vwap, Fixed6::parse_decimal("25.050000").unwrap());
    }
}
