"""Broker adapter port interfaces separating domain logic from external transports."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from typing import Any, Dict, List, Optional, Protocol

from ..domain.capabilities import BrokerCapability
from ..domain.models import (
    AccountSnapshot,
    BrokerId,
    CanonicalOrder,
    CredentialStatus,
    Fill,
    Instrument,
    OrderState,
    Position,
    Quote,
)


class FaultType(str, Enum):
    """Deterministic fault modes supported by fixture adapters for testing and runbook drills."""

    DROP_AFTER_ACCEPT = "DROP_AFTER_ACCEPT"       # Broker accepts order, then transport drops -> UNKNOWN!
    TIMEOUT_BEFORE_ACCEPT = "TIMEOUT_BEFORE_ACCEPT"  # Network timeout before broker sees order -> UNKNOWN until reconciled!
    HTTP_503 = "HTTP_503"                         # Broker 503 unavailable (definite failure before accept)
    RATE_LIMIT_429 = "RATE_LIMIT_429"             # Broker pacing / rate limit hit
    REJECT_ORDER = "REJECT_ORDER"                 # Synchronous broker rejection
    PARTIAL_FILL_ONLY = "PARTIAL_FILL_ONLY"       # Fill only 50% and leave order resting
    DUPLICATE_FILL_EVENT = "DUPLICATE_FILL_EVENT" # Emit duplicate exec_id in fills query
    STALE_CREDENTIAL = "STALE_CREDENTIAL"         # Expire credentials -> fail closed
    STALE_QUOTE = "STALE_QUOTE"                   # Age quote beyond freshness threshold -> fail closed
    UNENTITLED_QUOTE = "UNENTITLED_QUOTE"         # Remove market data entitlement -> fail closed


@dataclass(frozen=True)
class BrokerSubmitResult:
    """Result returned by a broker adapter upon synchronous order submission."""

    broker: BrokerId
    broker_order_id: str
    state: OrderState
    fills: List[Fill] = field(default_factory=list)
    message: str = ""
    raw_metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class BrokerOrderView:
    """Broker-authoritative view of an order returned during reconciliation."""

    broker: BrokerId
    broker_order_id: str
    client_order_id: str
    canonical_symbol: str
    state: OrderState
    filled_quantity: Decimal
    average_fill_price: Optional[Decimal]
    fills: List[Fill] = field(default_factory=list)
    rejection_reason: Optional[str] = None


class BrokerAdapter(Protocol):
    """Port interface implemented by each broker adapter (fixture or optional demo bridge)."""

    broker_id: BrokerId

    def capability(self) -> BrokerCapability: ...

    def credential_status(self) -> CredentialStatus: ...

    def get_quote(self, instrument: Instrument) -> Quote: ...

    def submit_order(self, order: CanonicalOrder, instrument: Instrument, quote: Quote) -> BrokerSubmitResult: ...

    def cancel_order(self, order: CanonicalOrder) -> BrokerOrderView: ...

    def fetch_order_by_client_id(self, order_id: str) -> Optional[BrokerOrderView]: ...

    def fetch_open_orders(self) -> List[BrokerOrderView]: ...

    def fetch_fills(self, order_id: Optional[str] = None) -> List[Fill]: ...

    def fetch_positions(self) -> List[Position]: ...

    def fetch_account_snapshot(self) -> AccountSnapshot: ...

    def inject_fault(self, fault: FaultType, *, count: int = 1, symbol: Optional[str] = None) -> None: ...

    def clear_faults(self) -> None: ...
