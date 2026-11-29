//! Timestamped deterministic event queue and domain event types for market data,
//! FX updates, order arrivals at venue matching engines, and execution reports.

use crate::domain::book::{PriceLevel, Side};
use crate::domain::clock::CorrelationId;
use crate::domain::instrument::{BookKey, Isin, Mic};
use crate::domain::money::{Fixed6, FxQuote, Qty};
use std::cmp::Ordering;
use std::collections::BinaryHeap;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum OrderSide {
    Buy,
    Sell,
}

impl OrderSide {
    /// Book side consumed when crossing the spread as a taker.
    pub fn book_side_consumed(self) -> Side {
        match self {
            OrderSide::Buy => Side::Ask,
            OrderSide::Sell => Side::Bid,
        }
    }

    pub fn opposite(self) -> OrderSide {
        match self {
            OrderSide::Buy => OrderSide::Sell,
            OrderSide::Sell => OrderSide::Buy,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TimeInForce {
    /// Immediate-or-Cancel: fill available quantity immediately up to limit, cancel remainder.
    Ioc,
    /// Fill-or-Kill: fill entire quantity or cancel completely.
    Fok,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LegRole {
    PrimaryBuy,
    PrimarySell,
    UnwindRecovery,
}

#[derive(Debug, Clone)]
pub struct OrderRequest {
    pub order_id: u64,
    pub correlation_id: CorrelationId,
    pub isin: Isin,
    pub mic: Mic,
    pub side: OrderSide,
    pub limit_price: Fixed6,
    pub qty: Qty,
    pub tif: TimeInForce,
    pub role: LegRole,
    /// Quantity observed ahead in the queue when the signal was formed (for FIFO queue modeling).
    pub observed_queue_ahead: Qty,
    /// Timestamp when the strategy submitted the order.
    pub sent_ts_ns: u64,
}

#[derive(Debug, Clone)]
pub struct ExecutionReport {
    pub order_id: u64,
    pub correlation_id: CorrelationId,
    pub isin: Isin,
    pub mic: Mic,
    pub side: OrderSide,
    pub role: LegRole,
    pub requested_qty: Qty,
    pub filled_qty: Qty,
    pub avg_fill_price: Fixed6,
    pub total_notional_local: Fixed6,
    pub status: OrderStatus,
    pub venue_ts_ns: u64,
    pub recv_ts_ns: u64,
    pub reason: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum OrderStatus {
    Filled,
    PartiallyFilled,
    Cancelled,
    Rejected,
}

/// Raw venue market-data feed event as published by an exchange matching engine.
#[derive(Debug, Clone)]
pub enum MarketDataPayload {
    Snapshot {
        key: BookKey,
        seq: u64,
        bids: Vec<PriceLevel>,
        asks: Vec<PriceLevel>,
    },
    Delta {
        key: BookKey,
        seq: u64,
        side: Side,
        price: Fixed6,
        qty: Qty,
    },
    /// Public trade print at venue (models competing flow consuming FIFO queue & adverse selection).
    PublicTrade {
        key: BookKey,
        seq: u64,
        aggressor_side: OrderSide,
        price: Fixed6,
        qty: Qty,
    },
    FxUpdate(FxQuote),
}

#[derive(Debug, Clone)]
pub struct RawFeedRecord {
    pub exchange_ts_ns: u64,
    pub payload: MarketDataPayload,
}

/// Events processed by the deterministic discrete-event simulator.
#[derive(Debug, Clone)]
pub enum SimEventKind {
    /// Venue matching engine updates its authoritative book (happens at `exchange_ts_ns`).
    VenueBookUpdate {
        exchange_ts_ns: u64,
        payload: MarketDataPayload,
    },
    /// Market data packet arrives at the strategy engine (`exchange_ts_ns + md_latency_ns`).
    StrategyMarketData {
        exchange_ts_ns: u64,
        payload: MarketDataPayload,
    },
    /// Order packet arrives at the venue matching engine (`sent_ts_ns + order_latency_ns`).
    VenueOrderArrival(OrderRequest),
    /// Execution report arrives back at the strategy engine (`venue_ts_ns + ack_latency_ns`).
    StrategyExecReport(ExecutionReport),
    /// Scheduled timeout check for an open unhedged leg or reconciliation check.
    RecoveryTimer {
        correlation_id: CorrelationId,
        isin: Isin,
    },
}

#[derive(Debug, Clone)]
pub struct SimEvent {
    pub sim_ts_ns: u64,
    /// Deterministic tie-breaker: lower priority number runs first at identical timestamps,
    /// followed by strictly increasing insertion sequence.
    pub priority: u8,
    pub insert_seq: u64,
    pub kind: SimEventKind,
}

impl SimEvent {
    pub const PRIO_VENUE_BOOK: u8 = 0;
    pub const PRIO_VENUE_ORDER: u8 = 1;
    pub const PRIO_STRATEGY_EXEC: u8 = 2;
    pub const PRIO_STRATEGY_MD: u8 = 3;
    pub const PRIO_TIMER: u8 = 4;
}

impl PartialEq for SimEvent {
    fn eq(&self, other: &Self) -> bool {
        self.sim_ts_ns == other.sim_ts_ns
            && self.priority == other.priority
            && self.insert_seq == other.insert_seq
    }
}

impl Eq for SimEvent {}

impl PartialOrd for SimEvent {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl Ord for SimEvent {
    /// Reversed ordering so `BinaryHeap` acts as a deterministic min-heap.
    fn cmp(&self, other: &Self) -> Ordering {
        other
            .sim_ts_ns
            .cmp(&self.sim_ts_ns)
            .then_with(|| other.priority.cmp(&self.priority))
            .then_with(|| other.insert_seq.cmp(&self.insert_seq))
    }
}

/// Deterministic min-heap priority queue for discrete-event simulation.
#[derive(Debug, Default)]
pub struct EventQueue {
    heap: BinaryHeap<SimEvent>,
    next_seq: u64,
}

impl EventQueue {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn push(&mut self, sim_ts_ns: u64, priority: u8, kind: SimEventKind) {
        let insert_seq = self.next_seq;
        self.next_seq += 1;
        self.heap.push(SimEvent {
            sim_ts_ns,
            priority,
            insert_seq,
            kind,
        });
    }

    pub fn pop(&mut self) -> Option<SimEvent> {
        self.heap.pop()
    }

    pub fn len(&self) -> usize {
        self.heap.len()
    }

    pub fn is_empty(&self) -> bool {
        self.heap.is_empty()
    }
}
