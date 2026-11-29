"""Reference data discovery and composite (UIC, AssetType) instrument registry."""

from __future__ import annotations

from typing import Dict, List, Optional

from saxo_engine.audit import AuditRecorder, new_correlation_id
from saxo_engine.config import SimCapabilitiesConfig
from saxo_engine.domain.models import (
    AccountInfo,
    AssetType,
    ClientInfo,
    InstrumentDetails,
    InstrumentKey,
)
from saxo_engine.ports.broker import SaxoRestPort


class ReferenceDataService:
    """Discovers and caches client, account, and composite (UIC, AssetType) instrument metadata."""

    def __init__(
        self,
        *,
        rest_port: SaxoRestPort,
        sim_capabilities: SimCapabilitiesConfig,
        audit: Optional[AuditRecorder] = None,
    ) -> None:
        self._rest = rest_port
        self._capabilities = sim_capabilities
        self._audit = audit
        self._client: Optional[ClientInfo] = None
        self._accounts: Dict[str, AccountInfo] = {}
        self._instruments: Dict[InstrumentKey, InstrumentDetails] = {}

    def discover_client_and_accounts(
        self, *, correlation_id: Optional[str] = None
    ) -> Dict[str, object]:
        """Query Saxo SIM for client identity and associated accounts."""
        corr_id = correlation_id or new_correlation_id("ref")
        self._client = self._rest.get_client_me(correlation_id=corr_id)
        accounts = self._rest.get_accounts(correlation_id=corr_id)
        self._accounts = {acc.account_key: acc for acc in accounts}
        if self._audit:
            self._audit.record(
                correlation_id=corr_id,
                event_type="REF_DISCOVER_ACCOUNTS",
                outcome="SUCCESS",
                payload={
                    "client_key": self._client.client_key,
                    "account_count": len(accounts),
                    "account_keys": [a.account_key for a in accounts],
                },
            )
        return {"client": self._client, "accounts": accounts}

    def get_client(self, *, correlation_id: Optional[str] = None) -> ClientInfo:
        if self._client is None:
            self.discover_client_and_accounts(correlation_id=correlation_id)
        assert self._client is not None
        return self._client

    def get_account(
        self, account_key: str, *, refresh: bool = False, correlation_id: Optional[str] = None
    ) -> Optional[AccountInfo]:
        if refresh or not self._accounts:
            self.discover_client_and_accounts(correlation_id=correlation_id)
        return self._accounts.get(account_key)

    def list_accounts(self, *, refresh: bool = False, correlation_id: Optional[str] = None) -> List[AccountInfo]:
        if refresh or not self._accounts:
            self.discover_client_and_accounts(correlation_id=correlation_id)
        return list(self._accounts.values())

    def discover_instruments(
        self,
        *,
        keywords: Optional[str] = None,
        asset_types: Optional[List[AssetType]] = None,
        correlation_id: Optional[str] = None,
    ) -> List[InstrumentDetails]:
        corr_id = correlation_id or new_correlation_id("ref")
        instruments = self._rest.search_instruments(
            keywords=keywords, asset_types=asset_types, correlation_id=corr_id
        )
        for inst in instruments:
            self._instruments[inst.key] = inst
        if self._audit:
            self._audit.record(
                correlation_id=corr_id,
                event_type="REF_DISCOVER_INSTRUMENTS",
                outcome="SUCCESS",
                payload={
                    "keywords": keywords,
                    "asset_types": [a.value for a in asset_types] if asset_types else None,
                    "discovered_count": len(instruments),
                    "instruments": [i.key.canonical_id for i in instruments],
                },
            )
        return instruments

    def resolve_instrument(
        self, uic: int, asset_type: str, *, correlation_id: Optional[str] = None
    ) -> InstrumentDetails:
        """Deterministically validate (UIC, AssetType) and resolve instrument details."""
        corr_id = correlation_id or new_correlation_id("ref")
        key = InstrumentKey.from_raw(uic, asset_type)
        if key in self._instruments:
            return self._instruments[key]
        details = self._rest.get_instrument_details(key, correlation_id=corr_id)
        self._instruments[key] = details
        return details

    def is_asset_type_sim_enabled(self, asset_type: AssetType) -> bool:
        return (
            asset_type in self._capabilities.enabled_asset_types
            and asset_type not in self._capabilities.disabled_asset_types
        )
