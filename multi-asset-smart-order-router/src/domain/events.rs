use std::cmp::{Ordering, Reverse};
use std::collections::BinaryHeap;

use crate::domain::book::{PriceLevel, Side};
use crate::domain::instrument::InstrumentId;
use crate::domain::money::{Fixed6, FxQuote};
use crate::domain::order::{ChildOrder, ExecutionReport, ParentOrder, ReconciliationReport};
use crate::domain::venue::{VenueId, VenueStatus};

pub type TimestampNs = u64;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum EventPayload {
    BookSnapshot {
        venue: VenueId,
        instrument: InstrumentId,
        seq: u64,
        bids: Vec<PriceLevel>,
        asks: Vec<PriceLevel>,
    },
    BookDelta {
        venue: VenueId,
        instrument: InstrumentId,
        seq: u64,
        side: Side,
        price: Fixed6,
        qty: u64,
    },
    FxUpdate {
        quote: FxQuote,
    },
    VenueStatusChange {
        venue: VenueId,
        status: VenueStatus,
        reason: String,
    },
    ParentOrderSubmit {
        order: ParentOrder,
    },
    ChildOrderArrival {
        child: ChildOrder,
    },
    ExecutionReportArrival {
        report: ExecutionReport,
    },
    ChildAckTimeoutCheck {
        cl_ord_id: String,
        parent_id: String,
    },
    ReconciliationArrival {
        report: ReconciliationReport,
    },
    KillSwitchToggle {
        active: bool,
        reason: String,
    },
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ScheduledEvent {
    pub timestamp_ns: TimestampNs,
    pub seq_id: u64,
    pub payload: EventPayload,
}

impl Ord for ScheduledEvent {
    fn cmp(&self, other: &Self) -> Ordering {
        self.timestamp_ns
            .cmp(&other.timestamp_ns)
            .then_with(|| self.seq_id.cmp(&other.seq_id))
    }
}

impl PartialOrd for ScheduledEvent {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

/// Deterministic discrete-event priority queue ordered by `(timestamp_ns, seq_id)`.
#[derive(Debug, Default)]
pub struct EventQueue {
    heap: BinaryHeap<Reverse<ScheduledEvent>>,
    next_seq: u64,
}

impl EventQueue {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn push(&mut self, timestamp_ns: TimestampNs, payload: EventPayload) -> u64 {
        let seq_id = self.next_seq;
        self.next_seq += 1;
        self.heap.push(Reverse(ScheduledEvent {
            timestamp_ns,
            seq_id,
            payload,
        }));
        seq_id
    }

    pub fn pop(&mut self) -> Option<ScheduledEvent> {
        self.heap.pop().map(|Reverse(ev)| ev)
    }

    pub fn len(&self) -> usize {
        self.heap.len()
    }

    pub fn is_empty(&self) -> bool {
        self.heap.is_empty()
    }
}
