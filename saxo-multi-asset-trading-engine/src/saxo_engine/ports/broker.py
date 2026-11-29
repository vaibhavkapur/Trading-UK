"""Abstract port protocols for Saxo OpenAPI REST, WebSocket streaming, and state storage."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Dict, Iterable, List, Optional, Protocol

from saxo_engine.domain.models import (
    AccountInfo,
    AssetType,
    BalanceSnapshot,
    ClientInfo,
    FillRecord,
    InstrumentDetails,
    InstrumentKey,
    OrderRecord,
    PositionRecord,
    QuoteSnapshot,
)


class SaxoRestPort(Protocol):
    """Port for Saxo OpenAPI SIM REST endpoints."""

    def get_client_me(self, *, correlation_id: str) -> ClientInfo: ...

    def get_accounts(self, *, correlation_id: str) -> List[AccountInfo]: ...

    def search_instruments(
        self,
        *,
        keywords: Optional[str] = None,
        asset_types: Optional[List[AssetType]] = None,
        correlation_id: str,
    ) -> List[InstrumentDetails]: ...

    def get_instrument_details(
        self, key: InstrumentKey, *, correlation_id: str
    ) -> InstrumentDetails: ...

    def get_infoprice_snapshot(
        self, key: InstrumentKey, *, correlation_id: str
    ) -> QuoteSnapshot: ...

    def precheck_order(
        self, payload: Dict[str, Any], *, correlation_id: str
    ) -> Dict[str, Any]: ...

    def place_order(
        self, payload: Dict[str, Any], *, correlation_id: str
    ) -> Dict[str, Any]: ...

    def cancel_order(
        self, account_key: str, broker_order_id: str, *, correlation_id: str
    ) -> Dict[str, Any]: ...

    def get_open_orders(
        self, account_key: str, *, correlation_id: str
    ) -> List[Dict[str, Any]]: ...

    def get_all_orders(
        self, account_key: str, *, correlation_id: str
    ) -> List[Dict[str, Any]]: ...

    def get_net_positions(
        self, account_key: str, *, correlation_id: str
    ) -> List[PositionRecord]: ...

    def get_account_balances(
        self, account_key: str, *, correlation_id: str
    ) -> BalanceSnapshot: ...

    def get_fx_rates_to_gbp(self, *, correlation_id: str) -> Dict[str, Decimal]: ...


class SaxoStreamPort(Protocol):
    """Port for Saxo OpenAPI SIM WebSocket streaming."""

    def connect(self, context_id: str, *, correlation_id: str) -> None: ...

    def subscribe_infoprices(
        self,
        context_id: str,
        reference_id: str,
        key: InstrumentKey,
        *,
        correlation_id: str,
    ) -> QuoteSnapshot: ...

    def iter_frames(self) -> Iterable[Dict[str, Any]]: ...

    def disconnect(self) -> None: ...


class StateStorePort(Protocol):
    """Persistence port for orders, fills, and reconciliation records."""

    def save_order(self, order: OrderRecord) -> None: ...

    def get_order_by_external_ref(self, external_reference: str) -> Optional[OrderRecord]: ...

    def list_orders(self, account_key: Optional[str] = None) -> List[OrderRecord]: ...

    def save_fill(self, fill: FillRecord) -> None: ...

    def list_fills(self, account_key: Optional[str] = None) -> List[FillRecord]: ...
