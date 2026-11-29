use std::fmt;

use crate::domain::book::Side;
use crate::domain::instrument::InstrumentId;
use crate::domain::money::{Bps, Currency, Fixed6};
use crate::domain::venue::{OrderType, VenueId};

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ParentOrder {
    pub parent_id: String,
    pub correlation_id: String,
    pub instrument: InstrumentId,
    pub side: Side,
    pub target_qty: u64,
    /// Optional limit price expressed in `reporting_ccy`.
    pub limit_price: Option<Fixed6>,
    pub reporting_ccy: Currency,
    pub order_type: OrderType,
    pub is_short_sell: bool,
    pub created_ns: u64,
    /// Optional override for maximum participation per venue level.
    pub max_participation_bps: Option<Bps>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ParentOrderState {
    New,
    Routing,
    PartiallyFilled,
    PendingReconciliation,
    Filled,
    CompletedPartial,
    Canceled,
    Rejected,
}

impl ParentOrderState {
    pub fn as_str(self) -> &'static str {
        match self {
            ParentOrderState::New => "NEW",
            ParentOrderState::Routing => "ROUTING",
            ParentOrderState::PartiallyFilled => "PARTIALLY_FILLED",
            ParentOrderState::PendingReconciliation => "PENDING_RECONCILIATION",
            ParentOrderState::Filled => "FILLED",
            ParentOrderState::CompletedPartial => "COMPLETED_PARTIAL",
            ParentOrderState::Canceled => "CANCELED",
            ParentOrderState::Rejected => "REJECTED",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ChildOrderState {
    PendingNew,
    Accepted,
    PartiallyFilled,
    Filled,
    PendingCancel,
    Canceled,
    Rejected,
    Expired,
    /// Ambiguous state (e.g. ack timeout or venue disconnect before confirmation).
    /// Blocks failover for its reserved quantity until explicitly reconciled.
    Uncertain,
}

impl ChildOrderState {
    pub fn as_str(self) -> &'static str {
        match self {
            ChildOrderState::PendingNew => "PENDING_NEW",
            ChildOrderState::Accepted => "ACCEPTED",
            ChildOrderState::PartiallyFilled => "PARTIALLY_FILLED",
            ChildOrderState::Filled => "FILLED",
            ChildOrderState::PendingCancel => "PENDING_CANCEL",
            ChildOrderState::Canceled => "CANCELED",
            ChildOrderState::Rejected => "REJECTED",
            ChildOrderState::Expired => "EXPIRED",
            ChildOrderState::Uncertain => "UNCERTAIN",
        }
    }

    pub fn is_terminal(self) -> bool {
        matches!(
            self,
            ChildOrderState::Filled
                | ChildOrderState::Canceled
                | ChildOrderState::Rejected
                | ChildOrderState::Expired
        )
    }
}

impl fmt::Display for ChildOrderState {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ChildOrder {
    pub cl_ord_id: String,
    pub parent_id: String,
    pub correlation_id: String,
    pub venue: VenueId,
    pub instrument: InstrumentId,
    pub side: Side,
    pub order_type: OrderType,
    pub qty: u64,
    pub filled_qty: u64,
    /// Limit price sent to venue in venue's local quote currency.
    pub limit_price_local: Fixed6,
    pub quote_ccy: Currency,
    /// Expected all-in net price per unit in parent's reporting currency at routing decision time.
    pub expected_net_price_rep: Fixed6,
    /// Cumulative gross notional filled in local currency.
    pub cum_gross_local: Fixed6,
    /// Cumulative gross notional filled in reporting currency.
    pub cum_gross_rep: Fixed6,
    /// Cumulative fees + taxes in reporting currency.
    pub cum_fees_rep: Fixed6,
    pub state: ChildOrderState,
    pub created_ns: u64,
    pub last_update_ns: u64,
    pub wave: u32,
    pub reason: Option<String>,
}

impl ChildOrder {
    /// Quantity still reserved (outstanding / in-flight / uncertain) for this child order.
    /// Terminal orders always reserve 0.
    pub fn leaves_qty(&self) -> u64 {
        if self.state.is_terminal() {
            0
        } else {
            self.qty.saturating_sub(self.filled_qty)
        }
    }

    pub fn is_uncertain(&self) -> bool {
        self.state == ChildOrderState::Uncertain
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ExecType {
    Accepted,
    PartialFill,
    Fill,
    Canceled,
    Rejected,
    Expired,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ExecutionReport {
    pub exec_id: String,
    pub cl_ord_id: String,
    pub parent_id: String,
    pub venue: VenueId,
    pub exec_type: ExecType,
    pub last_qty: u64,
    /// Execution price in venue's local quote currency.
    pub last_price_local: Fixed6,
    pub quote_ccy: Currency,
    /// Venue fee + clearing + tax for this fill in reporting currency (computed conservatively).
    pub fee_rep: Fixed6,
    /// Gross fill notional converted to reporting currency.
    pub gross_rep: Fixed6,
    pub leaves_qty: u64,
    pub timestamp_ns: u64,
    pub text: Option<String>,
}

/// Out-of-band authoritative reconciliation confirmation for an `Uncertain` child order.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ReconciliationReport {
    pub cl_ord_id: String,
    pub parent_id: String,
    pub venue: VenueId,
    /// Authoritative cumulative filled quantity confirmed by venue drop-copy / query.
    pub confirmed_cum_qty: u64,
    /// Average fill price in local quote currency for any newly discovered fills.
    pub confirmed_avg_price_local: Fixed6,
    pub quote_ccy: Currency,
    pub confirmed_terminal_state: ChildOrderState,
    pub timestamp_ns: u64,
    pub note: String,
}
