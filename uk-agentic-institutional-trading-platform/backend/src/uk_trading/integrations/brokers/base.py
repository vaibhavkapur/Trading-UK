"""Common port implemented by the five broker-family adapters (projects 1-5)."""

from __future__ import annotations

import hashlib
from abc import abstractmethod
from datetime import datetime
from decimal import Decimal
from typing import Any, ClassVar, Dict, List, Optional

from uk_trading.domain.errors import CapabilityUnsupported, ValidationFailure
from uk_trading.domain.models import (
    BrokerCapabilities,
    ExecutionReport,
    Instrument,
    Order,
    OrderType,
    Quote,
)
from uk_trading.integrations.base import IntegrationAdapter


class BrokerAdapter(IntegrationAdapter):
    """Paper/simulated broker family adapter.

    Implementations wrap the sibling engine's own simulator, order model, fee
    and unit logic. They hold no hidden state between calls: the same order,
    quote and fill schedule always yields the same execution reports (so a
    duplicate acknowledgement is detectable by ``exec_id``).
    """

    broker_id: ClassVar[str]

    @abstractmethod
    def capabilities(self) -> BrokerCapabilities:
        """Capabilities derived from the sibling's own instrument/product model."""

    @abstractmethod
    def execute_paper_order(
        self,
        order: Order,
        instrument: Instrument,
        quote: Quote,
        *,
        clock: datetime,
        fill_schedule: Optional[List[Decimal]] = None,
    ) -> List[ExecutionReport]:
        """Simulate ``order`` through the sibling engine and normalise its reports.

        ``fill_schedule`` lists the delta quantities of successive fills (their
        sum must not exceed the order quantity; a shorter sum leaves the order
        partially filled). ``None`` means a single full fill. Reports are
        ordered by ``sequence`` starting at 1 with a ``NEW`` acknowledgement.
        Prices stay in the instrument's ``quote_unit``; fees are in the
        settlement currency.
        """

    @abstractmethod
    def order_status(self, order: Order, reports: List[ExecutionReport]) -> Dict[str, Any]:
        """Broker-side observation used for reconciliation.

        Returns ``{"client_order_id", "native_status", "cumulative_quantity"
        (Decimal), "average_price" (Decimal|None)}`` computed by the sibling's
        reconciliation/order-state logic from the supplied reports.
        """

    # -- shared helpers ----------------------------------------------------

    def ensure_supported(self, instrument: Instrument, order_type: OrderType) -> None:
        caps = self.capabilities()
        if instrument.asset_class not in caps.asset_classes:
            raise CapabilityUnsupported(
                f"{self.broker_id} does not support {instrument.asset_class.value}",
                details={"broker_id": self.broker_id, "instrument_id": instrument.instrument_id},
            )
        if order_type not in caps.order_types:
            raise CapabilityUnsupported(
                f"{self.broker_id} does not support {order_type.value} orders",
                details={"broker_id": self.broker_id},
            )
        if self.broker_id not in instrument.venue_ids and not any(
            venue in instrument.venue_ids for venue in caps.venues
        ):
            raise CapabilityUnsupported(
                f"{instrument.instrument_id} has no product mapping for {self.broker_id}",
                details={"broker_id": self.broker_id, "instrument_id": instrument.instrument_id},
            )

    @staticmethod
    def validate_fill_schedule(order: Order, fill_schedule: Optional[List[Decimal]]) -> List[Decimal]:
        schedule = list(fill_schedule) if fill_schedule is not None else [order.quantity]
        if any((not isinstance(q, Decimal)) or q <= 0 for q in schedule):
            raise ValidationFailure("fill schedule quantities must be positive decimals")
        if sum(schedule, Decimal("0")) > order.quantity:
            raise ValidationFailure("fill schedule exceeds order quantity")
        return schedule

    def exec_id(self, order: Order, sequence: int) -> str:
        digest = hashlib.sha256(f"{self.broker_id}|{order.client_order_id}|{sequence}".encode()).hexdigest()
        return f"exec-{self.broker_id}-{digest[:16]}"
